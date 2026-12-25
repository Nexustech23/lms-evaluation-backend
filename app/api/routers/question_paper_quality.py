import asyncio
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.db.mongodb import get_database
from app.api.routers.reports_overview import _attainment_institute, _pdf, XLSX
from app.services import question_paper_quality as service, question_tags
from pydantic import BaseModel, Field

router=APIRouter(tags=['question-paper-quality'])


@router.get('/reports/question-paper-quality')
@router.get('/reports/question-paper-quality/{format}')
async def report(response:Response,format:str|None=None,programme:str|None=None,department:str|None=None,
                 batch:str|None=None,semester:int|None=Query(None,ge=1,le=20),course:str|None=None,
                 paper:str|None=Query(None,max_length=100),revision:str|None=Query(None,max_length=64),
                 search:str=Query('',max_length=150),missing:str='all',
                 identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    result=await service.read(db,institute,programme,department,batch,semester,course,paper)
    response.headers['Cache-Control']='no-store'
    if not format:return result
    if format not in ('export','pdf'):raise HTTPException(404,'Unknown export format')
    if not result.get('data') or not result['data']['rows']:raise HTTPException(409,'No readable question rows to export')
    if revision!=result['data']['revision']:raise HTTPException(409,'Paper or metadata changed; refresh before exporting')
    result['data']['filtered_rows']=service.explorer(result['data']['rows'],search,missing)
    result['data']['explorer_filters']={'search':search,'missing':missing,'matching':len(result['data']['filtered_rows']),'paper_questions':len(result['data']['rows'])}
    if format=='pdf':download=await _pdf(service.pdf_html(result),'question-paper-quality',{})
    else:download=Response(await asyncio.to_thread(service.workbook,result),media_type=XLSX,headers={'Content-Disposition':'attachment; filename="question-paper-quality.xlsx"'})
    download.headers['Cache-Control']='no-store'
    return download


class TagItem(BaseModel):
    id:str=Field(max_length=200)
    bloom_level:int|None=None
    difficulty:str|None=Field(None,max_length=10)
    topic:str|None=Field(None,max_length=200)
    unit:str|None=Field(None,max_length=200)


class TagSave(BaseModel):
    version:str|None=Field(None,max_length=128)
    questions:list[TagItem]=Field(max_length=1000)


@router.get('/question-tags')
async def tag_papers(response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    response.headers['Cache-Control']='no-store'
    return await question_tags.papers(db,identity)


@router.get('/question-tags/{paper}')
async def tag_paper(paper:str,response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    response.headers['Cache-Control']='no-store'
    return await question_tags.read(db,identity,paper)


@router.put('/question-tags/{paper}')
async def save_tags(paper:str,body:TagSave,identity=Depends(get_current_identity),db=Depends(get_database)):
    return await question_tags.save(db,identity,paper,body.version,[q.model_dump() for q in body.questions])
