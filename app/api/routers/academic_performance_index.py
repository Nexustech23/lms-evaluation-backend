import asyncio
from fastapi import APIRouter,Depends,HTTPException,Query,Response
from app.api.deps import get_current_identity
from app.db.mongodb import get_database
from app.api.routers.reports_overview import _attainment_institute,_pdf,XLSX
from app.services import academic_performance_index as service
from app.services.reports_backlog import record_access

router=APIRouter(tags=[service.KIND],dependencies=[Depends(get_current_identity)])

async def scope(programme:str|None=None,department:str|None=None,end_year:int|None=Query(None,ge=1902,le=2200),mode:str='auto',basis:str='cgpa',cohorts:str|None=Query(None,max_length=80)):
    return dict(programme=programme,department=department,end_year=end_year,mode=mode,basis=basis,cohorts=cohorts)

@router.get('/reports/academic-performance-index')
async def report(response:Response,refresh:bool=False,selected=Depends(scope),identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    saved=await service.read(db,institute,**selected,refresh=refresh)
    response.headers['Cache-Control']='no-store'
    return service.public(saved)

@router.get('/reports/academic-performance-index/students')
async def students(response:Response,report_id:str,year:int|None=None,search:str=Query('',max_length=150),status:str='all',page:int=Query(1,ge=1),selected=Depends(scope),identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    saved=await service.read(db,institute,**selected,report_id=report_id)
    data=service.students(saved,year,search,status,page)
    await record_access(db,institute,identity['user_id'],'view',service.KIND,{**saved['scope'],'report_id':report_id,'year':year,'search':search,'status':status},'student evidence',len(data['items']))
    response.headers['Cache-Control']='no-store'
    return data

@router.get('/reports/academic-performance-index/evidence/{batch}')
async def evidence(batch:str,response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    response.headers['Cache-Control']='no-store'
    return await service.editor(db,institute,identity['user_id'],batch)

@router.put('/reports/academic-performance-index/evidence/{batch}')
async def save(batch:str,body:service.EvidenceWrite,response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    response.headers['Cache-Control']='no-store'
    return await service.save_evidence(db,institute,identity['user_id'],batch,body)

@router.get('/reports/academic-performance-index/{format}')
async def export(format:str,report_id:str,named:bool=False,year:int|None=None,search:str=Query('',max_length=150),status:str='all',selected=Depends(scope),identity=Depends(get_current_identity),db=Depends(get_database)):
    if format not in ('export','pdf') or named and format!='export':raise HTTPException(400,'Named evidence is available in Excel only')
    institute=await _attainment_institute(identity,db)
    saved=await service.read(db,institute,**selected,report_id=report_id)
    if saved.get('stale'):raise HTTPException(409,'Source changed since this snapshot; refresh before exporting')
    matches=service.students(saved,year,search,status)
    if named:await record_access(db,institute,identity['user_id'],'export',service.KIND,{**saved['scope'],'report_id':report_id,'year':year,'search':search,'status':status},'named Excel evidence',matches['total'])
    if format=='pdf':response=await _pdf(service.pdf_html(saved),service.KIND,{})
    else:response=Response(await asyncio.to_thread(service.workbook,saved,named,year,search,status),media_type=XLSX,headers={'Content-Disposition':'attachment; filename="academic-performance-index.xlsx"'})
    response.headers['Cache-Control']='no-store'
    return response
