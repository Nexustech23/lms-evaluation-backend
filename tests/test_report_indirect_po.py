"""Known survey mathematics, exclusion/privacy boundaries and saved report isolation."""
import asyncio
import copy
import io
import json
import pytest
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import load_workbook
from app.services import report_indirect_po as service, report_outbox, report_store
from app.services.reports_attainment_runs import scope_key
from tests.test_report_co_register import world, I, P, B, OTHER, FOREIGN


def survey(**changes):
    return {'_id': ObjectId(), 'institute_id': I, 'programme_id': P, 'batch_id': B, 'title': 'Graduate exit survey',
            'period': '2026-27', 'category': 'graduate', 'eligible_count': 50,
            'scoring': {'version': 1, 'normalization': 'linear_range', 'aggregation': 'question_mean',
                        'minimum_responses': 10, 'minimum_response_rate': 50},
            'questions': [{'id': 'Q1', 'text': 'Apply knowledge', 'minimum': 1, 'maximum': 5, 'step': 1,
                           'reverse': False, 'po_weights': {'PO1': 3}},
                          {'id': 'Q2', 'text': 'Difficulty solving problems', 'minimum': 1, 'maximum': 5, 'step': 1,
                           'reverse': True, 'po_weights': {'PO1': 1, 'PO2': 3}}], **changes}


def responses(n=40):
    return [{'status': 'submitted', 'eligible': True, 'respondent_key': f'private-key-{i}',
             'ratings': {'Q1': 5, 'Q2': 2}, 'fullName': 'PRIVATE NAME', 'email': 'private@example.test'} for i in range(n)]


PO = {'PO1': 'Apply knowledge', 'PO2': 'Solve problems'}


def test_known_weighted_example_reverse_and_mean():
    data = service.score(survey(), responses(), PO, 80)
    assert data['questions'][0]['percent'] == 100
    assert data['questions'][1]['percent'] == 75
    assert data['po'][0]['percent'] == 93.75  # (100*3 + 75*1) / 4
    assert data['po'][1]['percent'] == 75
    assert data['po'][0]['met'] is True and data['po'][1]['met'] is False
    assert data['response_rate'] == 80 and data['state'] == 'ready'
    assert 'PRIVATE' not in json.dumps(data) and 'private-key' not in json.dumps(data)
    assert 'ratings' not in json.dumps(data) and 'private@example' not in json.dumps(data)


@pytest.mark.parametrize('low,high,value,reverse,expected', [(0, 10, 0, False, 0), (1, 7, 4, False, 50), (0, 100, 80, True, 20)])
def test_explicit_different_scales_true_zero(low, high, value, reverse, expected):
    s = survey(); s['questions'] = [dict(s['questions'][0], minimum=low, maximum=high, step=10 if high==100 else 1, reverse=reverse)]
    r = responses();
    for row in r: row['ratings']['Q1'] = value
    assert service.score(s, r, PO, 0)['po'][0]['percent'] == expected


@pytest.mark.parametrize('bad', [True, '5', float('nan'), float('inf'), -1, 6, 2.5, {}, []])
def test_invalid_items_are_never_zero_or_a_crash(bad):
    r = responses()
    for row in r: row['ratings']['Q1'] = bad
    data = service.score(survey(), r, PO, 50)
    assert data['questions'][0]['percent'] is None
    assert data['po'][0]['percent'] is None and data['po'][0]['met'] is None
    assert data['exclusions']['invalid_item'] == 40


def test_missing_not_zero_and_no_partial_leak_from_other_po():
    r = responses()
    for row in r[9:]: del row['ratings']['Q1']
    data = service.score(survey(), r, PO, 40)
    assert data['questions'][0]['responses'] is None
    assert data['questions'][0]['distribution'] is None
    assert data['po'][0]['percent'] is None
    assert data['po'][1]['percent'] == 75
    assert data['state'] == 'provisional'


def test_duplicate_all_excluded_not_arbitrary_latest_and_record_reasons():
    r = responses(); r.extend([copy.deepcopy(r[0]), {'status': 'draft'},
        {'status': 'submitted', 'eligible': True, 'ratings': {}},
        {'status': 'submitted', 'respondent_key': 'ineligible', 'eligible': False}])
    data = service.score(survey(), r, PO)
    assert data['valid_responses'] == 39
    assert data['exclusions']['duplicate_submission'] == 2
    assert data['exclusions']['not_submitted'] == 1
    assert data['exclusions']['missing_respondent_key'] == 1
    assert data['exclusions']['not_confirmed_eligible'] == 1
    assert data['low_number'] is True


@pytest.mark.parametrize('n', [0, 1, 9])
def test_small_groups_hide_scores_counts_and_exclusions(n):
    data = service.score(survey(), responses(n), PO, 40)
    assert data['state'] == 'suppressed' and data['valid_responses'] is None
    assert data['submitted_responses'] is None and data['eligible_count'] is None
    assert data['exclusions'] == {}
    assert all(p['percent'] is None and p['responses'] is None for p in data['po'])
    assert all(q['responses'] is None and q['distribution'] is None for q in data['questions'])


def test_histogram_complementary_leak_is_prevented():
    r = responses(); r[0]['ratings']['Q1'] = 4
    data = service.score(survey(), r, PO)
    assert data['questions'][0]['percent'] is not None
    assert data['questions'][0]['distribution'] is None  # not even 39 visible, which would expose remaining bin
    assert sum(b['count'] for b in data['questions'][1]['distribution']) == 40


@pytest.mark.parametrize('field,value', [('eligible_count', None), ('eligible_count', 10)])
def test_unknown_or_inconsistent_population_is_provisional(field,value):
    data = service.score(survey(**{field:value}), responses(), PO, 30)
    assert data['response_rate'] is None
    assert all(p['met'] is None for p in data['po'])


def test_each_question_must_meet_coverage_before_target_verdict():
    r=responses()
    for row in r[20:]: del row['ratings']['Q1']
    data=service.score(survey(),r,PO,50)
    assert data['po'][0]['percent'] == 93.75 and data['po'][0]['met'] is None
    assert data['po'][1]['met'] is True


@pytest.mark.parametrize('change', ['scale','reverse','duplicate','unknown_po','pso','weights','method','threshold','version'])
def test_configuration_must_be_explicit(change):
    s=survey()
    if change=='scale': s['questions'][0]['maximum']=1
    if change=='reverse': del s['questions'][0]['reverse']
    if change=='duplicate': s['questions'][1]['id']='Q1'
    if change=='unknown_po': s['questions'][0]['po_weights']={'PO99':1}
    if change=='pso': s['questions'][0]['po_weights']={'PSO1':1}
    if change=='weights': s['questions'][0]['po_weights']={'PO1':True}
    if change=='method': s['scoring']['normalization']='guess'
    if change=='threshold': s['scoring']['minimum_responses']=5
    if change=='version': s['scoring']['version']=True
    data=service.score(s,responses(),PO,60)
    assert data['state']=='needs_configuration' and data['po']==[]


def fixture():
    db=world(); db.database.programmeDetails.update_one({'_id':P},{'$set':{'po':[{'po_code':k,'description':v} for k,v in PO.items()]}})
    s=survey(); db.database.indirectSurveys.insert_one(s)
    db.database.indirectSurveyResponses.insert_many([{**r,'institute_id':I,'survey_id':s['_id']} for r in responses()])
    return db,s


def test_indirect_only_build_without_direct_marks_and_tenant_isolation():
    db,s=fixture()
    db.database.indirectSurveys.insert_one(survey(institute_id=OTHER,programme_id=FOREIGN,title='SECRET'))
    db.database.indirectSurveyResponses.insert_one({**responses(1)[0],'institute_id':OTHER,'survey_id':s['_id']})
    db.database.newsavedDocs.insert_one({'institute_id':I,'is_course_exit_summary':True})
    original=type(db).__getitem__
    class NoDirect(type(db)):
        def __getitem__(self,key):
            assert key not in ('answerDetails','evaluationDetails','academic_transcripts')
            return original(self,key)
    db.__class__=NoDirect
    data=asyncio.run(service.build(db,I))
    assert len(data['surveys'])==1 and data['surveys'][0]['valid_responses']==40
    assert data['legacy_course_exit_records']==1
    assert data['target'] is None and data['surveys'][0]['po'][0]['met'] is None
    assert 'SECRET' not in json.dumps(data)
    assert db.database.report_outbox.count_documents({})==0


def test_saved_snapshot_has_own_kind_and_exports_all_matching_pages():
    db,s=fixture(); data=asyncio.run(service.build(db,I))
    for i in range(9):data['surveys'].append({**copy.deepcopy(data['surveys'][0]),'id':str(ObjectId()),'title':f'Survey {i}'})
    async def run():
        key=scope_key(I,None,None,None)
        g=await report_store.reserve(db,I,key,{},service.KIND)
        await report_store.publish(db,I,key,g,data,source_revision=0,report_type=service.KIND)
        rid=await report_store.latest_id(db,I,key,service.KIND)
        snapshot=(await service.read(db,I,report_id=rid))['data']
        assert len(service.view(snapshot)['surveys']['items'])==8
        assert service.view(snapshot,page=2)['surveys']['total']==10
        exported=service.view(snapshot,export=True)
        book=load_workbook(io.BytesIO(service.workbook(exported)))
        assert book['Survey PO results'].max_row==21
        assert book['Question evidence'].max_row==21
        assert 'PRIVATE' not in service.pdf_html(exported)
        with pytest.raises(HTTPException):await service.read(db,OTHER,report_id=rid)
        with pytest.raises(HTTPException):await report_store.load(db,I,rid,key,'direct-po')
        assert (await service.read(db,I,report_id=rid))['data']['target'] is None
    asyncio.run(run())


def test_safe_excel_strings_and_html():
    db,s=fixture(); data=asyncio.run(service.build(db,I)); data['surveys'][0]['title']='=WEBSERVICE("x")<script>alert(1)</script>'
    view=service.view(data,export=True);book=load_workbook(io.BytesIO(service.workbook(view)))
    assert book.active['E2'].data_type=='s'
    assert '<script>' not in service.pdf_html(view) and '&lt;script&gt;' in service.pdf_html(view)


def test_source_changes_are_watched_without_changing_global_wrapper():
    assert {'indirectSurveys','indirectSurveyResponses'} <= report_outbox.WATCHED
    assert report_outbox.relevant_update('indirectSurveyResponses',{'$set':{'ratings.Q1':4}})


def test_worker_publishes_indirect_without_direct_dependency():
    from app.services import report_jobs
    db,s=fixture()
    async def run():
        await report_jobs.ensure_indexes(db)
        job=await report_jobs.request_build(db,I,report_type=service.KIND)
        await report_jobs.run_attainment_build({'db':db},job['_id'])
        finished=await report_jobs.get_build(db,I,job['_id'])
        assert finished['state']=='complete'
        snapshot=await report_store.load(db,I,finished['report_id'],job['scope_key'],service.KIND)
        assert snapshot['surveys'][0]['po'][0]['percent']==93.75
        assert db.database.report_builds.count_documents({'report_type':'direct-po'})==0
    asyncio.run(run())


def test_http_tenant_role_snapshot_export_and_separate_target():
    import httpx
    from fastapi import FastAPI
    from app.api.routers import reports_indirect_po, reports_packs
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    from app.services import reports_scorecard
    db,s=fixture();uid=ObjectId();db.database.users.insert_one({'_id':uid})
    db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':uid}})
    identity={'role':2,'user_id':str(uid)}
    app=FastAPI();app.include_router(reports_indirect_po.router);app.include_router(reports_packs.router)
    app.dependency_overrides[get_database]=lambda:db
    app.dependency_overrides[get_current_identity]=lambda:identity
    async def run():
        key=scope_key(I,None,None,None);g=await report_store.reserve(db,I,key,report_type=service.KIND)
        snapshot=await report_store.publish(db,I,key,g,await service.build(db,I),source_revision=0,report_type=service.KIND)
        params={'report_id':snapshot['report_id']}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            result=await client.get('/reports/indirect-po',params=params)
            assert result.status_code==200 and result.headers['cache-control']=='no-store'
            assert result.json()['data']['summary']['assessed']==2
            assert (await client.get('/reports/indirect-po',params={**params,'batch':str(FOREIGN)})).status_code==409
            export=await client.get('/reports/indirect-po/export',params=params)
            assert export.status_code==200 and load_workbook(io.BytesIO(export.content)).active.max_row==3
            assert (await client.put('/reports/targets/indirect_po_attainment',json={'value':70})).status_code==200
            assert (await client.get('/reports/targets')).json()['targets']['indirect_po_attainment']['value']==70
            assert len(reports_scorecard.KPIS)==6
            assert (await client.get('/reports/indirect-po',params=params)).json()['data']['target'] is None
            identity['role']=3
            assert (await client.get('/reports/indirect-po',params=params)).status_code==403
            assert (await client.put('/reports/targets/indirect_po_attainment',json={'value':80})).status_code==403
    asyncio.run(run())
