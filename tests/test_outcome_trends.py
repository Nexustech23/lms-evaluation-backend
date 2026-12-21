import asyncio
import io
from copy import deepcopy
import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook
from app.services import outcome_trends as t, outcome_heatmap as h
from tests.test_outcome_heatmap import setup
from tests.test_report_co_register import I, P, B, OTHER

def run(c):return asyncio.run(c)

def fixture(n=12):
    db, identity, _ = setup(n)
    envelope=run(t.candidate(db,I,'PO',str(P),None,str(B),1))
    return db,identity,envelope

def item(envelope,year='2024-2025',as_of='2025-05-01'):
    r=t.record(envelope,year,as_of,'synthetic_demo','admin');r['_id']=t.digest([year,as_of]);r['institute_id']=str(I);return r

def test_semester_projection_reuses_weights_not_cumulative_percent_or_course_average():
    _,_,e=fixture();r=item(e)
    assert r['semester']==1 and r['courses']==2
    assert r['outcomes'][0]['percent']==60 # (3 + 0) / (4 + 1), not (75 + 0) / 2
    assert r['outcomes'][1]['percent']==25
    assert r['outcomes'][2]['percent'] is None
    assert r['outcomes'][2]['status']=='not_mapped'
    assert 'PRIVATE' not in str(r) and '_students' not in str(r)

def test_small_groups_hide_aggregate_and_derivable_weights():
    _,_,e=fixture(4);r=item(e)
    assert r['outcomes'][0]['status']=='suppressed'
    assert r['outcomes'][0]['percent'] is None
    assert r['outcomes'][0]['attained_weight'] is None
    assert r['outcomes'][0]['total_weight'] is None

def test_co_target_assignment_and_mapping_changes_are_part_of_comparison_basis():
    _,_,e=fixture()
    e['_dependency']['courses'][0]['cos'][0]['target']=3
    a=item(e)
    changed=deepcopy(e)
    changed['_dependency']['courses'][0]['cos'][0]['target']=2
    changed['_dependency']['courses'][0]['cos'][1]['target']=3
    assert a['basis_key']!=item(changed)['basis_key']
    changed=deepcopy(e);changed['data']['courses'][0]['po']['PO1']['evidence'][0]['weight']=2
    assert a['basis_key']!=item(changed)['basis_key']

def test_inconsistent_frozen_weights_cannot_become_a_historical_percentage():
    _,_,e=fixture();e['data']['courses'][0]['po']['PO1']['attained_weight']=4
    with pytest.raises(HTTPException) as error:item(e)
    assert error.value.status_code==409

@pytest.mark.parametrize('year,day',[('2024-2026','2025-01-01'),('2024-25','2025-01-01'),('2024-2025','2026-01-01'),('2098-2099','2099-01-01'),('2024-2025','bad')])
def test_period_labels_are_explicit_valid_and_not_future(year,day):
    with pytest.raises(HTTPException):t.period(year,day)

def test_changed_definition_policy_demo_classification_and_missing_year_block_deltas():
    _,_,e=fixture();a=item(e);b=item(e,'2025-2026','2026-05-01')
    b['outcomes'][0]['percent']=90
    assert t.comparison([a,b])['rows'][1]['cells']['PO1']['delta']==30
    for change in ['definition','policy','classification','year']:
        changed=deepcopy(b)
        if change=='definition':changed['outcomes'][0]['definition_key']='different'
        if change=='policy':changed['basis_key']='different'
        if change=='classification':changed['classification']='institution'
        if change=='year':changed['academic_year']='2026-2027'
        assert t.comparison([a,changed])['rows'][1]['cells']['PO1']['delta'] is None

def test_targets_change_without_rewriting_prior_target_and_course_composition_is_descriptive():
    _,_,e=fixture();a=item(e);b=item(e,'2025-2026','2026-05-01');b['outcomes'][0]['target']=85;b['course_set']='changed'
    d=t.comparison([a,b]);assert d['rows'][0]['cells']['PO1']['target']==60
    assert d['rows'][1]['cells']['PO1']['delta']==0
    assert 'target changed' in d['rows'][1]['cells']['PO1']['comparison_note']
    assert 'composition differs' in d['rows'][1]['cells']['PO1']['comparison_note']

def test_same_period_revisions_preserved_latest_selected_not_double_counted():
    _,_,e=fixture();a=item(e);b=deepcopy(a);b['_id']='revision2';b['recorded_at']='2099-01-01';b['outcomes'][0]['percent']=88
    d=t.comparison([a,b]);assert len(d['rows'])==1
    assert d['rows'][0]['revision_count']==2 and d['summary']['latest']==88

def test_multiple_cohorts_same_year_require_batch_selection_and_batch_view_keeps_one_per_batch():
    _,_,e=fixture();a=item(e);b=deepcopy(a);b['batch']='batch2';b['batch_label']='DS 2024-2028';b['_id']='b'
    d=t.comparison([a,b]);assert d['selection_required'] and not d['rows']
    assert len(t.comparison([a,b],batch=a['batch'])['rows'])==1
    c=deepcopy(a);c['academic_year']='2025-2026';c['_id']='c'
    d=t.comparison([a,b,c],mode='batches');assert len(d['rows'])==2

def test_empty_history_is_not_fabricated_and_reads_never_write():
    db,_,_=fixture();before=db.database.list_collection_names()
    d=run(t.read(db,I,programme=str(P),semester=1))
    assert d['data']['summary']['latest'] is None and not d['data']['rows']
    assert db.database[t.COLLECTION].count_documents({})==0
    assert set(db.database.list_collection_names())==set(before)

def test_capture_is_idempotent_tenant_bound_and_does_not_edit_source():
    db,identity,e=fixture();args=dict(family='PO',programme=str(P),department=None,batch=str(B),semester=1,
        report_id=e['report_id'],expected_revision=e['current_revision'],academic_year='2024-2025',as_of='2025-05-01',classification='synthetic_demo')
    before=db.database.report_manifests.count_documents({})
    first=run(t.capture(db,I,identity['user_id'],**args));second=run(t.capture(db,I,identity['user_id'],**args))
    assert first['id']==second['id'] and second['already_recorded']
    assert db.database[t.COLLECTION].count_documents({})==1
    assert db.database.report_manifests.count_documents({})==before
    assert len(run(t.read(db,I,programme=str(P),semester=1))['data']['rows'])==1
    with pytest.raises(HTTPException):run(t.capture(db,OTHER,'stranger',**args))

def test_stale_source_refuses_capture_and_missing_target_has_no_verdict():
    _,_,e=fixture();e['stale']=True
    with pytest.raises(HTTPException):item(e)
    e['stale']=False;e['data']['target']=None
    assert item(e)['outcomes'][0]['attained'] is None

def test_exports_keep_zero_hidden_values_notes_and_literal_text():
    _,_,e=fixture();a=item(e);a['outcomes'][0]['statement']='=HYPERLINK("bad") <script>'
    a['outcomes'][1]['percent']=0
    payload={'family':'PO','data':t.comparison([a])}
    book=load_workbook(io.BytesIO(t.workbook(payload)))
    assert book.active['G3'].value==0
    assert book.active['F2'].data_type=='s'
    assert 'Classification' not in [c.value for c in book.active[1]]
    assert 'DEMO' not in t.pdf_html(payload).upper() and 'Classification' not in t.pdf_html(payload)
    assert '<script>' not in t.pdf_html(payload) and '&lt;script&gt;' not in t.pdf_html(payload) # statement is on-screen/Excel, not PDF overview

def test_http_role_capture_validation_export_pinning_and_no_auto_build():
    from app.api.routers import outcome_trends as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db,identity,e=fixture();app=FastAPI();app.include_router(router.router)
    app.dependency_overrides[get_database]=lambda:db
    app.dependency_overrides[get_current_identity]=lambda:identity
    async def check():
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as c:
            params={'programme':str(P),'semester':1}
            assert (await c.get('/reports/outcome-trends',params=params)).status_code==200
            assert (await c.get('/reports/outcome-trends/export',params=params)).status_code==409
            candidate=await c.get('/reports/outcome-trends/candidate',params={**params,'family':'PO','batch':str(B)})
            assert candidate.status_code==200 and '_students' not in candidate.text
            body={'family':'PO','programme':str(P),'batch':str(B),'semester':1,'report_id':e['report_id'],'expected_revision':0,'academic_year':'2024-2025','as_of':'2025-05-01','classification':'synthetic_demo','dates_confirmed':False}
            assert (await c.post('/reports/outcome-trends/periods',json=body)).status_code==422
            body['dates_confirmed']=True
            assert (await c.post('/reports/outcome-trends/periods',json=body)).status_code==201
            result=(await c.get('/reports/outcome-trends',params=params)).json()
            assert (await c.get('/reports/outcome-trends/export',params=params)).status_code==409
            assert (await c.get('/reports/outcome-trends/export',params={**params,'history_revision':result['data']['revision']})).status_code==200
            identity['role']=1
            assert (await c.get('/reports/outcome-trends',params=params)).status_code==403
    run(check())
    assert db.database.report_builds.count_documents({})==0


# --- Current results and automatic yearly records -------------------------------------------
from datetime import date


def key():
    return h.scope_key(I, str(P), str(B), None)


def test_year_rule_two_semesters_a_year_from_batch_start():
    assert t.year_of(2023, 1) == '2023-2024' and t.year_of(2023, 2) == '2023-2024'
    assert t.year_of(2023, 6) == '2025-2026' and t.year_of(None, 3) is None and t.year_of(2023, 0) is None
    assert t.year_started('2026-2027', date(2026, 7, 1)) and not t.year_started('2026-2027', date(2026, 6, 30))
    assert t.year_closed('2025-2026', date(2026, 7, 1)) and not t.year_closed('2025-2026', date(2026, 6, 30))


def test_current_results_read_saved_reports_without_writing_or_building():
    db, _, _ = fixture()
    before = {n: db.database[n].count_documents({}) for n in db.database.list_collection_names()}
    d = run(t.read(db, I, programme=str(P), semester=1))['data']
    live = d['live']
    assert live['focus_batch'] == str(B)
    row = live['batches'][0]
    assert row['state'] == 'ready' and row['academic_year'] == '2026-2027' and row['courses'] == 2
    assert row['cells']['PO1']['percent'] == 60 and row['cells']['PO2']['percent'] == 25
    assert row['cells']['PO3']['percent'] is None and row['cells']['PO3']['status'] == 'not_mapped'
    assert [r['semester'] for r in live['journey']] == [1]
    assert 'PO1' in d['outcome_options'] and d['selected_code'] == 'PO1'
    assert 'PRIVATE' not in str(live) and '_students' not in str(live)
    after = {n: db.database[n].count_documents({}) for n in db.database.list_collection_names()}
    assert after == before and db.database.report_builds.count_documents({}) == 0


def test_semester_without_courses_is_unavailable_not_zero():
    db, _, _ = fixture()
    row = run(t.read(db, I, programme=str(P), semester=2))['data']['live']['batches'][0]
    assert row['state'] == 'no_courses' and row['cells'] == {}


def test_small_groups_stay_hidden_in_current_results():
    db, _, _ = fixture(4)
    cell = run(t.read(db, I, programme=str(P), semester=1))['data']['live']['batches'][0]['cells']['PO1']
    assert cell['status'] == 'suppressed' and cell['percent'] is None


def test_unknown_outcome_is_rejected_but_current_only_outcome_is_accepted():
    db, _, _ = fixture()
    assert run(t.read(db, I, programme=str(P), semester=1, code='PO2'))['data']['selected_code'] == 'PO2'
    with pytest.raises(HTTPException):
        run(t.read(db, I, programme=str(P), semester=1, code='PO99'))


def tamper(db):
    doc = db.database[t.COLLECTION].find_one({})
    doc['outcomes'][0]['percent'] = 1
    db.database[t.COLLECTION].replace_one({'_id': doc['_id']}, doc)


def test_automatic_record_is_saved_updated_then_frozen_after_the_year():
    db, _, _ = fixture()
    assert run(t.auto_save(db, I, key(), 'PO', today=date(2026, 12, 15))) == 1
    saved = db.database[t.COLLECTION].find_one({})
    assert saved['origin'] == 'automatic' and saved['academic_year'] == '2026-2027' and saved['semester'] == 1
    assert saved['as_of'] == '2026-12-15' and saved['classification'] == 'institution'
    assert saved['department'] is not None and saved['outcomes'][0]['percent'] == 60
    # Same values again: nothing rewritten.
    assert run(t.auto_save(db, I, key(), 'PO', today=date(2026, 12, 16))) == 0
    # Changed values while the year runs: updated in place, still one record.
    tamper(db)
    assert run(t.auto_save(db, I, key(), 'PO', today=date(2027, 1, 5))) == 1
    assert db.database[t.COLLECTION].count_documents({}) == 1
    assert db.database[t.COLLECTION].find_one({})['outcomes'][0]['percent'] == 60
    # After 30 June the record is fixed, even if the source changes.
    tamper(db)
    assert run(t.auto_save(db, I, key(), 'PO', today=date(2027, 7, 2))) == 0
    assert db.database[t.COLLECTION].find_one({})['outcomes'][0]['percent'] == 1
    assert run(t.read(db, I, programme=str(P), semester=1))['data']['rows'][0]['origin'] == 'automatic'


def test_future_semester_and_unknown_start_year_are_not_recorded():
    db, _, _ = fixture()
    assert run(t.auto_save(db, I, key(), 'PO', today=date(2026, 6, 30))) == 0
    db.database.batchDetails.update_one({'_id': B}, {'$set': {'batch_name': 'Evening batch'}})
    assert run(t.auto_save(db, I, key(), 'PO', today=date(2026, 12, 15))) == 0
    assert db.database[t.COLLECTION].count_documents({}) == 0


def test_seeded_batch_is_recorded_as_the_colleges_data_and_small_groups_are_not_recorded():
    db, _, _ = fixture()
    db.database.batchDetails.update_one({'_id': B}, {'$set': {'demo_seed': {'synthetic': True}}})
    run(t.auto_save(db, I, key(), 'PO', today=date(2026, 12, 15)))
    assert db.database[t.COLLECTION].find_one({})['classification'] == 'institution'
    small, _, _ = fixture(4)
    assert run(t.auto_save(small, I, key(), 'PO', today=date(2026, 12, 15))) == 0


def test_record_saved_by_hand_outranks_the_automatic_one():
    db, _, e = fixture()
    run(t.auto_save(db, I, key(), 'PO', today=date(2026, 12, 15)))
    manual = item(e, '2026-2027', '2026-12-01'); manual['classification'] = 'institution'
    manual['outcomes'][0]['percent'] = 99; manual['recorded_at'] = '2000-01-01'; manual['origin'] = 'manual'
    manual['department'] = None
    db.database[t.COLLECTION].insert_one(manual)
    rows = run(t.read(db, I, programme=str(P), semester=1))['data']['rows']
    assert len(rows) == 1 and rows[0]['origin'] == 'manual' and rows[0]['cells']['PO1']['percent'] == 99


def test_no_comparable_change_is_unknown_not_zero():
    _, _, e = fixture()
    summary = t.comparison([item(e)])['summary']
    assert summary['improved'] is None and summary['declined'] is None and summary['last_change'] is None


def test_failed_automatic_record_never_fails_the_report_build(monkeypatch):
    from app.services import report_direct_po
    async def broken(*args, **kwargs):
        raise RuntimeError('boom')
    monkeypatch.setattr(t, 'auto_save', broken)
    run(report_direct_po.save_yearly_history(None, I, 'key', 'PO'))


def test_summary_names_the_two_years_of_the_change_and_any_newest_year_left_out():
    _, _, e = fixture()
    a, b, c = item(e, '2023-2024', '2024-05-01'), item(e, '2024-2025', '2025-05-01'), item(e, '2025-2026', '2026-05-01')
    b['batch'], b['batch_label'] = 'B2', 'DS 2022-2026'
    b['outcomes'][0]['percent'] = 48
    c['basis_key'] = 'calculated differently'
    s = t.comparison([a, b, c], 'PO1')['summary']
    assert s['last_change'] == -12
    assert s['change_from']['academic_year'] == '2023-2024' and s['change_to']['academic_year'] == '2024-2025'
    assert s['change_to']['batch_label'] == 'DS 2022-2026' and s['change_same_batch'] is False
    assert s['newest_not_compared']['academic_year'] == '2025-2026'
    s = t.comparison([a, b], 'PO1')['summary']
    assert s['newest_not_compared'] is None
    s = t.comparison([a], 'PO1')['summary']
    assert s['change_from'] is None and s['change_to'] is None and s['newest_not_compared'] is None
