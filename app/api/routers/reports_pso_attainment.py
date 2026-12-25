import asyncio
from typing import Optional, Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _attainment_institute, _pdf, XLSX
from app.db.mongodb import get_database
from app.services import report_pso_attainment as report

router=APIRouter(tags=['reports'],dependencies=[Depends(get_current_identity)])

@router.get('/reports/pso-attainment')
async def overview(response:Response,programme:Optional[str]=None,batch:Optional[str]=None,semester:Optional[int]=Query(None,ge=1,le=20),
        report_id:Optional[str]=None,department:Optional[str]=None,course:Optional[str]=None,search:str=Query('',max_length=150),
        status:Literal['all','ready','attention','not_mapped']='all',pso:Optional[str]=None,page:int=Query(1,ge=1),page_size:int=Query(8,ge=1,le=100),
        identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db);result=await report.read(db,institute,programme,batch,semester,report_id)
    if result['data']:result['data']=report.view(result['data'],department,course,search,status,pso,page,page_size)
    response.headers['Cache-Control']='no-store'
    if not result['data'] and result['state']!='failed':response.status_code=202;response.headers['Retry-After']='2'
    return result

@router.post('/reports/pso-attainment/rebuild')
async def rebuild(response:Response,programme:Optional[str]=None,batch:Optional[str]=None,semester:Optional[int]=Query(None,ge=1,le=20),
        identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db);result=await report.read(db,institute,programme,batch,semester,rebuild=True)
    result['data']=None;response.status_code=202;response.headers['Cache-Control']='no-store';return result

@router.get('/reports/pso-attainment/course')
async def course_detail(response:Response,report_id:str,course:str,programme:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db);saved=(await report.read(db,institute,programme,batch,semester,report_id))['data']
    response.headers['Cache-Control']='no-store';return {'course':report.course(saved,course),'report_id':saved['report_id'],'dependency':saved['dependency']}

@router.get('/reports/pso-attainment/{format}')
async def export(format:str,report_id:str,programme:Optional[str]=None,batch:Optional[str]=None,semester:Optional[int]=Query(None,ge=1,le=20),
        department:Optional[str]=None,course:Optional[str]=None,search:str=Query('',max_length=150),status:Literal['all','ready','attention','not_mapped']='all',
        pso:Optional[str]=None,identity=Depends(get_current_identity),db=Depends(get_database)):
    if format not in ('export','pdf'):raise HTTPException(404,'Unknown export format')
    institute=await _attainment_institute(identity,db);saved=(await report.read(db,institute,programme,batch,semester,report_id))['data']
    data=report.view(saved,department,course,search,status,pso,export=True)
    if format=='pdf':
        if data['courses']['total']>1000:raise HTTPException(400,'Choose a smaller scope for PDF, or download Excel')
        if sum(len(p['evidence']) for c in data['courses']['items'] for p in c['po'].values())>3000:
            raise HTTPException(400,'Too much CO evidence for one PDF. Select a course, PSO or smaller academic scope, or download Excel.')
        response=await _pdf(report.pdf_html(data),'pso-attainment',{})
    else:response=Response(await asyncio.to_thread(report.workbook,data),media_type=XLSX,headers={'Content-Disposition':'attachment; filename="pso-attainment.xlsx"'})
    response.headers['Cache-Control']='no-store';return response
