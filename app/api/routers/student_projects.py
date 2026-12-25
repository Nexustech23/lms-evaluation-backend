import asyncio
from fastapi import APIRouter,Depends,HTTPException,Query,Response
from app.api.deps import get_current_identity
from app.db.mongodb import get_database
from app.api.routers.reports_overview import _pdf,XLSX
from app.services import student_projects as service
from app.services.reports_backlog import record_access

router=APIRouter(tags=['student-projects'],dependencies=[Depends(get_current_identity)])


@router.get('/student-projects/courses')
async def courses(response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    response.headers['Cache-Control']='no-store';return {'courses':await service.courses(db,identity)}


@router.get('/student-projects/context')
async def context(response:Response,subject_id:str,identity=Depends(get_current_identity),db=Depends(get_database)):
    response.headers['Cache-Control']='no-store';return await service.allocation_context(db,identity,subject_id)


@router.post('/student-projects/{subject_id}')
async def create(subject_id:str,payload:service.ProjectWrite,response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    if payload.revision!=0:raise HTTPException(409,'New projects start at revision 0')
    response.headers['Cache-Control']='no-store';response.status_code=201
    return await service.save(db,identity,subject_id,payload)


@router.get('/student-projects/{subject_id}/{project_id}')
async def project(subject_id:str,project_id:str,response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    response.headers['Cache-Control']='no-store';return await service.read_project(db,identity,subject_id,project_id)


@router.put('/student-projects/{subject_id}/{project_id}')
async def update(subject_id:str,project_id:str,payload:service.ProjectWrite,response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    response.headers['Cache-Control']='no-store';return await service.save(db,identity,subject_id,payload,project_id)


@router.get('/reports/student-projects')
async def report(response:Response,subject_id:str,report_id:str|None=None,search:str=Query('',max_length=150),kind:str='all',status:str='all',
        page:int=Query(1,ge=1),page_size:int=Query(10,ge=1,le=50),identity=Depends(get_current_identity),db=Depends(get_database)):
    saved=await service.snapshot(db,identity,subject_id,report_id)
    response.headers['Cache-Control']='no-store'
    return service.view(saved,search,kind,status,page,page_size)


@router.get('/reports/student-projects/{format}')
async def export(format:str,subject_id:str,report_id:str,search:str=Query('',max_length=150),kind:str='all',status:str='all',
        identity=Depends(get_current_identity),db=Depends(get_database)):
    if format not in ('export','pdf'):raise HTTPException(404,'Unknown format')
    saved=await service.snapshot(db,identity,subject_id,report_id)
    data=service.view(saved,search,kind,status,export=True)
    rows=sum(len(p['student_results']) for p in data['projects']['items'])
    if rows>(1000 if format=='pdf' else 10000):raise HTTPException(400,'Choose a smaller project selection for this export')
    subject,_=await service.context(db,identity,subject_id)
    await record_access(db,subject['institute_id'],identity['user_id'],'export',service.KIND,{'course':subject_id,'report_id':report_id},kind,rows)
    if format=='pdf':response=await _pdf(service.pdf_html(data),'student-projects',{})
    else:response=Response(await asyncio.to_thread(service.workbook,data),media_type=XLSX,headers={'Content-Disposition':'attachment; filename="student-projects.xlsx"'})
    response.headers['Cache-Control']='no-store';return response


@router.get('/reports/student-projects/detail/{project_id}')
async def report_detail(project_id:str,subject_id:str,report_id:str,response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    saved=await service.snapshot(db,identity,subject_id,report_id)
    row=next((p for p in saved['projects'] if p['id']==project_id),None)
    if not row:raise HTTPException(404,'Project not found in this snapshot')
    response.headers['Cache-Control']='no-store';return {'project':row,'report_id':report_id,'method':saved['method']}
