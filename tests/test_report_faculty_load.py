import asyncio
import io
from datetime import date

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
    assert len(book.sheetnames) == 5 and 'Teachers without courses' in book.sheetnames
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


DEC, JAN, JUN, JUL = date(2026, 12, 3), date(2027, 1, 5), date(2027, 6, 30), date(2027, 7, 1)


@pytest.mark.parametrize('batch, duration, today, expected', [
    ({'batch_name': 'CSE 2023-2027', 'total_semesters': 8}, 4, DEC, (7, 'running')),
    ({'batch_name': 'CSE 2023-27', 'total_semesters': 8}, 4, JAN, (8, 'running')),
    ({'batch_name': 'CSE 2023-2027', 'total_semesters': 8}, 4, JUN, (8, 'running')),
    ({'batch_name': 'CSE 2023-2027', 'total_semesters': 8}, 4, JUL, (None, 'finished')),
    ({'batch_name': 'CSE 2026-2030', 'total_semesters': 8}, 4, DEC, (1, 'running')),
    ({'batch_name': 'CSE 2027-2031', 'total_semesters': 8}, 4, DEC, (None, 'not_started')),
    ({'batch_name': 'wrong 2020-2024', 'start_year': 2025, 'total_semesters': 8}, 4, DEC, (3, 'running')),
    ({'batch_name': 'CSE 2023-2027'}, 4, JUL, (None, 'finished')),
    ({'batch_name': 'CSE 2025-2029'}, None, DEC, (3, 'running')),
    ({'batch_name': '56-66', 'total_semesters': 8}, 4, DEC, (None, 'unknown')),
    ({'batch_name': 'Room 2025', 'total_semesters': 8}, 4, DEC, (None, 'unknown')),
    ({'batch_name': None, 'start_year': True}, 4, DEC, (None, 'unknown')),
    ({'batch_name': 'MBA 2025-2027', 'total_semesters': 6}, 2, DEC, (None, 'unknown'))])
def test_current_semester_is_worked_out_and_never_guessed(batch, duration, today, expected):
    assert service.current_semester(batch, duration, today) == expected


def test_programme_length_wins_over_an_incomplete_batch():
    batch = {'batch_name': 'CSE 2023-2027', 'total_semesters': 6}
    assert service.current_semester(batch, 4, DEC, 8) == (7, 'running')
    assert service.current_semester(batch, 4, DEC, 12) == (None, 'unknown')
    assert service.current_semester(batch, 4, DEC, 0) == (None, 'unknown')


def test_current_session_keeps_only_running_courses_and_reports_unknown_batches():
    db = world()
    db.database.batchDetails.update_one({'_id': B}, {'$set': {'batch_name': 'CSE 2025-2029', 'total_semesters': 8}})
    db.database.subjectDetails.update_many({'institute_id': I}, {'$set': {'batch_id': B, 'semester': 1}})
    db.database.subjectDetails.update_one({'subject_code': 'S0'}, {'$set': {'semester': 3}})
    now = build(db, session='current', today=DEC)
    assert [c['code'] for c in now['courses']['items']] == ['S0']
    assert now['summary']['assigned_periods'] == 3 and now['summary']['average_periods'] == 3
    assert now['session']['unknown_courses'] == 0
    assert now['session']['batches'][0]['semester'] == 3 and now['session']['batches'][0]['state'] == 'running'
    assert build(db, today=DEC)['summary']['courses'] == 7
    db.database.batchDetails.update_one({'_id': B}, {'$set': {'batch_name': 'Evening'}})
    unknown = build(db, session='current', today=DEC)
    assert unknown['summary']['courses'] == 0 and unknown['session']['unknown_courses'] == 7
    assert unknown['session']['unknown_batches'] == 1
    assert 'left out' in service.pdf_html(unknown)
    with pytest.raises(HTTPException):
        build(db, session='weekly')


def test_free_teachers_are_judged_on_the_whole_college_and_unknown_is_not_free():
    db = world()
    free = ObjectId()
    db.database.facultyDetails.insert_one({'_id': free, 'user_id': ObjectId(), 'institute_id': I, 'designation': 'Lecturer'})
    db.database.facultyDetails.update_one({'_id': F2}, {'$set': {'is_active': True}})
    assert [f['id'] for f in build(db)['free_faculty']] == [str(free)] and build(db)['summary']['free'] == 1
    # F2 teaches only one course; a scope without it must not call F2 free.
    db.database.subjectDetails.update_one({'subject_code': 'S2'}, {'$set': {'department_id': ObjectId()}})
    assert [f['id'] for f in build(db, department=str(D))['free_faculty']] == [str(free)]
    # Batches with no readable year: nobody is called free because of them.
    db.database.batchDetails.update_many({}, {'$set': {'batch_name': 'Evening'}})
    assert [f['id'] for f in build(db, session='current', today=DEC)['free_faculty']] == [str(free)]
    db.database.facultyDetails.update_one({'_id': free}, {'$set': {'is_active': False}})
    assert build(db)['free_faculty'] == []


def test_subjects_departments_semesters_and_gap_filter():
    db = world()
    db.database.subjectDetails.update_many({'subject_code': {'$in': ['S0', 'S6']}}, {'$set': {'subject_name': 'Physics'}})
    db.database.subjectDetails.update_one({'subject_code': 'S6'}, {'$set': {'subject_name': ' physics '}})
    result = build(db)
    one = next(f for f in result['faculty_load'] if f['id'] == str(F1))
    assert one['courses'] == 3 and one['subjects'] == 2
    assert sum(s['courses'] for s in one['semesters']) == 3 and sum(s['periods'] for s in one['semesters']) == 10
    assert result['summary']['average_periods'] == 5
    coverage = result['department_coverage']
    assert sum(g['assigned'] for g in coverage) == 4 and sum(g['unassigned'] + g['unresolved'] for g in coverage) == 3
    assert build(db, status='gaps')['courses']['total'] == 3


@pytest.mark.parametrize('lang, title', [('en', 'Faculty Teaching Load'), ('hi', 'संकाय शिक्षण भार'),
                                         ('bn', 'শিক্ষকের শিক্ষণ কাজের ভার'), ('xx', 'Faculty Teaching Load')])
def test_pdf_speaks_the_readers_language_and_asks_about_zero_periods(lang, title):
    from app.services.report_faculty_load_pdf import TEXT
    report = build(world(), export=True)
    markup = service.pdf_html(report, lang)
    assert title in markup and 'Physics' not in title
    column = {'hi': 1, 'bn': 2}.get(lang, 0)
    assert TEXT['unresolved'][column] in markup and TEXT['free'][column] in markup
    assert TEXT['zero'][column].format(field=TEXT['periods'][column]) in markup
    assert 'None' not in markup
    for words in TEXT.values():
        assert len(words) == 3 and all(words)
