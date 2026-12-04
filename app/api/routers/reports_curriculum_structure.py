import asyncio
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _admin_institute, _pdf, XLSX
from app.db.mongodb import get_database
from app.services import report_curriculum_structure as report
router=APIRouter(tags=['reports'],dependencies=[Depends(get_current_identity)])

@router.get('/reports/curriculum-structure')
async def curriculum_structure(response:Response,programme:Optional[str]=None,department:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),search:str=Query('',max_length=150),category:str='all',issue:str='all',
        page:int=Query(1,ge=1),page_size:int=Query(4,ge=1,le=20),identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _admin_institute(identity,db);response.headers['Cache-Control']='no-store'
    return await report.build(db,institute,programme,department,batch,semester,search,category,issue,page,page_size)

@router.get('/reports/curriculum-structure/{format}')
async def export_curriculum(format:str,programme:Optional[str]=None,department:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),search:str=Query('',max_length=150),category:str='all',issue:str='all',
        identity=Depends(get_current_identity),db=Depends(get_database)):
    if format not in ('export','pdf'):raise HTTPException(404,'Unknown export format')
    institute=await _admin_institute(identity,db)
    data=await report.build(db,institute,programme,department,batch,semester,search,category,issue,export=True)
    if format=='pdf':
        if data['courses']['total']>1000:raise HTTPException(400,'Choose a smaller scope for PDF, or download Excel')
        response=await _pdf(report.pdf_html(data),'curriculum-structure',{})
    else:response=Response(await asyncio.to_thread(report.workbook,data),media_type=XLSX,headers={'Content-Disposition':'attachment; filename="curriculum-structure.xlsx"'})
    response.headers['Cache-Control']='no-store';return response
