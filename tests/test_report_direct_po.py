import asyncio
from copy import deepcopy
from datetime import datetime,timezone
import io
import json

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import load_workbook
import pytest
from app.services import report_direct_po as r,report_store,report_jobs
from tests.test_report_co_register import world,I,P,D,B,OTHER,FOREIGN

def fixture():
    columns=[{'code':f'PO{i}','statement':f'Programme outcome {i}','declared':True} for i in (1,2,3)]
    def course(cid,scores):
        return {'id':cid,'name':f'Physics {cid}','code':cid,'programme':'B.Tech','programme_id':str(P),'department':'CSE','department_id':str(D),
            'batch':'2026–2030','batch_id':str(B),'semester':1,'status':'ready','issues':[],
            'cos':[{'code':f'CO{i}','description':f'CO{i}','score':score,'target':2,'status':'ready'} for i,score in enumerate(scores,1)],
            '_students':[{'name':'Private Student','roll_no':'PRIVATE'}]}
    def matrix(cid,weights):
        return {'id':cid,'status':'recorded','issues':[],'co_rows':[{'code':f'CO{i}','statement':f'CO statement {i}',
            'weights':dict(zip(('PO1','PO2','PO3'),w))} for i,w in enumerate(weights,1)]}
    source={'report_id':'c'*32,'snapshot':{'source_revision':0},'generated_at':datetime.now(timezone.utc).isoformat(),'institute':'Demo University',
        'scope':{'programme':None,'batch':None,'semester':None},'scope_labels':{'programme':'All','batch':'All','semester':'All'},
        'filters':{'departments':[{'id':str(D),'name':'CSE'}],'programmes':[],'batches':[],'semesters':[1]},
        'courses':[course('a',[3,1]),course('b',[1,3])]}
    mappings={'groups':[{'id':str(P),'name':'B.Tech','columns':columns}],
        'courses':{'items':[matrix('a',[(3,0,0),(1,3,0)]),matrix('b',[(1,0,0),(0,1,0)])]}}
    return source,mappings

def data():
    s,m=fixture();result=r.compose(s,m,{'value':60});result.update(report_id='d'*32,snapshot={'source_revision':0});return result

def test_existing_course_formula_and_sum_over_sum_rollup_not_mean():
    report=data();a,b=report['courses'];assert a['po']['PO1']['percent']==75 and b['po']['PO1']['percent']==0
    assert a['po']['PO1']['attained_weight']==3 and a['po']['PO1']['total_weight']==4
    group=r.view(report)['groups'][0];po1=group['po'][0]
    assert po1['percent']==60 and po1['level']==1.8 and po1['attained'] is True
    assert po1['percent']!=(75+0)/2
    assert po1['included_courses']==2 and po1['blocked_courses']==0

def test_real_zero_unmapped_and_missing_are_three_different_states():
    report=data();a=report['courses'][0]
    assert a['po']['PO2']['percent']==0 and a['po']['PO2']['status']=='ready'
    assert a['po']['PO3']['percent'] is None and a['po']['PO3']['status']=='not_mapped'
    assert all(c['counted_weight']==0 for c in a['po']['PO3']['evidence'])
    s,m=fixture();m['courses']['items'][0].update(status='partial',issues=['missing_pairs'])
    broken=r.compose(s,m,{'value':60})['courses'][0]
    assert all(p['percent'] is None for p in broken['po'].values())
    assert broken['status']=='needs_configuration'

@pytest.mark.parametrize('cause',['no_co_score','missing_co_target','pending_review','missing_matrix','invalid_matrix','missing_definitions','missing_co_definition'])
def test_missing_inputs_block_results_instead_of_publishing_zero(cause):
    s,m=fixture()
    if cause=='no_co_score':s['courses'][0]['cos'][0].update(score=None,status='unassessed')
    if cause=='missing_co_target':s['courses'][0]['cos'][0]['target']=None
    if cause=='pending_review':s['courses'][0]['issues']=['Faculty review pending']
    if cause=='missing_matrix':m['courses']['items']=m['courses']['items'][1:]
    if cause=='invalid_matrix':m['courses']['items'][0].update(status='partial',issues=['invalid_weight'])
    if cause=='missing_definitions':m['groups'][0]['columns']=[]
    if cause=='missing_co_definition':s['courses'][0]['cos'].pop()
    report=r.compose(s,m,{'value':60});a=report['courses'][0]
    assert a['po'].get('PO1',{}).get('percent') is None
    assert a['status'] in ('incomplete','partial','needs_configuration')

def test_partial_programme_value_is_provisional_and_cannot_claim_target_met():
    s,m=fixture();m['courses']['items'][1].update(status='missing',issues=['missing_matrix'])
    report=r.compose(s,m,{'value':50});p=r.view(report)['groups'][0]['po'][0]
    assert p['percent']==75 and p['status']=='partial' and p['blocked_courses']==1
    assert p['attained'] is None
    assert r.view(report)['summary']['met']==0

def test_missing_target_does_not_hide_percent_or_fabricate_verdict():
    s,m=fixture();report=r.compose(s,m)
    view=r.view(report);assert view['groups'][0]['po'][0]['percent']==60
    assert view['groups'][0]['po'][0]['attained'] is None and view['summary']['met'] is None

def test_zero_weight_co_does_not_require_assessment_for_an_unrelated_po():
    s,m=fixture();s['courses'][1]['cos'][1].update(score=None,status='unassessed')
    row=r.compose(s,m,{'value':60})['courses'][1]
    assert row['po']['PO1']['percent']==0 and row['po']['PO1']['status']=='ready'
    assert row['po']['PO2']['percent'] is None and row['status']=='partial'

def test_programme_codes_remain_separate_and_pso_is_excluded():
    s,m=fixture();new=deepcopy(s['courses'][0]);new.update(id='other',programme_id='other-programme',programme='B.Sc')
    new['cos'][1]['score']=3;s['courses'].append(new)
    m['groups'].append({'id':'other-programme','name':'B.Sc','columns':deepcopy(m['groups'][0]['columns'])+[{'code':'PSO1','statement':'Specialisation','declared':True}]})
    newmap=deepcopy(m['courses']['items'][0]);newmap['id']='other';m['courses']['items'].append(newmap)
    result=r.view(r.compose(s,m,{'value':60}));assert len(result['groups'])==2
    assert result['groups'][0]['po'][0]['percent']==60 and result['groups'][1]['po'][0]['percent']==100
    assert 'PSO1' not in result['po_options']

def test_no_student_payload_leaks_and_filters_export_all_matching_rows():
    report=data();view=r.view(report,page_size=1);assert view['courses']['total']==2 and len(view['courses']['items'])==1
    assert 'Private Student' not in json.dumps(report) and '_students' not in json.dumps(view)
    assert '"evidence":' not in json.dumps(view)
    assert r.view(report,search='not here')['courses']['total']==0
    assert r.view(report,po='PO1')['groups'][0]['po'][0]['percent']==60
    with pytest.raises(HTTPException):r.view(report,po='PSO1')
    with pytest.raises(HTTPException):r.view(report,selected_course='foreign')
    with pytest.raises(HTTPException):r.view(report,department='foreign')
    export=r.view(report,export=True);book=load_workbook(io.BytesIO(r.workbook(export)))
    assert book['Course contributions'].max_row==7 and book['CO evidence'].max_row==13
    assert book['Programme direct PO']['D2'].value==60
    markup=r.pdf_html(export);assert 'Physics a' in markup and 'Physics b' in markup and 'Private Student' not in markup
    assert 'CO evidence (each PO cell: mapping weight / attained weight' in markup

def test_exports_escape_html_and_store_formula_like_names_as_literal_strings():
    report=data();report['courses'][0]['name']='=SUM(A1)<script>'
    export=r.view(report,export=True);book=load_workbook(io.BytesIO(r.workbook(export)))
    assert book['Course contributions']['A2'].data_type=='s'
    assert '&lt;script&gt;' in r.pdf_html(export) and '<script>' not in r.pdf_html(export)

def test_worker_waits_for_co_dependency_and_publishes_same_revision(monkeypatch):
    db=world(0);s,m=fixture()
    async def matrices(*a,**kw):return m
    async def targets(*a,**kw):return {'po_attainment':{'value':60}}
    async def dispatch(*a,**kw):pass
    monkeypatch.setattr(r.mapping,'build',matrices);monkeypatch.setattr(r,'get_targets',targets);monkeypatch.setattr(report_jobs,'dispatch',dispatch)
    async def scenario():
        await report_jobs.ensure_indexes(db);job=await report_jobs.request_build(db,I,report_type=r.KIND)
        await report_jobs.run_attainment_build({'db':db},job['_id'])
        waiting=await report_jobs.get_build(db,I,job['_id']);assert waiting['state']=='queued' and waiting['dependency_waits']==1
        assert await report_store.latest_id(db,I,job['scope_key'],r.KIND) is None
        generation=await report_store.reserve(db,I,job['scope_key'],report_type=r.consolidated.KIND)
        co=await report_store.publish(db,I,job['scope_key'],generation,s,report_type=r.consolidated.KIND,source_revision=0)
        await report_jobs.collection(db).update_one({'_id':job['_id']},{'$set':{'next_attempt_at':report_jobs.now()}})
        await report_jobs.run_attainment_build({'db':db},job['_id'])
        final=await report_jobs.get_build(db,I,job['_id']);assert final['state']=='complete'
        frozen=await report_store.load(db,I,final['report_id'],job['scope_key'],r.KIND)
        assert frozen['dependency']['report_id']==co['report_id'] and frozen['snapshot']['source_revision']==0
        assert 'Private Student' not in json.dumps(frozen)
        with pytest.raises(HTTPException):await report_store.load(db,OTHER,final['report_id'],job['scope_key'],r.KIND)
    asyncio.run(scenario())

def test_worker_fences_mapping_changes_during_build(monkeypatch):
    db=world(0);s,m=fixture()
    async def matrices(*args,**kwargs):
        await db['report_source_revisions'].update_one({'_id':str(I)},{'$inc':{'revision':1}})
        return m
    async def targets(*a,**kw):return {}
    monkeypatch.setattr(r.mapping,'build',matrices);monkeypatch.setattr(r,'get_targets',targets)
    async def scenario():
        await report_jobs.ensure_indexes(db);job=await report_jobs.request_build(db,I,report_type=r.KIND)
        generation=await report_store.reserve(db,I,job['scope_key'],report_type=r.consolidated.KIND)
        await report_store.publish(db,I,job['scope_key'],generation,s,report_type=r.consolidated.KIND,source_revision=0)
        await report_jobs.run_attainment_build({'db':db},job['_id'])
        assert (await report_jobs.get_build(db,I,job['_id']))['state']=='queued'
        assert await report_store.latest_id(db,I,job['scope_key'],r.KIND) is None
    asyncio.run(scenario())

def test_http_role_scope_snapshot_details_and_download_consistency():
    from fastapi import FastAPI
    import httpx
    from app.api.routers import reports_direct_po as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db=world(0);uid=ObjectId();db.database.users.insert_one({'_id':uid});db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':uid}})
    identity={'role':2,'user_id':str(uid)};app=FastAPI();app.include_router(router.router)
    app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    async def scenario():
        key=r.scope_key(I,None,None,None);gen=await report_store.reserve(db,I,key,report_type=r.KIND)
        frozen=await report_store.publish(db,I,key,gen,data(),report_type=r.KIND,source_revision=0);params={'report_id':frozen['report_id']}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            response=await client.get('/reports/direct-po',params=params)
            assert response.status_code==200 and response.headers['cache-control']=='no-store' and '"evidence":' not in response.text
            detail=await client.get('/reports/direct-po/course',params={**params,'course':'a'})
            assert detail.status_code==200 and detail.json()['course']['po']['PO1']['percent']==75
            assert 'evidence' in detail.text and 'Private Student' not in detail.text
            export=await client.get('/reports/direct-po/export',params=params)
            assert export.status_code==200 and load_workbook(io.BytesIO(export.content))['Programme direct PO']['D2'].value==60
            assert (await client.get('/reports/direct-po/course',params={**params,'course':'foreign'})).status_code==404
            assert (await client.get('/reports/direct-po',params={**params,'batch':str(FOREIGN)})).status_code==409
            identity['role']=3
            assert (await client.get('/reports/direct-po',params=params)).status_code==403
            assert (await client.get('/reports/direct-po/export',params=params)).status_code==403
    asyncio.run(scenario())
