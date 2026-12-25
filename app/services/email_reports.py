"""Durable weekly report schedules. Preview, preparation and SMTP are separate."""
import asyncio,hashlib,re,uuid,smtplib
from datetime import datetime,timedelta,time,timezone
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
from bson import ObjectId
from pydantic import BaseModel,Field,ConfigDict,field_validator
from pymongo import ReturnDocument
from fastapi import HTTPException
from app.core.config import settings
from app.services import email_report_content as content,report_outbox,reports_digest,reports_digest_email

SCHEDULES='reportEmailSchedules';RUNS='reportEmailRuns';QUEUE='arq:report-emails'
UTC=timezone.utc;LEASE=300;MAX_DELIVERIES=3
def now():return datetime.now(UTC)
def aware(value):return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

class ScheduleInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name:str=Field(min_length=1,max_length=100)
    reports:list[str]=Field(min_length=1,max_length=14)
    programme:str|None=None
    batch:str|None=None
    semester:int|None=Field(default=None,ge=1,le=20,strict=True)
    weekday:int=Field(default=0,ge=0,le=6,strict=True)
    time:str=Field(default='09:00',pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    timezone:str=Field(default='Asia/Kolkata',max_length=80)
    enabled:bool=False
    @field_validator('name')
    @classmethod
    def clean_name(cls,value):
        value=value.strip()
        if not value or any(ord(c)<32 for c in value):raise ValueError('Use a single-line schedule name')
        return value
    @field_validator('reports')
    @classmethod
    def reports_known(cls,value):
        if len(set(value))!=len(value) or any(k not in content.REPORTS for k in value):raise ValueError('Choose unique supported reports')
        return value
    @field_validator('programme','batch')
    @classmethod
    def valid_id(cls,value):
        if value and not ObjectId.is_valid(value):raise ValueError('Invalid academic scope')
        return value or None
    @field_validator('timezone')
    @classmethod
    def valid_zone(cls,value):
        try:ZoneInfo(value)
        except (ZoneInfoNotFoundError,ValueError):raise ValueError('Choose an IANA timezone')
        return value

def next_run(config,after):
    """First weekly occurrence strictly after UTC after; spring gaps move forward."""
    zone=ZoneInfo(config['timezone']);local=aware(after).astimezone(zone)
    h,m=map(int,config['time'].split(':'))
    day=local.date()+timedelta(days=(config['weekday']-local.weekday())%7)
    for week in range(2):
        naive=datetime.combine(day+timedelta(days=week*7),time(h,m))
        for minute in range(181):
            wall=naive+timedelta(minutes=minute);candidate=wall.replace(tzinfo=zone,fold=0)
            if candidate.astimezone(UTC).astimezone(zone).replace(tzinfo=None)==wall:
                if candidate.astimezone(UTC)>aware(after):return candidate.astimezone(UTC)
                break
    raise ValueError('Weekly occurrence could not be resolved')

def delivery_status():
    smtp=reports_digest_email.smtp_configured();url=bool(content.app_url());enabled=settings.REPORT_EMAIL_DELIVERY_ENABLED
    return {'enabled':enabled,'smtp_configured':smtp,'app_url_configured':url,'ready':enabled and smtp and url}

async def owner(db,institute):
    inst=await db['instituteDetails'].find_one({'_id':ObjectId(str(institute)),'is_deleted':{'$ne':True},'deleted':{'$ne':True}})
    user=await db['users'].find_one({'_id':inst['user_id'],'role':2,'is_deleted':{'$ne':True},'is_active':{'$ne':False}}) if inst and inst.get('user_id') else None
    email=user.get('email','').strip() if user else ''
    if not re.fullmatch(r'[^@\s<>\r\n]+@[^@\s<>\r\n]+\.[^@\s<>\r\n]+',email) or len(email)>254:raise HTTPException(409,'The institute admin needs a valid email address')
    return user,email

async def validate_scope(db,institute,config):
    if config.get('programme'):
        p=await db['programmeDetails'].find_one({'_id':ObjectId(config['programme']),'institute_id':institute,'is_deleted':{'$ne':True},'deleted':{'$ne':True}})
        if not p:raise HTTPException(404,'Programme not found')
    if config.get('batch'):
        b=await db['batchDetails'].find_one({'_id':ObjectId(config['batch']),'institute_id':institute,'is_deleted':{'$ne':True},'deleted':{'$ne':True}})
        if not b:raise HTTPException(404,'Batch not found')
        if config.get('programme') and str(b.get('programme_id'))!=config['programme']:raise HTTPException(400,'Batch does not belong to programme')

async def ensure_indexes(db):
    await db[SCHEDULES].create_index([('enabled',1),('next_run_at',1)])
    await db[RUNS].create_index([('schedule_id',1),('scheduled_at',1)],unique=True,partialFilterExpression={'mode':'scheduled'})
    await db[RUNS].create_index([('state',1),('next_attempt_at',1)])
    await db[RUNS].create_index([('institute_id',1),('created_at',-1)])
    await db[RUNS].create_index('expire_at',expireAfterSeconds=0)

def public_schedule(row):
    result={k:row.get(k) for k in ('name','reports','programme','batch','semester','weekday','time','timezone','enabled','revision','next_run_at','updated_at')}|{'id':row['_id']}
    return {k:aware(v) if isinstance(v,datetime) else v for k,v in result.items()}
def public_run(row,detail=False):
    result={k:row.get(k) for k in ('state','mode','name','scheduled_at','created_at','prepared_at','finished_at','delivery_attempts','error','recipient','snapshot_revision','schedule_id')}
    result['id']=row['_id']
    if detail:result['preview']=row.get('payload')
    return {k:aware(v) if isinstance(v,datetime) else v for k,v in result.items()}

async def get_schedule(db,institute,identity):
    row=await db[SCHEDULES].find_one({'_id':identity,'institute_id':str(institute),'deleted':{'$ne':True}})
    if not row:raise HTTPException(404,'Schedule not found')
    return row

async def save_schedule(db,institute,user_id,payload,identity=None,revision=None):
    config=payload.model_dump();await validate_scope(db,institute,config);await owner(db,institute)
    old=await get_schedule(db,institute,identity) if identity else None
    if old and old['revision']!=revision:raise HTTPException(409,'Schedule changed; reload before saving')
    if not old and await db[SCHEDULES].count_documents({'institute_id':str(institute),'deleted':{'$ne':True}})>=20:raise HTTPException(400,'An institute can have up to 20 schedules')
    timestamp=now();identity=identity or uuid.uuid4().hex
    config.update(updated_at=timestamp,updated_by=str(user_id),revision=(old['revision']+1 if old else 1),next_run_at=next_run(config,timestamp))
    async def write(session):
        if old:
            result=await db[SCHEDULES].update_one({'_id':identity,'institute_id':str(institute),'revision':revision},{'$set':config},session=session)
            if result.matched_count!=1:raise HTTPException(409,'Schedule changed; reload before saving')
        else:await db[SCHEDULES].insert_one({'_id':identity,'institute_id':str(institute),'created_at':timestamp,**config},session=session)
        # Opting into a new schedule replaces the legacy single weekly digest.
        if config['enabled']:await db[reports_digest.SETTINGS].update_one({'institute_id':institute},{'$set':{'enabled':False,'changed_at':timestamp,'changed_by':str(user_id)}},session=session)
    async with await db.client.start_session() as session:await session.with_transaction(write)
    return public_schedule(await get_schedule(db,institute,identity))

async def preview(db,institute,payload):
    config=payload.model_dump();config['enabled']=False;await validate_scope(db,institute,config);user,email=await owner(db,institute)
    timestamp=now()
    if await db[RUNS].count_documents({'institute_id':str(institute),'mode':'preview','created_at':{'$gte':timestamp-timedelta(minutes=10)}})>=10:raise HTTPException(429,'Please wait before preparing another preview')
    row={'_id':uuid.uuid4().hex,'institute_id':str(institute),'mode':'preview','state':'queued','config':config,'name':config['name'],
      'recipient_id':str(user['_id']),'recipient_hash':hashlib.sha256(email.casefold().encode()).hexdigest(),'recipient':reports_digest.mask(email),
      'created_at':timestamp,'next_attempt_at':timestamp,'delivery_attempts':0,'expire_at':timestamp+timedelta(days=7)}
    await db[RUNS].insert_one(row);await dispatch(row)
    return public_run(row)

async def enqueue_due(db,timestamp=None):
    timestamp=timestamp or now()
    if not delivery_status()['ready']:return
    due=await db[SCHEDULES].find({'enabled':True,'deleted':{'$ne':True},'next_run_at':{'$lte':timestamp}}).to_list(50)
    for schedule in due:
        institute=ObjectId(schedule['institute_id'])
        try:user,email=await owner(db,institute)
        except HTTPException:continue
        slot=aware(schedule['next_run_at']);identity=hashlib.sha256(f"{schedule['_id']}|{slot.isoformat()}".encode()).hexdigest()[:32]
        missed=timestamp-slot>timedelta(days=1)
        row={'_id':identity,'institute_id':str(institute),'mode':'scheduled','schedule_id':schedule['_id'],'schedule_revision':schedule['revision'],
          'scheduled_at':slot,'config':{k:schedule.get(k) for k in ScheduleInput.model_fields},'name':schedule['name'],
          'recipient_id':str(user['_id']),'recipient_hash':hashlib.sha256(email.casefold().encode()).hexdigest(),'recipient':reports_digest.mask(email),
          'state':'missed' if missed else 'queued','created_at':timestamp,'next_attempt_at':timestamp,'delivery_attempts':0,'expire_at':timestamp+timedelta(days=90)}
        async def write(session):
            result=await db[SCHEDULES].update_one({'_id':schedule['_id'],'revision':schedule['revision'],'enabled':True,'next_run_at':schedule['next_run_at']},
              {'$set':{'next_run_at':next_run(schedule,timestamp)}},session=session)
            if result.matched_count:await db[RUNS].update_one({'_id':identity},{'$setOnInsert':row},upsert=True,session=session)
        async with await db.client.start_session() as session:await session.with_transaction(write)

async def dispatch(row,pool=None):
    from arq import create_pool
    from arq.connections import RedisSettings
    own=pool is None
    try:
        if own:
            config=RedisSettings.from_dsn(settings.REDIS_URL);config.conn_timeout=1;config.conn_retries=0
            pool=await asyncio.wait_for(create_pool(config),1.5)
        function='send_email_report' if row['state'] in ('ready','retry') else 'prepare_email_report'
        await asyncio.wait_for(pool.enqueue_job(function,row['_id'],_queue_name=QUEUE,_job_id=f"email:{row['_id']}:{function}:{int(now().timestamp()//30)}"),1)
    except Exception:pass  # Mongo recovery owns durability; no provider details in web responses.
    finally:
        if own and pool:
            try:await asyncio.wait_for(pool.aclose(),.5)
            except Exception:pass

async def recover(ctx):
    db=ctx['db'];timestamp=now()
    await db[RUNS].update_many({'state':'sending','lease_until':{'$lte':timestamp}}, {'$set':{'state':'unknown','error':'Delivery outcome is unknown; check the mail provider before resending','finished_at':timestamp},'$unset':{'lease_token':'','lease_until':''}})
    await enqueue_due(db,timestamp)
    states=['queued','waiting']+(['ready','retry'] if delivery_status()['ready'] else [])
    rows=await db[RUNS].find({'$or':[{'state':{'$in':states},'next_attempt_at':{'$lte':timestamp}},{'state':'preparing','lease_until':{'$lte':timestamp}}]}).to_list(50)
    for row in rows:await dispatch(row,ctx['redis'])

def ownership(job):return {'_id':job['_id'],'lease_token':job['lease_token'],'state':job['state'],'lease_until':{'$gt':now()}}
async def current_schedule(db,job):
    if job['mode']=='preview':return True
    row=await db[SCHEDULES].find_one({'_id':job['schedule_id'],'institute_id':job['institute_id'],'revision':job['schedule_revision'],'enabled':True,'deleted':{'$ne':True}})
    return bool(row)

async def prepare_email_report(ctx,identity):
    db=ctx['db'];timestamp=now()
    job=await db[RUNS].find_one_and_update({'_id':identity,'$or':[{'state':{'$in':['queued','waiting']},'next_attempt_at':{'$lte':timestamp}},{'state':'preparing','lease_until':{'$lte':timestamp}}]},
      {'$set':{'state':'preparing','lease_token':uuid.uuid4().hex,'lease_until':timestamp+timedelta(seconds=LEASE)}},return_document=ReturnDocument.AFTER)
    if not job:return
    async def heartbeat():
        while True:
            await asyncio.sleep(30)
            result=await db[RUNS].update_one(ownership(job),{'$set':{'lease_until':now()+timedelta(seconds=LEASE)}})
            if result.matched_count!=1:raise RuntimeError('Preparation lease lost')
    beat=asyncio.create_task(heartbeat())
    try:
        if not await current_schedule(db,job):state,extra='skipped',{'error':'Schedule was paused or changed'}
        else:
            await validate_scope(db,ObjectId(job['institute_id']),job['config'])
            payload=await content.prepare(db,ObjectId(job['institute_id']),job['config'],job['_id'])
            state='preview_ready' if job['mode']=='preview' else 'ready'
            extra={'payload':payload,'snapshot_revision':payload['source_revision'],'prepared_at':now(),'error':None,'next_attempt_at':now()}
            if not await current_schedule(db,job):state,extra='skipped',{'error':'Schedule was paused or changed'}
        await db[RUNS].update_one(ownership(job),{'$set':{'state':state,**extra},'$unset':{'lease_token':'','lease_until':''}})
    except (content.WaitingForSnapshot,report_outbox.SourceChanged):
        expired=now()-aware(job['created_at'])>timedelta(hours=24)
        await db[RUNS].update_one(ownership(job),{'$set':{'state':'failed' if expired else 'waiting','error':'A selected report snapshot is not ready','next_attempt_at':now()+timedelta(seconds=30)},'$unset':{'lease_token':'','lease_until':''}})
    except Exception:
        await db[RUNS].update_one(ownership(job),{'$set':{'state':'failed','error':'Report preparation failed; check source availability','finished_at':now()},'$unset':{'lease_token':'','lease_until':''}})
    finally:
        beat.cancel();await asyncio.gather(beat,return_exceptions=True)

def failure_state(exc,attempt):
    rejected=isinstance(exc,smtplib.SMTPResponseException)
    retry=isinstance(exc,ConnectionRefusedError) or rejected and 400<=exc.smtp_code<500
    if retry:return 'retry' if attempt<MAX_DELIVERIES else 'failed'
    return 'failed' if rejected or isinstance(exc,(smtplib.SMTPRecipientsRefused,HTTPException,reports_digest.NotConfigured)) else 'unknown'

async def send_email_report(ctx,identity):
    if not delivery_status()['ready']:return
    db=ctx['db'];timestamp=now()
    job=await db[RUNS].find_one_and_update({'_id':identity,'mode':'scheduled','state':{'$in':['ready','retry']},'next_attempt_at':{'$lte':timestamp},'delivery_attempts':{'$lt':MAX_DELIVERIES}},
      {'$set':{'state':'sending','lease_token':uuid.uuid4().hex,'lease_until':timestamp+timedelta(seconds=120)},'$inc':{'delivery_attempts':1}},return_document=ReturnDocument.AFTER)
    if not job:return
    state='failed';extra={}
    try:
        user,email=await owner(db,ObjectId(job['institute_id']))
        binding=hashlib.sha256(email.casefold().encode()).hexdigest()
        if not await current_schedule(db,job):state,extra='skipped',{'error':'Schedule was paused or changed'}
        elif str(user['_id'])!=job['recipient_id'] or binding!=job['recipient_hash']:state,extra='skipped',{'error':'Institute admin recipient changed; prepare a new report'}
        elif now()-aware(job['prepared_at'])>timedelta(hours=24):state,extra='failed',{'error':'Prepared report expired before delivery'}
        else:
            payload=job['payload'];link=reports_digest_email.unsubscribe_url(job['institute_id'],user['_id'])
            # No report build, grading, database summaries or AI inside delivery.
            await (ctx.get('email_sender') or reports_digest_email.SmtpSender()).send(email,payload['subject'],payload['text'],payload['html'],link)
            state,extra='accepted',{'error':None}
    except Exception as exc:
        state=failure_state(exc,job['delivery_attempts']);extra={'error':'Delivery was rejected or unavailable' if state!='unknown' else 'Delivery outcome is unknown; check the mail provider before resending'}
    if state=='retry':extra['next_attempt_at']=now()+timedelta(seconds=60*5**(job['delivery_attempts']-1))
    else:extra['finished_at']=now()
    await db[RUNS].update_one(ownership(job),{'$set':{'state':state,**extra},'$unset':{'lease_token':'','lease_until':''}})
