import asyncio
import io

import httpx
import pytest
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import load_workbook

from app.services import report_faculty_load as service
from tests.test_report_co_register import world as catalogue_world, I, OTHER, P, D, B, FOREIGN

F1, F2, U1, U2, UF = [ObjectId() for _ in range(5)]


def world():
    db = catalogue_world(7)
    db.database.facultyDetails.insert_many([
        {'_id': F1, 'user_id': U1, 'institute_id': I, 'employee_code': 'EMP01', 'designation': 'Professor', 'is_active': True},
        {'_id': F2, 'user_id': U2, 'institute_id': I, 'employee_code': 'EMP02', 'designation': 'Lecturer', 'is_active': False},
        {'_id': FOREIGN, 'user_id': UF, 'institute_id': OTHER}])
    db.database.users.insert_many([
        {'_id': U1, 'fullName': 'Dr. Anita Rao', 'role': 3, 'institute_id': I},
        {'_id': U2, 'fullName': 'Dr. Rohan Sen', 'role': 3, 'institute_id': I},
        {'_id': UF, 'fullName': 'Secret teacher', 'role': 3, 'institute_id': OTHER}])
    for i, (faculty, periods) in enumerate([(F1, 3), (str(U1), 2), (str(F2), 0), (None, None), (FOREIGN, -1), ('bad link', 10), (F1, 5)]):
        db.database.subjectDetails.update_one({'subject_code': f'S{i}'}, {'$set': {'faculty_id': faculty, 'teaching_periods': periods, 'credits': 4}})
    return db


def build(db, **kwargs):
    return asyncio.run(service.build(db, I, **kwargs))


def test_unique_faculty_links_legacy_aliases_zero_and_gaps():
    report = build(world())
    counts = report['summary']
    assert (counts['courses'], counts['assigned'], counts['faculty'], counts['gaps']) == (7, 4, 2, 3)
    assert counts['assigned_periods'] == 10 and counts['assigned_credits'] == 16
    assert counts['unassigned'] == 1 and counts['unresolved'] == 2
    assert (counts['periods_missing'], counts['periods_invalid'], counts['periods_zero']) == (1, 1, 1)
    staff = {f['id']: f for f in report['faculty_load']}
    assert staff[str(F1)]['courses'] == 3 and staff[str(F1)]['periods'] == 10
    assert staff[str(F2)]['periods'] == 0 and staff[str(F2)]['inactive']
    assert 'Secret teacher' not in str(report) and 'Secret course' not in str(report)
    assert str(UF) not in str(report) and str(FOREIGN) not in str(report)


def test_ambiguous_user_alias_is_not_guessed():
    db = world()
    db.database.facultyDetails.insert_one({'_id': ObjectId(), 'user_id': U1, 'institute_id': I})
    result = build(db)
    alias_row = next(r for r in result['courses']['items'] if r['code'] == 'S1')
    assert alias_row['allocation'] == 'unresolved' and alias_row['faculty_id'] is None
    assert result['summary']['assigned'] == 3


@pytest.mark.parametrize('change', [{'institute_id': OTHER}, {'role': 2}, {'fullName': ''}])
def test_bad_user_metadata_does_not_expose_or_invent_a_name(change):
    db = world()
    db.database.users.update_one({'_id': U1}, {'$set': change})
    result = build(db)
    staff = next(f for f in result['faculty_load'] if f['id'] == str(F1))
    assert staff['name'] == '' and staff['name_missing']
    assert staff['employee_code'] == 'EMP01'


def test_filters_do_not_change_scope_totals_and_gaps_remain_visible():
    db = world()
    result = build(db, faculty=str(F1), page_size=1)
    assert result['summary']['courses'] == 7 and result['matching_summary']['courses'] == 3
    assert len(result['courses']['items']) == 1 and result['courses']['total'] == 3
    assert len(result['matching_faculty']) == 1
    assert build(db, search='EMP01')['courses']['total'] == 3
    assert build(db, status='unassigned')['courses']['total'] == 1
    unresolved = build(db, status='unresolved')
    assert unresolved['courses']['total'] == 2 and unresolved['matching_faculty'] == []
    assert unresolved['matching_summary']['assigned_periods'] is None
    assert build(db, search='nothing')['courses']['items'] == []


def test_unavailable_periods_are_not_zero_and_unassigned_periods_are_not_staff_load():
    db = world()
    db.database.subjectDetails.update_many({'institute_id': I}, {'$set': {'teaching_periods': None}})
    assert build(db)['summary']['assigned_periods'] is None
    db.database.subjectDetails.update_one({'subject_code': 'S3'}, {'$set': {'teaching_periods': 999}})
    assert build(db)['summary']['assigned_periods'] is None
    db.database.subjectDetails.update_one({'subject_code': 'S0'}, {'$set': {'teaching_periods': 0}})
    assert build(db)['summary']['assigned_periods'] == 0


def test_ownership_scope_validation_and_read_only():
    db = world()
    for kwargs, code in [({'faculty': str(FOREIGN)}, 404), ({'faculty': 'bad'}, 400),
                         ({'programme': str(FOREIGN)}, 404), ({'status': 'overloaded'}, 400)]:
        with pytest.raises(HTTPException) as error:
            build(db, **kwargs)
        assert error.value.status_code == code
    build(db, programme=str(P), department=str(D), batch=str(B))
    assert db.database.report_outbox.count_documents({}) == 0


def test_empty_scope_does_not_claim_underload():
    db = world()
    db.database.subjectDetails.delete_many({'institute_id': I})
    result = build(db)
    assert result['summary']['courses'] == 0 and result['summary']['assigned_periods'] is None
    assert result['faculty_load'] == [] and result['courses']['items'] == []


def test_downloads_all_matching_courses_and_safe_names():
    db = world()
    db.database.users.update_one({'_id': U1}, {'$set': {'fullName': '=HYPERLINK("x") <script>'}})
    report = build(db, faculty=str(F1), page_size=1, export=True)
    book = load_workbook(io.BytesIO(service.workbook(report)))
    assert book['Matching allocations'].max_row == 4
    cell = book['Matching allocations']['G2']
    assert cell.value.startswith('=') and cell.data_type == 's'
    assert len(book.sheetnames) == 4
    markup = service.pdf_html(report)
    assert '<script>' not in markup and '&lt;script&gt;' in markup
    assert 'weekly' in markup and 'delivered hours' in markup


def test_http_authorisation_filters_and_export():
    from app.main import app
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    from app.models.user import INSTITUTE, FACULTY
    db, user = world(), ObjectId()
    db.database.users.insert_one({'_id': user})
    db.database.instituteDetails.update_one({'_id': I}, {'$set': {'user_id': user}})
    identity = {'role': INSTITUTE, 'user_id': str(user)}
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_database] = lambda: db
    app.dependency_overrides[get_current_identity] = lambda: identity
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.get('/reports/faculty-teaching-load', params={'faculty': str(F1), 'page_size': 1})
            assert result.status_code == 200 and result.headers['cache-control'] == 'no-store'
            assert len(result.json()['courses']['items']) == 1
            export = await client.get('/reports/faculty-teaching-load/export', params={'faculty': str(F1)})
            assert load_workbook(io.BytesIO(export.content))['Matching allocations'].max_row == 4
            identity['role'] = FACULTY
            assert (await client.get('/reports/faculty-teaching-load')).status_code == 403
    try:
        asyncio.run(scenario())
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
