from app.api.routers.reports_saved_outcomes import router_for
from app.services import report_final_po
from app.api.routers.reports_overview import _attainment_institute
from app.api.deps import get_current_identity
from app.db.mongodb import get_database
from fastapi import APIRouter, Depends, HTTPException, Body, Response
from bson import ObjectId
from datetime import datetime,timezone
import hashlib
import json
from pymongo.errors import DuplicateKeyError

router=APIRouter(tags=['reports'],dependencies=[Depends(get_current_identity)])

@router.get('/reports/final-po/options')
async def options(response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    rows=await db['indirectSurveys'].find({'institute_id':institute,'is_deleted':{'$ne':True},'deleted':{'$ne':True}},
        {'title':1,'programme_id':1,'batch_id':1,'period':1,'category':1}).limit(1001).to_list(1001)
    if len(rows)>1000:raise HTTPException(400,'Limit the survey catalogue before editing cohort policies')
    response.headers['Cache-Control']='no-store'
    return {'surveys':[{'id':str(r['_id']),'title':r.get('title') if isinstance(r.get('title'),str) else '',
        'programme_id':str(r.get('programme_id') or ''),'batch_id':str(r.get('batch_id') or ''),
        'period':r.get('period') if isinstance(r.get('period'),str) else '',
        'category':r.get('category') if isinstance(r.get('category'),str) else ''} for r in rows]}

@router.put('/reports/final-po/policy')
async def policy(response:Response,payload:dict=Body(...),identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    pid=payload.get('programme_id');bid=payload.get('batch_id')
    if not ObjectId.is_valid(str(pid)) or not ObjectId.is_valid(str(bid)):raise HTTPException(400,'Select a programme and batch')
    pid,bid=ObjectId(str(pid)),ObjectId(str(bid))
    active={'institute_id':institute,'is_deleted':{'$ne':True},'deleted':{'$ne':True}}
    if not await db['programmeDetails'].find_one({**active,'_id':pid}) or not await db['batchDetails'].find_one({**active,'_id':bid,'programme_id':pid}):
        raise HTTPException(404,'Programme/batch not found')
    row={k:payload.get(k) for k in ('period','semester','direct_weight','indirect_weight','survey_weights')}
    issues=report_final_po.policy_issues(row)
    if issues:raise HTTPException(400,'; '.join(issues))
    clean=[]
    if row['indirect_weight']>0:
        for entry in row['survey_weights']:
            sid=ObjectId(str(entry['survey_id']))
            if not await db['indirectSurveys'].find_one({**active,'_id':sid,'programme_id':pid,'batch_id':bid,'period':row['period']}):
                raise HTTPException(400,'Selected surveys must belong to this cohort and period')
            clean.append({'survey_id':sid,'weight':entry['weight']})
    row.update(institute_id=institute,programme_id=pid,batch_id=bid,survey_weights=clean,
        updated_at=datetime.now(timezone.utc),updated_by=str(identity['user_id']))
    key={**active,'programme_id':pid,'batch_id':bid,'period':row['period'],'semester':row['semester']}
    if await db['finalPoPolicies'].count_documents(key)>1:raise HTTPException(409,'Duplicate policies need review before editing')
    existing=await db['finalPoPolicies'].find_one(key,{'_id':1})
    stable=ObjectId(hashlib.sha256(json.dumps([str(institute),str(pid),str(bid),row['period'],row['semester']]).encode()).hexdigest()[:24])
    try:
        await db['finalPoPolicies'].update_one({'_id':existing['_id'] if existing else stable,'institute_id':institute},{'$set':row},upsert=True)
    except DuplicateKeyError:raise HTTPException(409,'Policy changed concurrently; reload and retry')
    response.headers['Cache-Control']='no-store'
    return {'saved':True}

router.include_router(router_for(report_final_po))
