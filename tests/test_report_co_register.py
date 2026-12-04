"""CO catalogue isolation, malformed entries and complete safe exports. Offline."""
import asyncio
import io

import pytest
from bson import ObjectId
from fastapi import HTTPException, Response
from openpyxl import load_workbook

from app.services import report_co_register as service
from tests.report_store_fakes import StoreDb

I, OTHER, P, D, B, FOREIGN = [ObjectId() for _ in range(6)]


def world(count=3):
    db = StoreDb()
    db.database.instituteDetails.insert_one({'_id': I, 'institute_type': 'college', 'institute_name': 'Test University'})
    db.database.programmeDetails.insert_one({'_id': P, 'institute_id': I, 'programme_name': 'B.Tech'})
    db.database.departmentDetails.insert_one({'_id': D, 'institute_id': I, 'programme_id': P, 'department_name': 'CSE'})
    db.database.batchDetails.insert_one({'_id': B, 'institute_id': I, 'programme_id': P, 'department_id': D, 'batch_name': '2026–2030'})
    db.database.programmeDetails.insert_one({'_id': FOREIGN, 'institute_id': OTHER, 'programme_name': 'Private programme'})
    for i in range(count):
        db.database.subjectDetails.insert_one({'institute_id': I, 'programme_id': P, 'department_id': D, 'batch_id': B,
            'subject_name': f'Course {i:03}', 'subject_code': f'S{i}', 'semester': 1 if i % 2 == 0 else 2,
            'co': [{'co_code': 'CO1', 'description': 'Explain algorithms'}] if i % 3 == 0 else
                  [{'co_code': 'CO1', 'description': ''}] if i % 3 == 1 else []})
    db.database.subjectDetails.insert_one({'institute_id': OTHER, 'programme_id': FOREIGN, 'subject_name': 'Secret course'})
    db.database.subjectDetails.insert_one({'institute_id': I, 'subject_name': 'Deleted', 'is_deleted': True})
    return db


def build(db, **kwargs):
    return asyncio.run(service.build(db, I, **kwargs))


def test_scope_reads_only_catalogues_and_never_exam_or_student_data():
    db = world()
    original = db.__class__.__getitem__
    class CatalogueOnly(StoreDb):
        def __getitem__(self, name):
            assert name in {'instituteDetails', 'programmeDetails', 'departmentDetails', 'batchDetails', 'subjectDetails'}
            return original(self, name)
    db.__class__ = CatalogueOnly
    data = build(db)
    assert data['summary'] == {'total': 3, 'with_entries': 2, 'missing': 1, 'incomplete': 1, 'documented': 1}
    assert data['coverage'][0] == {'id': str(P), 'name': 'B.Tech', 'documented': 1, 'incomplete': 1, 'missing': 1}
    assert len(data['filters']['programmes']) == 1
    assert 'Secret' not in str(data) and 'Private' not in str(data)
    assert db.database.report_outbox.count_documents({}) == 0


@pytest.mark.parametrize('raw,state,issue', [
    (None, 'missing', None), ([], 'missing', None),
    ([{'co_code': 'CO1', 'description': 'Valid'}], 'documented', None),
    ([{'co_code': '', 'description': 'Valid'}], 'incomplete', 'missing_code'),
    ([{'co_code': 'CO1', 'description': '   '}], 'incomplete', 'missing_statement'),
    ([{'co_code': 'CO1', 'description': 'A'}, {'co_code': ' co1 ', 'description': 'B'}], 'incomplete', 'duplicate_code'),
    (['Invalid legacy entry'], 'incomplete', 'missing_code'), ({'bad': 'legacy'}, 'incomplete', 'missing_statement'),
])
def test_documentation_status_is_not_academic_approval(raw, state, issue):
    rows, actual = service.outcome_rows(raw)
    assert actual == state
    if issue:
        assert issue in rows[0]['issues']


@pytest.mark.parametrize('field', ['programme', 'department', 'batch'])
def test_foreign_and_invalid_filter_ids_are_rejected(field):
    for value, code in [(str(FOREIGN), 404), ('bad-id', 400)]:
        with pytest.raises(HTTPException) as error:
            build(world(), **{field: value})
        assert error.value.status_code == code


def test_incompatible_programme_and_batch_are_rejected():
    db = world()
    new = ObjectId()
    db.database.programmeDetails.insert_one({'_id': new, 'institute_id': I})
    with pytest.raises(HTTPException) as error:
        build(db, programme=str(new), batch=str(B))
    assert error.value.status_code == 400


def test_search_status_and_pagination_do_not_change_scope_chart_counts():
    db = world(60)
    page = build(db, page_size=5, page=2, search='ALGORITHMS', status='documented')
    assert page['summary']['total'] == 60
    assert page['courses']['total'] == 20 and len(page['courses']['items']) == 5
    assert page['courses']['page'] == 2 and page['courses']['pages'] == 4
    assert all(c['status'] == 'documented' for c in page['courses']['items'])
    export = build(db, page_size=5, page=2, search='ALGORITHMS', status='documented', export=True)
    assert len(export['courses']['items']) == 20
    assert build(db, search='not found')['courses']['items'] == []
    assert build(db, semester=2)['summary']['total'] == 30


def test_empty_institution_and_out_of_range_page_are_honest():
    db = world(0)
    result = build(db, page=99)
    assert result['summary']['total'] == 0 and result['coverage'] == []
    assert result['courses']['items'] == [] and result['courses']['page'] == 1


def test_export_preserves_full_statements_and_neutralises_formulas():
    db = world(30)
    db.database.subjectDetails.update_one({'subject_code': 'S0'}, {'$set': {
        'subject_name': '=HYPERLINK("https://invalid", "x")',
        'co': [{'co_code': 'CO1', 'description': '<script>alert(1)</script> & "test"'}]}})
    report = build(db, export=True)
    book = load_workbook(io.BytesIO(service.workbook(report)))
    sheet = book.active
    assert sheet.max_row == 31  # Missing COs still have a course row.
    assert sheet['F2'].data_type == 's' and sheet['F2'].value.startswith('=')
    html = service.pdf_html(report)
    assert '<script>' not in html and '&lt;script&gt;' in html
    assert 'approval' in html and '2026' in html


def test_college_only_and_validation():
    db = world()
    for kwargs in [{'status': 'approved'}, {'semester': 0}, {'page_size': 101}]:
        with pytest.raises(HTTPException) as error:
            build(db, **kwargs)
        assert error.value.status_code == 400
    db.database.instituteDetails.update_one({'_id': I}, {'$set': {'institute_type': 'school'}})
    with pytest.raises(HTTPException) as error:
        build(db)
    assert error.value.status_code == 403


def test_route_role_checks_and_no_store(monkeypatch):
    from app.api.routers import reports_co_register as router
    from app.models.user import INSTITUTE, FACULTY
    from tests.test_reports_overview import database, ADMIN_USER
    with pytest.raises(HTTPException) as error:
        asyncio.run(router.course_outcome_register(Response(), identity={'role': FACULTY}, db=world()))
    assert error.value.status_code == 403
    async def report(*args, **kwargs):
        return {'ok': True}
    monkeypatch.setattr(service, 'build', report)
    response = Response()
    result = asyncio.run(router.course_outcome_register(response, identity={'role': INSTITUTE, 'user_id': str(ADMIN_USER)}, db=database()))
    assert result == {'ok': True} and response.headers['Cache-Control'] == 'no-store'


def test_http_register_and_excel_use_same_filters_and_enforce_role():
    import httpx
    from app.main import app
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    from app.models.user import INSTITUTE, FACULTY
    db = world(30)
    user = ObjectId()
    db.database.users.insert_one({'_id': user})
    db.database.instituteDetails.update_one({'_id': I}, {'$set': {'user_id': user}})
    identity = {'role': INSTITUTE, 'user_id': str(user)}
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_database] = lambda: db
    app.dependency_overrides[get_current_identity] = lambda: identity
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/reports/course-outcome-register', params={'status': 'missing', 'page_size': 5})
            assert response.status_code == 200
            assert response.headers['cache-control'] == 'no-store'
            data = response.json()
            assert data['courses']['total'] == 10 and len(data['courses']['items']) == 5
            grouped = await client.get('/reports/course-outcome-register', params={'grouped': 'true', 'page_size': 2, 'status':'attention'})
            assert grouped.status_code == 200
            assert grouped.json()['course_groups']['total'] == 20
            assert len(grouped.json()['course_groups']['items']) == 2
            attention_export = await client.get('/reports/course-outcome-register/export', params={'status':'attention'})
            assert attention_export.status_code == 200
            assert load_workbook(io.BytesIO(attention_export.content)).active.max_row == 21
            download = await client.get('/reports/course-outcome-register/export', params={'status': 'missing'})
            assert download.status_code == 200
            assert load_workbook(io.BytesIO(download.content)).active.max_row == 11
            assert (await client.get('/reports/course-outcome-register', params={'programme': str(FOREIGN)})).status_code == 404
            identity['role'] = FACULTY
            assert (await client.get('/reports/course-outcome-register')).status_code == 403
    try:
        asyncio.run(scenario())
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_group_pagination_keeps_all_batches_and_separates_programmes():
    db = world(0)
    for i in range(14):
        db.database.subjectDetails.insert_one({'institute_id': I, 'programme_id': P, 'department_id': D,
            'batch_id': B, 'subject_name': 'Physics', 'subject_code': f'P{i}', 'semester': 1,
            'co': [{'co_code':'CO1','description':f'Outcome {i}'}]})
    db.database.subjectDetails.insert_one({'institute_id':I,'programme_id':P,'subject_name':'Zoology','co':[]})
    grouped = build(db, grouped=True, page_size=1)
    assert grouped['course_groups']['total'] == 2
    assert len(grouped['course_groups']['items'][0]['offerings']) == 14
    assert len({r['id'] for r in grouped['course_groups']['items'][0]['offerings']}) == 14
    assert build(db,grouped=True,page_size=1,page=2)['course_groups']['items'][0]['name'] == 'Zoology'
    assert len(build(db,export=True)['courses']['items']) == 15
    extra = ObjectId()
    db.database.programmeDetails.insert_one({'_id':extra,'institute_id':I,'programme_name':'M.Tech'})
    db.database.subjectDetails.insert_one({'institute_id':I,'programme_id':extra,'subject_name':'Physics','co':[]})
    assert build(db,grouped=True)['course_groups']['total'] == 3
    assert 'Secret' not in str(grouped)


def test_attention_uses_academic_scope_and_reports_overflow_honestly():
    data = build(world(15),grouped=True,search='not found',status='documented')
    assert data['course_groups']['total'] == 0
    assert data['attention']['total'] == 10 and len(data['attention']['items']) == 5
    assert all(r['status']=='missing' for r in data['attention']['items'])
    scoped = build(world(3),grouped=True,semester=1)
    assert scoped['attention']['total'] == 1
    assert all(r['semester']==1 for r in scoped['attention']['items'])
