import asyncio
import io

import httpx
import pytest
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import load_workbook

from app.services import report_course_pass as report
from tests.test_report_co_register import world as catalogue_world, I, OTHER, P, D, B, FOREIGN


def world():
    db = catalogue_world(4)
    for i in range(12):
        db.database.academic_transcripts.insert_one({'institute_id': I, 'batch_id': B, 'semester_no': 1,
            'student_id': f'ROLL{i}', 'subjects': [
                {'subject': 'Course 000', 'grade': 'A' if i < 8 else 'U'},
                {'subject': 'Course 002', 'grade': 'F'}]})
    return db


def build(db, **kwargs):
    return asyncio.run(report.build(db, I, **kwargs))


def test_final_grade_formula_true_zero_and_missing_not_zero():
    result = build(world())
    courses = {r['code']: r for r in result['courses']['items']}
    assert (courses['S0']['appeared'], courses['S0']['passed'], courses['S0']['failed'], courses['S0']['pass_pct']) == (12, 8, 4, 66.7)
    assert courses['S2']['pass_pct'] == 0 and courses['S2']['passed'] == 0
    assert courses['S1']['pass_pct'] is None and courses['S1']['status'] == 'no_results'
    assert result['summary']['available'] == 2 and result['summary']['no_results'] == 2
    assert result['courses']['items'][0]['code'] == 'S2'
    assert 'ROLL' not in str(result)


def test_archived_results_neither_inflate_counts_nor_conflict_with_live_results():
    db=world()
    for field,value in [('is_deleted',True),('deleted',True),('is_active',False)]:
        for student in ['ROLL0','ARCHIVED-EXTRA']:
            db.database.academic_transcripts.insert_one({'institute_id':I,'batch_id':B,'semester_no':1,
                'student_id':student,field:value,'subjects':[{'subject':'Course 000','grade':'A'}]})
    row=next(r for r in build(db)['courses']['items'] if r['code']=='S0')
    assert (row['appeared'],row['passed'],row['failed'],row['conflicts'])==(12,8,4,0)


def test_unknown_stale_and_duplicate_results_do_not_become_failures():
    db = world()
    for sid, grade, stale in [('X', '?', False), ('Y', 'A', True), ('Z', '', False)]:
        db.database.academic_transcripts.insert_one({'institute_id': I, 'batch_id': B, 'semester_no': 1,
            'student_id': sid, 'is_stale': stale, 'subjects': [{'subject': 'Course 000', 'grade': grade}]})
    duplicate = {'institute_id': I, 'batch_id': B, 'semester_no': 1, 'student_id': 'ROLL0',
                 'subjects': [{'subject': 'Course 000', 'grade': 'A'}]}
    db.database.academic_transcripts.insert_one(duplicate)
    course = next(r for r in build(db)['courses']['items'] if r['code'] == 'S0')
    assert (course['appeared'], course['passed'], course['failed']) == (11, 7, 4)
    assert (course['unclassified'], course['stale'], course['conflicts']) == (2, 1, 1)
    assert course['needs_review']


def test_suppression_is_identical_in_json_excel_and_pdf():
    db = world()
    db.database.academic_transcripts.delete_many({'student_id': {'$in': ['ROLL9', 'ROLL10', 'ROLL11']}})
    data = build(db, export=True)
    assert data['summary']['suppressed'] == 2 and data['comparison'] == []
    row = next(r for r in data['courses']['items'] if r['code'] == 'S0')
    assert all(row[key] is None for key in report.METRICS)
    book = load_workbook(io.BytesIO(report.workbook(data)))
    assert all(book.active.cell(2, c).value is None for c in range(7, 14))
    assert 'suppressed' in report.pdf_html(data)


def test_same_name_in_another_batch_not_merged_and_ambiguous_names_not_guessed():
    db = world()
    another = ObjectId()
    db.database.batchDetails.insert_one({'_id': another, 'institute_id': I, 'programme_id': P, 'department_id': D})
    db.database.subjectDetails.insert_one({'institute_id': I, 'programme_id': P, 'department_id': D,
        'batch_id': another, 'subject_name': 'Course 000', 'semester': 1, 'subject_code': 'OTHER'})
    assert next(r for r in build(db)['courses']['items'] if r['code'] == 'OTHER')['status'] == 'no_results'
    db.database.subjectDetails.insert_one({'institute_id': I, 'programme_id': P, 'department_id': D,
        'batch_id': B, 'subject_name': 'Course 000', 'semester': 1, 'subject_code': 'DUP'})
    result = build(db)
    assert result['unresolved_entries']
    assert next(r for r in result['courses']['items'] if r['code'] == 'S0')['status'] == 'no_results'


def test_explicit_code_resolves_name_collision_but_foreign_id_does_not_fallback():
    db = world()
    db.database.academic_transcripts.update_many({}, {'$set': {'subjects': [
        {'subject': 'Course 000', 'subject_code': 'S0', 'grade': 'B-'},
        {'subject': 'Course 002', 'subject_id': FOREIGN, 'grade': 'A'}]}})
    result = build(db)
    assert next(r for r in result['courses']['items'] if r['code'] == 'S0')['pass_pct'] == 100
    assert next(r for r in result['courses']['items'] if r['code'] == 'S2')['status'] == 'no_results'
    assert result['unresolved_entries']


def test_filters_scope_isolation_safe_download_and_pagination():
    db = world()
    db.database.academic_transcripts.insert_one({'institute_id': OTHER, 'batch_id': B, 'student_id': 'SECRET',
        'semester_no': 1, 'subjects': [{'subject': 'Course 000', 'grade': 'A'}]})
    data = build(db, search='S0', page_size=1)
    assert data['courses']['total'] == 1 and data['summary']['courses'] == 4
    assert data['courses']['items'][0]['appeared'] == 12
    assert build(db, status='below_target')['courses']['total'] == 1
    assert build(db, status='review')['courses']['total'] == 0
    assert build(db, semester=2)['summary']['available'] == 0
    assert len(build(db, page_size=1, export=True)['courses']['items']) == 4
    db.database.subjectDetails.update_one({'subject_code': 'S0'}, {'$set': {'subject_name': '=HYPERLINK("x") <script>'}})
    data = build(db, search='S0')
    book = load_workbook(io.BytesIO(report.workbook(data)))
    assert book.active['F2'].data_type == 's'
    assert '&lt;script&gt;' in report.pdf_html(data) and '<script>' not in report.pdf_html(data)
    assert db.database.report_outbox.count_documents({}) == 0
    for kwargs, code in [({'programme': str(FOREIGN)},404), ({'department':'bad'},400), ({'status':'fail'},400)]:
        with pytest.raises(HTTPException) as error:
            build(db, **kwargs)
        assert error.value.status_code == code


def test_duplicate_subject_entries_and_repeated_student_case_are_conflicts():
    db = world()
    db.database.academic_transcripts.update_one({'student_id':'ROLL0'}, {'$set': {'subjects': [
        {'subject':'Course 000','grade':'A'}, {'subject':'Course 000','grade':'F'}]}})
    row = next(r for r in build(db)['courses']['items'] if r['code'] == 'S0')
    assert row['conflicts'] == 1 and row['appeared'] == 11


def test_authenticated_routes_role_guard_and_scoped_exports():
    from app.main import app
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db = world()
    user_id = ObjectId()
    db.database.users.insert_one({'_id':user_id,'role':2})
    db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':user_id}})
    saved = app.dependency_overrides.copy()
    app.dependency_overrides[get_database] = lambda: db
    identity = dict(user_id=str(user_id), role=2)
    app.dependency_overrides[get_current_identity] = lambda: identity
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            response = await client.get('/reports/course-pass-percentage',params={'search':'S0'})
            assert response.status_code == 200 and response.json()['courses']['total'] == 1
            assert response.headers['cache-control'] == 'no-store'
            response = await client.get('/reports/course-pass-percentage/export',params={'search':'S0'})
            assert response.status_code == 200
            assert load_workbook(io.BytesIO(response.content)).active.max_row == 2
            app.dependency_overrides[get_current_identity] = lambda: dict(user_id=str(user_id),role=3)
            assert (await client.get('/reports/course-pass-percentage')).status_code == 403
    try:
        asyncio.run(run())
    finally:
        app.dependency_overrides.clear(); app.dependency_overrides.update(saved)
