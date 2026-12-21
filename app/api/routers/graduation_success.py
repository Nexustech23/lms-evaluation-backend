import asyncio
from fastapi import APIRouter,Depends,HTTPException,Query,Response
from app.api.deps import get_current_identity
from app.db.mongodb import get_database
from app.api.routers.reports_overview import _pdf,XLSX
from app.services import graduation_success as service
from app.services.reports_backlog import record_access

router=APIRouter(tags=['graduation-success'],dependencies=[Depends(get_current_identity)])

@router.get('/graduation-cohorts/{batch_id}')
async def context(batch_id:str,response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    response.headers['Cache-Control']='no-store';return await service.editor(db,identity,batch_id)

@router.put('/graduation-cohorts/{batch_id}')
async def save(batch_id:str,payload:service.CohortWrite,response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    response.headers['Cache-Control']='no-store';return await service.save(db,identity,batch_id,payload)

@router.get('/reports/graduation-success')
async def report(response:Response,programme:str|None=None,department:str|None=None,batch:str|None=None,report_id:str|None=None,
        identity=Depends(get_current_identity),db=Depends(get_database)):
    response.headers['Cache-Control']='no-store'
    return service.view(await service.read(db,identity,programme,department,batch,report_id))

@router.get('/reports/graduation-success/students')
async def students(batch_id:str,report_id:str,response:Response,programme:str|None=None,department:str|None=None,batch:str|None=None,
        search:str=Query('',max_length=150),page:int=Query(1,ge=1),page_size:int=Query(10,ge=1,le=50),identity=Depends(get_current_identity),db=Depends(get_database)):
    saved=await service.read(db,identity,programme,department,batch,report_id)
    row=next((r for r in saved['batches'] if r['id']==str(service.oid(batch_id))),None)
    if not row:raise HTTPException(404,'Batch not found in this snapshot')
    needle=search.strip().casefold();rows=[m for m in row['_members'] if not needle or needle in (m['name']+' '+m['enrollment_no']+' '+m.get('roll_no','')).casefold()]
    pages=max(1,(len(rows)+page_size-1)//page_size);page=min(page,pages)
    await record_access(db,await service.admin(db,identity),identity['user_id'],'view',service.KIND,{'report_id':report_id,'batch':batch_id},'student evidence',min(page_size,len(rows)))
    response.headers['Cache-Control']='no-store'
    return {'items':rows[(page-1)*page_size:page*page_size],'total':len(rows),'page':page,'pages':pages,'report_id':report_id}

@router.get('/reports/graduation-success/{format}')
async def export(format:str,report_id:str,programme:str|None=None,department:str|None=None,batch:str|None=None,
        identity=Depends(get_current_identity),db=Depends(get_database)):
    if format not in ('export','pdf'):raise HTTPException(404,'Unknown format')
    saved=await service.read(db,identity,programme,department,batch,report_id)
    count=sum(len(r['_members']) for r in saved['batches'])
    if count>(1000 if format=='pdf' else 20000):raise HTTPException(400,'Choose a smaller batch/programme scope for this export')
    await record_access(db,await service.admin(db,identity),identity['user_id'],'export',service.KIND,{'report_id':report_id,**saved['scope']},format,count)
    if format=='pdf':response=await _pdf(service.pdf_html(saved),'graduation-success',{})
    else:response=Response(await asyncio.to_thread(service.workbook,saved),media_type=XLSX,headers={'Content-Disposition':'attachment; filename="graduation-success.xlsx"'})
    response.headers['Cache-Control']='no-store';return response
