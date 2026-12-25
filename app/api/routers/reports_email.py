"""Institute-owned automated reporting; preview never sends an email."""
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _attainment_institute
from app.db.mongodb import get_database
from app.services import email_reports as service, email_report_content as content, reports_digest

router = APIRouter(tags=['reports'], dependencies=[Depends(get_current_identity)])

async def context(response: Response, identity=Depends(get_current_identity), db=Depends(get_database)):
    response.headers['Cache-Control'] = 'no-store'
    return db, await _attainment_institute(identity, db), identity

@router.get('/reports/email/options')
async def options(ctx=Depends(context)):
    db,institute,identity=ctx
    user,email=await service.owner(db,institute)
    query={'institute_id':institute,'is_deleted':{'$ne':True},'deleted':{'$ne':True}}
    programmes=await db['programmeDetails'].find(query,{'programme_name':1,'name':1}).to_list(1000)
    batches=await db['batchDetails'].find(query,{'batch_name':1,'name':1,'programme_id':1}).to_list(2000)
    return {'reports':[{'id':key,'name':value[0]} for key,value in content.REPORTS.items()],
      'programmes':[{'id':str(p['_id']),'name':p.get('programme_name') or p.get('name') or 'Programme'} for p in programmes],
      'batches':[{'id':str(b['_id']),'name':b.get('batch_name') or b.get('name') or 'Batch','programme':str(b.get('programme_id',''))} for b in batches],
      'recipient':reports_digest.mask(email),'delivery':service.delivery_status()}

@router.get('/reports/email/schedules')
async def schedules(ctx=Depends(context)):
    db,institute,_=ctx
    rows=await db[service.SCHEDULES].find({'institute_id':str(institute),'deleted':{'$ne':True}}).sort('created_at',-1).to_list(20)
    return {'items':[service.public_schedule(row) for row in rows]}

@router.post('/reports/email/schedules',status_code=201)
async def create(payload:service.ScheduleInput,ctx=Depends(context)):
    db,institute,identity=ctx
    return await service.save_schedule(db,institute,identity.get('user_id',identity.get('_id','')),payload)

@router.put('/reports/email/schedules/{schedule_id}')
async def update(schedule_id:str,payload:service.ScheduleInput,revision:int=Query(...,ge=1),ctx=Depends(context)):
    db,institute,identity=ctx
    return await service.save_schedule(db,institute,identity.get('user_id',identity.get('_id','')),payload,schedule_id,revision)

@router.post('/reports/email/preview',status_code=202)
async def preview(payload:service.ScheduleInput,ctx=Depends(context)):
    db,institute,_=ctx
    return await service.preview(db,institute,payload)

@router.get('/reports/email/runs')
async def runs(page:int=Query(1,ge=1),ctx=Depends(context)):
    db,institute,_=ctx
    query={'institute_id':str(institute),'mode':'scheduled'}
    rows=await db[service.RUNS].find(query).sort('created_at',-1).skip((page-1)*20).to_list(20)
    return {'items':[service.public_run(row) for row in rows],'total':await db[service.RUNS].count_documents(query)}

@router.get('/reports/email/runs/{run_id}')
async def run(run_id:str,ctx=Depends(context)):
    db,institute,_=ctx
    row=await db[service.RUNS].find_one({'_id':run_id,'institute_id':str(institute)})
    if not row:raise HTTPException(404,'Email report not found')
    return service.public_run(row,detail=True)
