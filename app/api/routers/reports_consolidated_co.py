import asyncio
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _attainment_institute, _pdf, XLSX
from app.db.mongodb import get_database
from app.services import report_consolidated_co as report
from app.services.reports_backlog import record_access

router=APIRouter(tags=['reports'],dependencies=[Depends(get_current_identity)])


@router.get('/reports/consolidated-co')
async def overview(response:Response,programme:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),report_id:Optional[str]=None,department:Optional[str]=None,
        course:Optional[str]=None,search:str=Query('',max_length=150),status:str='all',page:int=Query(1,ge=1),
        page_size:int=Query(10,ge=1,le=100),identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    result=await report.read(db,institute,programme,batch,semester,report_id)
    if result['data']: result['data']=report.view(result['data'],department,course,search,status,page,page_size)
    response.headers['Cache-Control']='no-store'
    if not result['data'] and result['state']!='failed':response.status_code=202;response.headers['Retry-After']='2'
    return result


@router.post('/reports/consolidated-co/rebuild')
async def rebuild(response:Response,programme:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    result=await report.read(db,institute,programme,batch,semester,rebuild=True)
    result['data']=None
    response.status_code=202;response.headers['Cache-Control']='no-store';return result


@router.get('/reports/consolidated-co/students')
async def students(response:Response,report_id:str,course:str,programme:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),search:str=Query('',max_length=150),page:int=Query(1,ge=1),
        page_size:int=Query(10,ge=1,le=50),identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    saved=(await report.read(db,institute,programme,batch,semester,report_id))['data']
    row=next((r for r in saved['courses'] if r['id']==course),None)
    if not row:raise HTTPException(404,'Course not found in this snapshot')
    data=report.student_view(row,search,page,page_size)
    await record_access(db,institute,identity['user_id'],'view',report.KIND,saved['scope'],course,len(data['students']['items']))
    response.headers['Cache-Control']='no-store';return data


@router.get('/reports/consolidated-co/{format}')
async def export(format:str,report_id:str,programme:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),department:Optional[str]=None,course:Optional[str]=None,
        search:str=Query('',max_length=150),status:str='all',identity=Depends(get_current_identity),db=Depends(get_database)):
    if format not in ('export','pdf'):raise HTTPException(404,'Unknown export format')
    institute=await _attainment_institute(identity,db)
    saved=(await report.read(db,institute,programme,batch,semester,report_id))['data']
    data=report.view(saved,department,course,search,status,export=True)
    if format=='pdf':
        if data['courses']['total']>1000:raise HTTPException(400,'Choose a smaller scope for PDF, or download Excel')
        response=await _pdf(report.pdf_html(data),'consolidated-co',{})
    else:response=Response(await asyncio.to_thread(report.workbook,data),media_type=XLSX,headers={'Content-Disposition':'attachment; filename="consolidated-co.xlsx"'})
    response.headers['Cache-Control']='no-store';return response
