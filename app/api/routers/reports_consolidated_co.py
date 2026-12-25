import asyncio
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _attainment_institute, _pdf, XLSX
from app.db.mongodb import get_database
from app.services import report_consolidated_co as report
from app.services.reports_backlog import record_access
from app.services import report_assessment_coverage as coverage
from app.services import report_student_co_distribution as student_distribution
from app.services import report_assessment_analysis as assessment_analysis

router=APIRouter(tags=['reports'],dependencies=[Depends(get_current_identity)])


@router.get('/reports/assessment-analysis/{kind}')
async def assessment_report(kind:str,response:Response,programme:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),department:Optional[str]=None,course:Optional[str]=None,
        search:str=Query('',max_length=150),page:int=Query(1,ge=1),page_size:int=Query(10,ge=1,le=100),
        report_id:Optional[str]=None,identity=Depends(get_current_identity),db=Depends(get_database)):
    if kind not in ('methodology','continuous'):raise HTTPException(404,'Unknown assessment report')
    institute=await _attainment_institute(identity,db)
    result=await assessment_analysis.read(db,institute,programme,batch,semester,report_id)
    if result['data']:result['data']=assessment_analysis.view(result['data'],kind,department,course,search,page,page_size)
    response.headers['Cache-Control']='no-store'
    if not result['data'] and result['state']!='failed':response.status_code=202;response.headers['Retry-After']='2'
    return result


@router.get('/reports/assessment-analysis/{kind}/{format}')
async def assessment_export(kind:str,format:str,report_id:str,programme:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),department:Optional[str]=None,course:Optional[str]=None,
        search:str=Query('',max_length=150),identity=Depends(get_current_identity),db=Depends(get_database)):
    if kind not in ('methodology','continuous') or format not in ('export','pdf'):raise HTTPException(404,'Unknown assessment export')
    institute=await _attainment_institute(identity,db)
    saved=(await assessment_analysis.read(db,institute,programme,batch,semester,report_id))['data']
    data=assessment_analysis.view(saved,kind,department,course,search,export=True)
    count=sum(len(r['instruments'])+len(r['bands'])+sum(len((a.get('performance') or {}).get('cos',[])) for a in r['instruments']) for r in data['courses']['items'] if not course or r['id']==course)
    if count>(2000 if format=='pdf' else 50000):raise HTTPException(400,'Choose a smaller course selection for this export')
    if format=='pdf':response=await _pdf(assessment_analysis.pdf_html(data),'assessment-'+kind,{})
    else:response=Response(await asyncio.to_thread(assessment_analysis.workbook,data),media_type=XLSX,
        headers={'Content-Disposition':f'attachment; filename="assessment-{kind}.xlsx"'})
    response.headers['Cache-Control']='no-store';return response


@router.get('/reports/consolidated-co')
async def overview(response:Response,programme:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),report_id:Optional[str]=None,department:Optional[str]=None,
        course:Optional[str]=None,search:str=Query('',max_length=150),status:str='all',page:int=Query(1,ge=1),
        page_size:int=Query(10,ge=1,le=100),identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    result=await report.read(db,institute,programme,batch,semester,report_id,loader=report.load_summary)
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


async def _course_row(db,institute,programme,batch,semester,report_id,course):
    """The exact saved report (its summary, for scope checks) and one course's full row from it."""
    saved=(await report.read(db,institute,programme,batch,semester,report_id,loader=report.load_summary))['data']
    if not saved or not any(r['id']==course for r in saved['courses']):raise HTTPException(404,'Course not found in this snapshot')
    row=await report.load_course(db,institute,report_id,report.scope_key(institute,programme,batch,semester),course)
    if not row:raise HTTPException(404,'Course not found in this snapshot')
    return saved,row


@router.get('/reports/consolidated-co/students')
async def students(response:Response,report_id:str,course:str,programme:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),search:str=Query('',max_length=150),page:int=Query(1,ge=1),
        page_size:int=Query(10,ge=1,le=50),co:Optional[str]=None,band:str='all',component:str='combined',
        identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    saved,row=await _course_row(db,institute,programme,batch,semester,report_id,course)
    data=report.student_view(row,search,page,page_size,co,band,component)
    await record_access(db,institute,identity['user_id'],'view',report.KIND,
        {**saved['scope'],'report_id':report_id,'co':co,'band':band,'component':component},course,len(data['students']['items']))
    response.headers['Cache-Control']='no-store';return data


@router.get('/reports/consolidated-co/students/{format}')
async def student_export(format:str,report_id:str,course:str,programme:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),search:str=Query('',max_length=150),
        co:Optional[str]=None,band:str='all',component:str='combined',identity=Depends(get_current_identity),db=Depends(get_database)):
    if format not in ('export','pdf'):raise HTTPException(404,'Unknown export format')
    institute=await _attainment_institute(identity,db)
    saved,row=await _course_row(db,institute,programme,batch,semester,report_id,course)
    data=report.student_view(row,search,co=co,band=band,component=component,export=True)
    limit=1000 if format=='pdf' else 20000
    if data['students']['total']>limit:raise HTTPException(400,'Choose a smaller student selection for this export')
    await record_access(db,institute,identity['user_id'],'export',report.KIND,
        {**saved['scope'],'report_id':report_id,'co':co,'band':band,'component':component},course,data['students']['total'])
    if format=='pdf':response=await _pdf(student_distribution.pdf_html(data,report_id),'student-co-distribution',{})
    else:response=Response(await asyncio.to_thread(student_distribution.workbook,data,report_id),media_type=XLSX,
        headers={'Content-Disposition':'attachment; filename="student-co-distribution.xlsx"'})
    response.headers['Cache-Control']='no-store';return response


@router.get('/reports/consolidated-co/coverage-options')
async def coverage_options(response:Response,programme:Optional[str]=None,department:Optional[str]=None,
        batch:Optional[str]=None,semester:Optional[int]=Query(None,ge=1,le=20),search:str=Query('',max_length=150),
        selected:Optional[str]=None,identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db);response.headers['Cache-Control']='no-store'
    return await coverage.options(db,institute,programme,department,batch,semester,search,selected)

@router.get('/reports/consolidated-co/coverage')
async def assessment_coverage(response:Response,course:str,programme:Optional[str]=None,department:Optional[str]=None,
        batch:Optional[str]=None,semester:Optional[int]=Query(None,ge=1,le=20),report_id:Optional[str]=None,
        identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db);response.headers['Cache-Control']='no-store'
    return await coverage.read(db,institute,course,programme,department,batch,semester,report_id)

@router.get('/reports/consolidated-co/coverage/{format}')
async def coverage_export(format:str,course:str,report_id:str,programme:Optional[str]=None,department:Optional[str]=None,
        batch:Optional[str]=None,semester:Optional[int]=Query(None,ge=1,le=20),identity=Depends(get_current_identity),db=Depends(get_database)):
    if format not in ('export','pdf'):raise HTTPException(404,'Unknown export format')
    institute=await _attainment_institute(identity,db)
    data=await coverage.read(db,institute,course,programme,department,batch,semester,report_id)
    if format=='pdf':response=await _pdf(coverage.pdf_html(data),'co-assessment-coverage',{})
    else:response=Response(await asyncio.to_thread(coverage.workbook,data),media_type=XLSX,headers={'Content-Disposition':'attachment; filename="co-assessment-coverage.xlsx"'})
    response.headers['Cache-Control']='no-store';return response

@router.get('/reports/consolidated-co/{format}')
async def export(format:str,report_id:str,programme:Optional[str]=None,batch:Optional[str]=None,
        semester:Optional[int]=Query(None,ge=1,le=20),department:Optional[str]=None,course:Optional[str]=None,
        search:str=Query('',max_length=150),status:str='all',identity=Depends(get_current_identity),db=Depends(get_database)):
    if format not in ('export','pdf'):raise HTTPException(404,'Unknown export format')
    institute=await _attainment_institute(identity,db)
    saved=(await report.read(db,institute,programme,batch,semester,report_id,loader=report.load_summary))['data']
    data=report.view(saved,department,course,search,status,export=True)
    if format=='pdf':
        if data['courses']['total']>1000:raise HTTPException(400,'Choose a smaller scope for PDF, or download Excel')
        response=await _pdf(report.pdf_html(data),'consolidated-co',{})
    else:response=Response(await asyncio.to_thread(report.workbook,data),media_type=XLSX,headers={'Content-Disposition':'attachment; filename="consolidated-co.xlsx"'})
    response.headers['Cache-Control']='no-store';return response
