import asyncio
from copy import deepcopy
from datetime import datetime,timezone
import io,json,re
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import load_workbook
import pytest
from app.services import report_pso_attainment as pso,report_direct_po as po,report_jobs,report_store,reports_scorecard
from tests.test_report_direct_po import fixture as po_fixture
from tests.test_report_co_register import world,I,P,D,B,OTHER,FOREIGN

def fixture():
    source,matrix=po_fixture()
    for g in matrix['groups']:
        for c in g['columns']:c['code']=c['code'].replace('PO','PSO')
    for row in matrix['courses']['items']:
        for co in row['co_rows']:co['weights']={k.replace('PO','PSO'):v for k,v in co['weights'].items()}
    return source,matrix

def data():
    s,m=fixture();out=pso.compose(s,m,{'value':60});out.update(report_id='a'*32,snapshot={'source_revision':0});return out

def seeded():
    db=world(2);source,_=fixture();subjects=list(db.database.subjectDetails.find({'institute_id':I,'is_deleted':{'$ne':True}}))
    defs=[{'pso_code':'PSO1','description':'Apply specialist knowledge'},{'pso_code':'PSO2','description':'Use specialist tools'}]
    db.database.programmeDetails.update_one({'_id':P},{'$set':{'pso':defs,'po':[{'po_code':'PO1'}]}})
    for i,subject in enumerate(subjects):
        matrix={'CO1':{'PO1':'invalid unrelated PO','PSO1':3 if i==0 else 1,'PSO2':0},'CO2':{'PO1':None,'PSO1':1 if i==0 else 0,'PSO2':0},'UNKNOWN_PO_ONLY_CO':{'PO1':'invalid'}}
        db.database.subjectDetails.update_one({'_id':subject['_id']},{'$set':{'co':[{'co_code':f'CO{k}','description':f'Outcome {k}'} for k in (1,2)],'co_po_matrix':matrix}})
        source['courses'][i]['id']=str(subject['_id'])
    return db,source,subjects

def test_pso_reuses_existing_weighted_math_but_does_not_copy_po_codes():
    report=data();view=pso.view(report)
    assert report['outcome_family']=='PSO' and report['rules']=='pso-direct-v1'
    assert set(report['courses'][0]['po'])=={'PSO1','PSO2','PSO3'}
    assert view['groups'][0]['po'][0]['percent']==60 and view['groups'][0]['po'][0]['attained'] is True
    assert report['courses'][0]['po']['PSO1']['percent']==75
    assert report['courses'][0]['po']['PSO3']['percent'] is None
    assert '_students' not in json.dumps(report) and 'Private Student' not in json.dumps(report)
    with pytest.raises(HTTPException):pso.view(report,po='PO1')

def test_programme_definitions_and_pso_only_mapping_validation_ignore_po_gaps():
    db,source,subjects=seeded();matrix=asyncio.run(pso.mappings(db,I))
    assert [c['code'] for c in matrix['groups'][0]['columns']]==['PSO1','PSO2']
    assert all(c['status']=='recorded' for c in matrix['courses']['items'])
    result=pso.compose(source,matrix,{'value':60});assert result['courses'][0]['po']['PSO1']['percent']==75
    assert pso.view(result)['groups'][0]['po'][0]['percent']==60
    assert all(c['po']['PSO2']['status']=='not_mapped' for c in result['courses'])

@pytest.mark.parametrize('value',[None,True,-1,4,'3',float('inf')])
def test_invalid_pso_weights_block_results_instead_of_inventing_zero(value):
    db,source,subjects=seeded();db.database.subjectDetails.update_one({'_id':subjects[0]['_id']},{'$set':{'co_po_matrix.CO1.PSO1':value}})
    matrix=asyncio.run(pso.mappings(db,I));report=pso.compose(source,matrix,{'value':60})
    assert report['courses'][0]['status']=='needs_configuration'
    assert report['courses'][0]['po']['PSO1']['percent'] is None

@pytest.mark.parametrize('cause',['missing_pair','unknown_co','unknown_pso','duplicate_code','no_matrix','no_definitions','duplicate_definition'])
def test_malformed_missing_and_ambiguous_psos_are_visible_gaps(cause):
    db,source,subjects=seeded();sid=subjects[0]['_id']
    if cause=='missing_pair':db.database.subjectDetails.update_one({'_id':sid},{'$unset':{'co_po_matrix.CO2.PSO1':''}})
    if cause=='unknown_co':db.database.subjectDetails.update_one({'_id':sid},{'$set':{'co_po_matrix.UNKNOWN.PSO1':2}})
    if cause=='unknown_pso':db.database.subjectDetails.update_one({'_id':sid},{'$set':{'co_po_matrix.CO1.PSO99':2}})
    if cause=='duplicate_code':db.database.subjectDetails.update_one({'_id':sid},{'$set':{'co_po_matrix.CO1.PSO 1':2}})
    if cause=='no_matrix':db.database.subjectDetails.update_one({'_id':sid},{'$set':{'co_po_matrix':{'CO1':{'PO1':3}}}})
    if cause=='no_definitions':db.database.programmeDetails.update_one({'_id':P},{'$set':{'pso':[]}})
    if cause=='duplicate_definition':db.database.programmeDetails.update_one({'_id':P},{'$push':{'pso':{'pso_code':'PSO1','description':'Duplicate'}}})
    matrix=asyncio.run(pso.mappings(db,I));report=pso.compose(source,matrix,{'value':60})
    assert report['courses'][0]['status']=='needs_configuration'
    assert all(c['percent'] is None for c in report['courses'][0]['po'].values())

def test_explicit_legacy_pso_definitions_are_supported_without_po_substitution():
    db,source,_=seeded();db.database.programmeDetails.update_one({'_id':P},{'$set':{'pso':[],
        'po':[{'po_code':'PO1','description':'General'},{'po_code':'PSO1','description':'Legacy specialisation'},{'po_code':'PSO2','description':'Tools'}]}})
    result=pso.compose(source,asyncio.run(pso.mappings(db,I)))
    assert result['courses'][0]['po']['PSO1']['percent']==75 and result['target'] is None
    assert result['groups'][0]['columns'][0]['statement']=='Legacy specialisation'

def test_incomplete_course_produces_provisional_group_no_target_verdict():
    source,matrix=fixture();source['courses'][0]['cos'][0].update(score=None,status='unassessed')
    view=pso.view(pso.compose(source,matrix,{'value':0}));cell=view['groups'][0]['po'][0]
    assert cell['percent']==0 and cell['status']=='partial' and cell['attained'] is None
    assert view['summary']['attention']==1

def test_programmes_keep_same_pso_code_separate_and_no_department_outcomes_are_inferred():
    source,matrix=fixture();extra=deepcopy(source['courses'][0]);extra.update(id='extra',programme_id='other',programme='B.Sc',department='Physics')
    extra['cos'][1]['score']=3;source['courses'].append(extra)
    group=deepcopy(matrix['groups'][0]);group.update(id='other',name='B.Sc');group['columns'][0]['statement']='Different PSO definition';matrix['groups'].append(group)
    mapped=deepcopy(matrix['courses']['items'][0]);mapped['id']='extra';matrix['courses']['items'].append(mapped)
    view=pso.view(pso.compose(source,matrix,{'value':60}));assert len(view['groups'])==2
    assert view['groups'][0]['po'][0]['percent']==60 and view['groups'][1]['po'][0]['percent']==100
    assert view['groups'][1]['po'][0]['statement']=='Different PSO definition'

def test_exports_contain_all_matching_psos_literal_names_and_family_correct_headers():
    report=data();report['courses'][0]['name']='=SUM(A1)<script>';view=pso.view(report,page_size=1)
    assert view['courses']['total']==2 and '"evidence":' not in json.dumps(view)
    export=pso.view(report,export=True);book=load_workbook(io.BytesIO(pso.workbook(export)))
    assert book['Programme direct PSO']['D2'].value==60
    assert book['Course contributions'].max_row==7 and book['CO evidence'].max_row==13
    assert book['Course contributions']['A2'].data_type=='s'
    markup=pso.pdf_html(export);assert 'Direct PSO Attainment' in markup and 'each PSO cell:' in markup and '&lt;script&gt;' in markup
    assert re.search(r'\bPO1\b',markup) is None and 'Private Student' not in markup

def test_pso_target_is_separate_and_does_not_add_a_committee_measure():
    db=world(0);uid=ObjectId();user={'_id':uid,'fullName':'Demo Admin'}
    async def scenario():
        await reports_scorecard.set_target(db,I,user,'po_attainment',30)
        await reports_scorecard.set_target(db,I,user,'pso_attainment',0)
        await reports_scorecard.set_target(db,I,user,'pso_attainment',60)
        targets=await reports_scorecard.get_targets(db,I)
        assert targets['po_attainment']['value']==30 and targets['pso_attainment']['value']==60
        assert db.database.reportTargets.count_documents({'kpi':'pso_attainment'})==2
        assert len(reports_scorecard.KPIS)==6 and 'pso_attainment' not in reports_scorecard.KPI_BY_KEY
        for invalid in (True,-1,101,float('nan')):
            with pytest.raises(HTTPException):await reports_scorecard.set_target(db,I,user,'pso_attainment',invalid)
    asyncio.run(scenario())

def test_worker_uses_only_pso_target_and_own_tenant_bound_snapshot():
    db,source,_=seeded()
    async def scenario():
        await report_jobs.ensure_indexes(db);job=await report_jobs.request_build(db,I,report_type=pso.KIND)
        gen=await report_store.reserve(db,I,job['scope_key'],report_type=po.consolidated.KIND)
        dep=await report_store.publish(db,I,job['scope_key'],gen,source,report_type=po.consolidated.KIND,source_revision=0)
        db.database.reportTargets.insert_one({'institute_id':I,'kpi':'po_attainment','value':30,'set_at':datetime.now(timezone.utc)})
        await report_jobs.run_attainment_build({'db':db},job['_id']);finished=await report_jobs.get_build(db,I,job['_id'])
        assert finished['state']=='complete';saved=await report_store.load(db,I,finished['report_id'],job['scope_key'],pso.KIND)
        assert saved['target'] is None and saved['dependency']['report_id']==dep['report_id']
        assert await report_store.latest_id(db,I,job['scope_key'],po.KIND) is None
        assert '_students' not in json.dumps(saved)
        with pytest.raises(HTTPException):await report_store.load(db,OTHER,finished['report_id'],job['scope_key'],pso.KIND)
    asyncio.run(scenario())

def test_mapping_inputs_are_owned_and_read_only():
    db,_,_=seeded();before=list(db.database.subjectDetails.find())
    result=asyncio.run(pso.mappings(db,I));assert len(result['courses']['items'])==2
    assert before==list(db.database.subjectDetails.find())
    with pytest.raises(HTTPException):asyncio.run(pso.mappings(db,I,programme=str(FOREIGN)))

def test_no_pso_configuration_publishes_gaps_without_loading_assessment_marks(monkeypatch):
    db=world(2)
    async def forbidden(*args,**kwargs):raise AssertionError('No assessment dependency should be requested')
    monkeypatch.setattr(pso.report_views,'dependency',forbidden)
    async def scenario():
        await report_jobs.ensure_indexes(db);job=await report_jobs.request_build(db,I,report_type=pso.KIND)
        await report_jobs.run_attainment_build({'db':db},job['_id'])
        finished=await report_jobs.get_build(db,I,job['_id']);assert finished['state']=='complete'
        saved=await report_store.load(db,I,finished['report_id'],job['scope_key'],pso.KIND)
        assert saved['dependency']['state']=='not_required' and saved['dependency']['report_id'] is None
        assert pso.view(saved)['summary']['attention']==2 and pso.view(saved)['summary']['assessed']==0
        assert await report_jobs.active_build(db,I,job['scope_key'],po.consolidated.KIND) is None
    asyncio.run(scenario())

def test_http_role_scope_family_export_and_target_update():
    from fastapi import FastAPI
    import httpx
    from app.api.routers import reports_pso_attainment as router,reports_packs
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db=world(0);uid=ObjectId();db.database.users.insert_one({'_id':uid});db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':uid}})
    identity={'role':2,'user_id':str(uid)};app=FastAPI();app.include_router(router.router);app.include_router(reports_packs.router)
    app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    async def scenario():
        key=po.scope_key(I,None,None,None);gen=await report_store.reserve(db,I,key,report_type=pso.KIND)
        saved=await report_store.publish(db,I,key,gen,data(),report_type=pso.KIND,source_revision=0);params={'report_id':saved['report_id']}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            response=await client.get('/reports/pso-attainment',params={**params,'pso':'PSO1'})
            assert response.status_code==200 and response.headers['cache-control']=='no-store'
            assert response.json()['data']['po_options']==['PSO1','PSO2','PSO3'] and '"evidence":' not in response.text
            assert (await client.get('/reports/pso-attainment',params={**params,'pso':'PO1'})).status_code==400
            assert (await client.get('/reports/pso-attainment/course',params={**params,'course':'a'})).json()['course']['po']['PSO1']['percent']==75
            export=await client.get('/reports/pso-attainment/export',params=params);assert export.status_code==200
            assert load_workbook(io.BytesIO(export.content))['Programme direct PSO']['D2'].value==60
            assert (await client.get('/reports/pso-attainment',params={**params,'batch':str(FOREIGN)})).status_code==409
            updated=await client.put('/reports/targets/pso_attainment',json={'value':70});assert updated.status_code==200
            assert (await client.get('/reports/targets')).json()['targets']['pso_attainment']['value']==70
            # Existing snapshot remains at its original target.
            assert (await client.get('/reports/pso-attainment',params=params)).json()['data']['target']==60
            identity['role']=3
            assert (await client.get('/reports/pso-attainment',params=params)).status_code==403
            assert (await client.put('/reports/targets/pso_attainment',json={'value':75})).status_code==403
    asyncio.run(scenario())
