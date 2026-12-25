import asyncio,copy,io
from datetime import datetime,timezone
import pytest
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import load_workbook
from app.services import report_final_po as r,report_jobs,report_store
from tests.test_report_indirect_po import fixture,I,P,B,OTHER,PO

def inputs():
 db,s=fixture();metadata,_,programmes=asyncio.run(r.inputs(db,I))
 policy={'_id':ObjectId(),'institute_id':I,'programme_id':P,'batch_id':B,'period':'2026-27','semester':None,'direct_weight':80,'indirect_weight':20,'survey_weights':[{'survey_id':s['_id'],'weight':100}]}
 direct={'report_id':'d'*32,'snapshot':{'source_revision':0},'courses':[{'programme_id':str(P),'batch_id':str(B),'semester':1,'po':{code:{'status':'ready','attained_weight':n,'total_weight':10} for code,n in [('PO1',8),('PO2',4)]}}]}
 indirect=asyncio.run(r.indirect.build(db,I));indirect.update(report_id='i'*32,snapshot={'source_revision':0})
 return db,metadata,programmes,policy,direct,indirect

def calculate(policy_change=None,direct_change=None,indirect_change=None,target=60):
 db,m,programmes,p,d,i=inputs()
 if policy_change:p.update(policy_change)
 if direct_change:direct_change(d)
 if indirect_change:indirect_change(i)
 return r.compose(m,[p],programmes,d,i,{'value':target} if target is not None else None)

def test_known_final_blend_and_no_confusion_with_source_targets():
 data=calculate();cells=data['policies'][0]['po']
 assert cells[0]['direct']==80 and cells[0]['indirect']==93.75 and cells[0]['percent']==82.75 and cells[0]['met'] is True
 assert cells[1]['percent']==47 and cells[1]['met'] is False

@pytest.mark.parametrize('missing',['direct','indirect','provisional','suppressed'])
def test_no_silent_fallback_for_positive_weight_evidence(missing):
 data=calculate(direct_change=(lambda d:d.update(courses=[])) if missing=='direct' else None,
  indirect_change=(lambda i:i.update(surveys=[])) if missing=='indirect' else (lambda i:i['surveys'][0]['po'][0].update(state=missing)) if missing in ('provisional','suppressed') else None)
 assert data['policies'][0]['po'][0]['percent'] is None
 assert data['policies'][0]['po'][0]['met'] is None

@pytest.mark.parametrize('dw,iw,expected',[(100,0,80),(0,100,93.75)])
def test_zero_weight_component_is_not_required(dw,iw,expected):
 db,m,programmes,p,d,i=inputs();p.update(direct_weight=dw,indirect_weight=iw)
 result=r.compose(m,[p],programmes,d if dw else None,i if iw else None)['policies'][0]['po'][0]
 assert result['percent']==expected

@pytest.mark.parametrize('change',[{'direct_weight':70},{'direct_weight':True},{'direct_weight':float('nan')},{'survey_weights':[]},{'semester':True},{'period':''}])
def test_invalid_policies_do_not_produce_final_scores(change):
 data=calculate(change);assert data['policies'][0]['state']=='needs_configuration'
 assert all(p['percent'] is None for p in data['policies'][0]['po'])

def test_wrong_cohort_survey_and_duplicate_policy_are_not_guessed():
 data=calculate(indirect_change=lambda i:i['surveys'][0].update(batch_id=str(ObjectId())))
 assert data['policies'][0]['po'][0]['percent'] is None
 db,m,programmes,p,d,i=inputs();second={**copy.deepcopy(p),'_id':ObjectId()}
 result=r.compose(m,[p,second],programmes,d,i)
 assert all(x['state']=='needs_configuration' for x in result['policies'])

def test_no_target_does_not_claim_zero_targets_met_and_exports_all_rows():
 data=calculate(target=None);data['report_id']='f'*32
 data['policies']*=9
 assert r.view(data)['summary']['met'] is None
 assert len(r.view(data)['policies']['items'])==8
 exported=r.view(data,export=True);book=load_workbook(io.BytesIO(r.workbook(exported)))
 assert book.active.max_row==19 and r.pdf_rows(exported)==36
 assert '82.75' in r.pdf_html(exported) and 'No reweighting' in r.pdf_html(exported)

def test_empty_policy_worker_does_not_request_direct_or_indirect(monkeypatch):
 db,_,_,_,_,_=inputs()
 async def forbidden(*a,**kw):raise AssertionError('No dependency should be built without a policy')
 monkeypatch.setattr(r.report_views,'dependency',forbidden)
 async def run():
  await report_jobs.ensure_indexes(db);job=await report_jobs.request_build(db,I,report_type=r.KIND)
  await report_jobs.run_attainment_build({'db':db},job['_id']);finished=await report_jobs.get_build(db,I,job['_id'])
  assert finished['state']=='complete'
  saved=await report_store.load(db,I,finished['report_id'],job['scope_key'],r.KIND)
  assert saved['policies']==[] and saved['dependencies']=={'direct':None,'indirect':None}
 asyncio.run(run())

def test_http_policy_validation_ownership_snapshot_and_target():
 import httpx
 from fastapi import FastAPI
 from app.api.routers import reports_final_po,reports_packs
 from app.api.deps import get_current_identity
 from app.db.mongodb import get_database
 db,m,programmes,p,d,i=inputs();uid=ObjectId();db.database.users.insert_one({'_id':uid});db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':uid}})
 identity={'role':2,'user_id':str(uid)};app=FastAPI();app.include_router(reports_final_po.router);app.include_router(reports_packs.router)
 app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
 async def run():
  key=r.direct.scope_key(I,None,None,None);g=await report_store.reserve(db,I,key,report_type=r.KIND)
  saved=await report_store.publish(db,I,key,g,r.compose(m,[p],programmes,d,i),source_revision=0,report_type=r.KIND)
  body={k:v for k,v in p.items() if k not in ('_id','institute_id')};body.update(programme_id=str(P),batch_id=str(B),survey_weights=[{'survey_id':str(p['survey_weights'][0]['survey_id']),'weight':100}])
  async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
   assert (await c.get('/reports/final-po/options')).status_code==200
   assert (await c.put('/reports/final-po/policy',json={**body,'indirect_weight':30})).status_code==400
   assert (await c.put('/reports/final-po/policy',json={**body,'batch_id':str(ObjectId())})).status_code==404
   assert (await c.put('/reports/final-po/policy',json=body)).status_code==200
   assert db.database.finalPoPolicies.count_documents({'institute_id':I})==1
   result=await c.get('/reports/final-po',params={'report_id':saved['report_id']});assert result.status_code==200 and result.json()['data']['summary']['ready']==2
   assert (await c.get('/reports/final-po/export',params={'report_id':saved['report_id']})).status_code==200
   assert (await c.put('/reports/targets/final_po_attainment',json={'value':70})).status_code==200
   identity['role']=3
   assert (await c.get('/reports/final-po/options')).status_code==403
   assert (await c.put('/reports/final-po/policy',json=body)).status_code==403
   assert (await c.get('/reports/final-po',params={'report_id':saved['report_id']})).status_code==403
 asyncio.run(run())
