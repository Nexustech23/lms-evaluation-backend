import asyncio
import io
import json
from copy import deepcopy

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook

from app.services import outcome_heatmap as h, report_store
from tests.test_report_direct_po import fixture
from tests.test_report_co_register import world, I, P, D, B, OTHER
from bson import ObjectId


def run(task):
    return asyncio.run(task)


@pytest.fixture(autouse=True)
def no_transport(monkeypatch):
    async def dispatch(*args, **kwargs):
        pass
    monkeypatch.setattr(h.report_jobs, 'dispatch', dispatch)


def setup(n=12, rules='consolidated-co-v2'):
    db = world(0); uid = ObjectId()
    db.database.users.insert_one({'_id': uid, 'role': 2, 'fullName': 'Test admin'})
    db.database.instituteDetails.update_one({'_id': I}, {'$set': {'user_id': uid}})
    db.database.programmeDetails.update_one({'_id': P}, {'$set': {'total_semesters': 3}})
    source, matrix = fixture()
    source['scope'] = {'programme': str(P), 'batch': str(B), 'semester': None}
    source['rules'] = rules
    for row in source['courses']:
        row['scale'] = 3
        row['_students'] = [{'key': f'anon{i}', 'name': 'PRIVATE STUDENT', 'roll_no': 'PRIVATE ROLL',
            'cos': {co['code']: {'percent': 80, 'status': 'ready'} for co in row['cos']}} for i in range(n)]
        for co in row['cos']:
            co['categories'] = [{'category':'CT1','component':'internal','weight':100,'level':co['score'],'achievement_percent':80}]
    key = h.scope_key(I, str(P), str(B), None)
    async def seed():
        generation = await report_store.reserve(db, I, key, source['scope'], 'consolidated-co')
        co = await report_store.publish(db, I, key, generation, source, report_type='consolidated-co', source_revision=0)
        po = h.po_source.compose(co, matrix, {'value':60})
        generation = await report_store.reserve(db, I, key, source['scope'], 'direct-po')
        await report_store.publish(db, I, key, generation, po, report_type='direct-po', source_revision=0)
        specific = deepcopy(matrix)
        for group in specific['groups']:
            for col in group['columns']: col['code'] = col['code'].replace('PO','PSO')
        for row in specific['courses']['items']:
            for co_row in row['co_rows']: co_row['weights'] = {k.replace('PO','PSO'): v for k,v in co_row['weights'].items()}
        pso = h.pso_source.compose(co, specific, {'value':70})
        generation = await report_store.reserve(db, I, key, source['scope'], 'pso-attainment')
        await report_store.publish(db, I, key, generation, pso, report_type='pso-attainment', source_revision=0)
        return co
    co = run(seed())
    return db, {'role':2,'user_id':str(uid)}, co


def read(db, outcome='CO', **params):
    return run(h.read(db, I, outcome, **params))


def test_cells_reuse_levels_and_percentages_without_mixing_units_or_programmes():
    db, _, _ = setup()
    co = h.view(read(db))
    assert co['scope']['programme'] == str(P) and co['scope']['batch'] == str(B)
    assert co['data']['unit'] == 'level'
    assert co['data']['rows'][0]['cells']['CO1']['value'] == 3
    assert co['data']['rows'][0]['cells']['CO2']['status'] == 'below'
    po = h.view(read(db, 'PO'))
    assert po['data']['unit'] == '%'
    assert po['data']['rows'][0]['cells']['PO1']['value'] == 75
    assert po['data']['rows'][0]['cells']['PO2']['value'] == 0
    assert po['data']['rows'][0]['cells']['PO2']['status'] == 'below'
    assert po['data']['rows'][0]['cells']['PO3']['status'] == 'unmapped'
    pso = h.view(read(db, 'PSO'))
    assert pso['data']['columns'][0]['code'] == 'PSO1'
    assert pso['data']['rows'][0]['cells']['PSO1']['target'] == 70


def test_small_groups_suppress_scores_and_derived_target_reasons_in_details():
    db, _, _ = setup(4)
    for outcome, code in [('CO','CO1'),('PO','PO1'),('PSO','PSO1')]:
        source = read(db, outcome)
        c = h.view(source)['data']['rows'][0]['cells'][code]
        assert c['status'] == 'suppressed' and c['value'] is None and c['students'] is None
        detail = h.detail(source, 'a', code)
        assert 'PRIVATE STUDENT' not in json.dumps(detail)
        assert all(e.get('score') is None and e.get('achievement_percent') is None for e in detail['course']['evidence'])
        assert 'CO target met' not in json.dumps(detail)


def test_no_raw_student_or_mark_payload_in_overview_detail_or_exports():
    db, _, _ = setup()
    envelope = read(db, 'PO')
    public = h.view(envelope, export=True)
    detail = h.detail(envelope, 'a', 'PO1')
    assert 'PRIVATE' not in json.dumps(public) + json.dumps(detail)
    assert '_students' not in json.dumps(public) + json.dumps(detail)
    assert detail['course']['attained_weight'] == 3 and detail['course']['total_weight'] == 4
    book = load_workbook(io.BytesIO(h.workbook(public)))
    assert book['Attainment heatmap']['F2'].value == 75
    assert 'PRIVATE' not in str(list(book['Cell values and status'].values))
    assert 'PRIVATE' not in h.pdf_html(public)


@pytest.mark.parametrize('value,target,scale,source_status,n,stale,status',[
    (0,2,3,'ready',12,False,'below'),(3,2,3,'ready',12,False,'met'),
    (3,None,3,'ready',12,False,'target_missing'),(3,9,3,'ready',12,False,'target_missing'),
    (None,2,3,'ready',12,False,'unavailable'),(3,2,3,'ready',9,False,'suppressed'),
    (3,2,3,'ready',12,True,'stale'),(99,2,3,'ready',12,False,'unavailable'),
    (True,2,3,'ready',12,False,'unavailable'),(0,2,3,'not_mapped',0,False,'unmapped')])
def test_zero_unknown_target_scale_unmapped_and_stale_are_distinct(value,target,scale,source_status,n,stale,status):
    assert h.cell('CO1','Statement',value,target,scale,source_status,n,stale)['status'] == status


def test_search_status_pagination_and_export_all_matching_rows():
    db, _, _ = setup()
    source = read(db)
    public = h.view(source, page_size=1)
    assert public['data']['total'] == 2 and len(public['data']['rows']) == 1
    assert len(h.view(source, export=True)['data']['rows']) == 2
    assert h.view(source, search='Physics a')['data']['total'] == 1
    assert h.view(source, search='missing')['data']['total'] == 0
    assert h.view(source, status='below')['data']['total'] == 2
    with pytest.raises(HTTPException): h.view(source, page_size=100)
    with pytest.raises(HTTPException): h.detail(source, 'foreign', 'CO1')


def test_revision_change_greys_old_cells_and_rejects_mismatched_export_observation():
    db, _, _ = setup()
    old = read(db, 'PO')
    db.database.report_source_revisions.insert_one({'_id':str(I),'revision':1})
    source = read(db, 'PO', report_id=old['report_id'], expected_revision=1)
    c = h.view(source)['data']['rows'][0]['cells']['PO1']
    assert source['stale'] and c['status'] == 'stale' and c['value'] == 75 and c['gap'] is None
    with pytest.raises(HTTPException): read(db, 'PO', report_id=old['report_id'], expected_revision=0)


def test_missing_snapshot_returns_scope_filters_without_a_fake_zero_heatmap():
    db = world(0)
    value = h.view(read(db))
    assert value['data'] is None and value['state'] == 'updating'
    assert value['filters']['batches']
    assert db.database.report_builds.count_documents({}) == 1


def test_stale_page_repairs_missing_dispatch_but_pinned_reads_never_queue():
    db, _, _ = setup()
    old = read(db, 'PO')
    db.database.report_source_revisions.insert_one({'_id': str(I), 'revision': 1})
    pinned = read(db, 'PO', report_id=old['report_id'], expected_revision=1)
    assert pinned['stale'] and db.database.report_builds.count_documents({}) == 0
    first = read(db, 'PO'); second = read(db, 'PO')
    assert first['state'] == 'updating' and first['job']['job_id'] == second['job']['job_id']
    assert db.database.report_builds.count_documents({}) == 1
    assert first['data']['report_id'] == old['report_id']


def test_source_projection_never_reads_or_grades_answer_records():
    db, _, _ = setup()
    original = db.__class__.__getitem__
    class Guarded(db.__class__):
        def __getitem__(self, name):
            assert name not in ('answerDetails','newsavedDocs','evaluationDetails','studentDetails')
            return original(self, name)
    db.__class__ = Guarded
    assert h.view(read(db, 'PSO'))['data']['total'] == 2


def test_single_outcome_filter_changes_columns_and_summary_without_averaging_co_codes():
    db, _, _ = setup()
    selected = h.view(read(db, 'PO'), outcome_code='PO1', export=True)
    assert [c['code'] for c in selected['data']['columns']] == ['PO1']
    assert len(selected['data']['outcome_options']) == 3
    assert selected['data']['summary'] == {'met':1,'below':1}
    with pytest.raises(HTTPException): h.view(read(db), outcome_code='PSO1')


def test_compatible_legacy_core_format_is_supported_but_unknown_rules_have_no_verdict():
    db, _, _ = setup(rules='consolidated-co-v1')
    assert not read(db)['stale'] and h.view(read(db))['data']['rows'][0]['cells']['CO1']['status'] == 'met'
    db, _, _ = setup(rules='unknown-format')
    assert read(db)['stale'] and h.view(read(db))['data']['rows'][0]['cells']['CO1']['status'] == 'stale'
    assert read(db, 'PO')['stale']


def test_compact_cache_contains_no_private_payload_and_rechecks_manifest_authority():
    db, _, _ = setup()
    source = read(db)
    assert '_students' not in json.dumps(source['data']) and 'PRIVATE' not in json.dumps(source['data'])
    assert h._CACHE and all('PRIVATE' not in json.dumps(v['data']) for v in h._CACHE.values())
    db.database.report_manifests.update_one({'_id':source['report_id']},{'$set':{'state':'prepared'}})
    with pytest.raises(HTTPException): read(db)


def test_missing_frozen_co_dependency_masks_percentages_and_explains_unknown_coverage():
    db, _, _ = setup()
    po = read(db, 'PO')
    db.database.report_manifests.delete_one({'_id': po['data']['dependency']['report_id']})
    cell = h.view(read(db, 'PO'))['data']['rows'][0]['cells']['PO1']
    assert cell['value'] is None and cell['label'] == 'Assessed-student coverage unavailable'


def test_manual_rebuild_reuses_existing_durable_queue_only_on_explicit_request(monkeypatch):
    db, _, _ = setup(); called = []
    async def dispatch(job): called.append(job['report_type'])
    monkeypatch.setattr(h.report_jobs, 'dispatch', dispatch)
    assert h.view(read(db, 'PO'))['data']['total'] == 2 and not called
    job = run(h.rebuild(db, I, 'PO'))
    assert job['job']['state'] == 'queued' and called == ['direct-po']
    assert db.database.report_builds.count_documents({}) == 1


def test_formula_strings_and_html_remain_literal_in_exports():
    db, _, _ = setup()
    source = read(db)
    source['data']['courses'][0]['name'] = '=SUM(A1)<script>'
    public = h.view(source, export=True)
    book = load_workbook(io.BytesIO(h.workbook(public)))
    cell = next(r[0] for r in book['Attainment heatmap'] if str(r[0].value).startswith('=SUM'))
    assert cell.data_type == 's' and '<script>' not in h.pdf_html(public)


def test_actual_http_role_snapshot_kind_tenant_and_cell_contracts():
    from app.api.routers import outcome_heatmap as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db, identity, _ = setup()
    app = FastAPI(); app.include_router(router.router)
    app.dependency_overrides[get_current_identity] = lambda: identity
    app.dependency_overrides[get_database] = lambda: db
    async def scenario():
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            r = await client.get('/reports/outcome-heatmap', params={'outcome':'PO'})
            assert r.status_code == 200
            data = r.json(); params = {k:v for k,v in data['scope'].items() if v is not None}
            params.update(outcome='PO',report_id=data['report_id'],expected_revision=data['current_revision'],course='a',code='PO1')
            assert (await client.get('/reports/outcome-heatmap/cell',params=params)).json()['course']['selected']['value'] == 75
            params['outcome']='CO'
            assert (await client.get('/reports/outcome-heatmap/cell',params=params)).status_code == 404
            identity['role']=3
            assert (await client.get('/reports/outcome-heatmap')).status_code == 403
            identity['role']=2
            assert (await client.get('/reports/outcome-heatmap',params={'programme':str(OTHER)})).status_code == 404
    run(scenario())


def test_semester_order_sorts_by_semester_then_course_name(monkeypatch):
    from app.services import outcome_heatmap as heatmap
    def row(i, name, sem, batch='B1'):
        return {'id': i, 'name': name, 'batch': batch, 'semester': sem, 'cells': {'CO1': {'status': 'met'}}}
    fake = [row('1', 'Zoology', 1), row('2', 'Algebra', 3), row('3', 'Physics', 1), row('4', 'Biology', None), row('5', 'Algebra', 1, 'B2'), row('6', 'Algebra', 1, 'B1')]
    monkeypatch.setattr(heatmap, 'rows', lambda envelope: (fake, [{'code': 'CO1'}]))
    envelope = {'family': 'CO', 'data': {'generated_at': 'now'}}
    names = lambda sort: [(r['name'], r['semester'], r['batch']) for r in heatmap.view(envelope, sort=sort, page_size=50)['data']['rows']]
    assert names('semester') == [('Algebra', 1, 'B1'), ('Algebra', 1, 'B2'), ('Physics', 1, 'B1'), ('Zoology', 1, 'B1'), ('Algebra', 3, 'B1'), ('Biology', None, 'B1')]
    assert names('course')[0][0] == 'Algebra' and names('course')[-1][0] == 'Zoology'
    import pytest
    with pytest.raises(Exception):
        heatmap.view(envelope, sort='random')
