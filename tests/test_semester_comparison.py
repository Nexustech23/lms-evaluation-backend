import asyncio
import io
from copy import deepcopy

import pytest
from bson import ObjectId
from fastapi import FastAPI, HTTPException
from httpx import AsyncClient, ASGITransport
from openpyxl import load_workbook

from app.services import semester_comparison as s
from tests.test_report_co_register import world, I, P, D, B, OTHER, FOREIGN


def run(task):
    return asyncio.run(task)


def setup(n=12):
    db = world(0)
    uid = ObjectId()
    db.database.users.insert_one({'_id': uid, 'role': 2, 'fullName': 'Admin'})
    db.database.instituteDetails.update_one({'_id': I}, {'$set': {'user_id': uid}})
    db.database.programmeDetails.update_one({'_id': P}, {'$set': {'total_semesters': 3}})
    courses = []
    for sem in (1, 2):
        for j in range(2):
            cid = db.database.subjectDetails.insert_one({'institute_id': I, 'programme_id': P,
                'department_id': D, 'batch_id': B, 'semester': sem, 'credits': 4,
                'subject_name': f'Course {sem}.{j}', 'subject_code': f'C{sem}{j}'}).inserted_id
            courses.append((cid, sem))
    students = []
    for k in range(n):
        sid = db.database.studentDetails.insert_one({'institute_id': I, 'programme_id': P,
            'batch_id': B, 'name': f'Student {k+1}', 'enrollment_no': f'EN{k+1:03}',
            'roll_no': f'R{k+1:03}'}).inserted_id
        students.append(sid)
        for cid, sem in courses:
            db.database.StudentSubjectRelationModel.insert_one({'student_id': sid, 'subject_id': cid})
        for sem in (1, 2):
            db.database.academic_transcripts.insert_one({'institute_id': I, 'batch_id': B,
                'student_id': f'EN{k+1:03}', 'semester_no': sem, 'sgpa': 0 if k == 0 else 7+sem/10,
                'cgpa': 9.9, 'demo_seed': {'synthetic': True},
                'subjects': [{'subject_id': str(cid), 'grade': 'F' if k == 0 else 'A', 'marks': 0 if k == 0 else 75}
                             for cid, term in courses if term == sem]})
    return db, {'user_id': str(uid), 'role': 2}, students, courses


def build(db):
    chosen = run(s.scope(db, I, str(P), str(D), str(B)))[2]
    return s.compose(chosen, *run(s.inputs(db, I, chosen)))


def snapshot(db):
    return run(s.read(db, I, str(P), str(D), str(B)))


def test_complete_pass_rate_saved_sgpa_and_missing_semester_are_distinct():
    db, *_ = setup()
    data = snapshot(db)
    view = s.view(data)
    first, second, gap = view['rows']
    assert first['students'] == 12 and first['passed'] == 11 and first['pass_pct'] == 91.67
    assert first['average_sgpa'] == 6.51 and first['sgpa_students'] == 12
    assert first['grade_results'] == 24 and first['grades'] == {'F': 2, 'A': 22}
    assert gap['pass_pct'] is None and gap['average_sgpa'] is None and gap['state'] == 'no_data'
    assert view['latest']['semester'] == 2 and view['synthetic']
    assert '_students' not in view and 'Student 1' not in str(view)
    assert s.students(data, 1, 'EN001')['items'][0]['result']['sgpa'] == 0


@pytest.mark.parametrize('problem', ['duplicate', 'stale', 'missing_subject', 'unknown_grade', 'ambiguous_subject', 'missing_enrolment'])
def test_unverified_results_are_excluded_not_counted_as_failures(problem):
    db, _, students, courses = setup()
    query = {'student_id': 'EN002', 'semester_no': 1}
    record = db.database.academic_transcripts.find_one(query)
    if problem == 'duplicate':
        record.pop('_id'); db.database.academic_transcripts.insert_one(record)
    elif problem == 'stale':
        db.database.academic_transcripts.update_one(query, {'$set': {'is_stale': True}})
    elif problem == 'missing_subject':
        db.database.academic_transcripts.update_one(query, {'$set': {'subjects': record['subjects'][:1]}})
    elif problem == 'unknown_grade':
        record['subjects'][0]['grade'] = 'UNKNOWN'
        db.database.academic_transcripts.update_one(query, {'$set': {'subjects': record['subjects']}})
    elif problem == 'ambiguous_subject':
        record['subjects'][0] = {'subject': 'Nonexistent', 'grade': 'A'}
        db.database.academic_transcripts.update_one(query, {'$set': {'subjects': record['subjects']}})
    else:
        db.database.StudentSubjectRelationModel.delete_many({'student_id': students[1]})
    data = snapshot(db)
    row = s.view(data)['rows'][0]
    assert row['students'] == 11 and row['passed'] == 10 and row['needs_review'] == 1
    assert s.students(data, 1, status='review')['total'] == 1


def test_identity_aliases_merge_before_duplicate_detection_and_foreign_rows_are_excluded():
    db, _, students, _ = setup()
    doc = db.database.academic_transcripts.find_one({'student_id': 'EN001', 'semester_no': 1})
    doc.pop('_id'); doc['student_id'] = str(students[0])
    db.database.academic_transcripts.insert_one(doc)
    doc.pop('_id')
    db.database.academic_transcripts.insert_one({**doc, 'institute_id': OTHER})
    data = snapshot(db)
    assert data['audit']['duplicate_student_semesters'] == 1
    assert s.view(data)['rows'][0]['students'] == 11


def test_small_groups_and_missing_gpas_never_publish_zero_or_cgpa_substitutes():
    db, *_ = setup(9)
    data = snapshot(db)
    r = s.view(data)['rows'][0]
    assert r['state'] == 'suppressed' and r['students'] is None and r['grades'] == {} and r['average_sgpa'] is None
    db, *_ = setup()
    db.database.academic_transcripts.update_many({'semester_no': 1}, {'$unset': {'sgpa': ''}})
    assert s.view(snapshot(db))['rows'][0]['average_sgpa'] is None


def test_common_student_comparison_has_its_own_denominator_and_explicit_gap():
    db, *_ = setup()
    db.database.academic_transcripts.delete_many({'student_id': 'EN012', 'semester_no': 2})
    data = snapshot(db)
    common = s.view(data, basis='common')
    assert common['common_semesters'] == [1, 2] and common['common_students'] == 11
    assert common['rows'][0]['students'] == common['rows'][1]['students'] == 11
    assert common['rows'][2]['state'] == 'no_data'
    assert s.view(data)['rows'][0]['students'] == 12
    with pytest.raises(HTTPException):
        s.view(data, 3, 1)


def test_invalid_source_shapes_and_ambiguous_legacy_course_names_require_review():
    db, *_ = setup()
    db.database.academic_transcripts.update_one({'student_id': 'EN001', 'semester_no': 1}, {'$set': {'subjects': 42}})
    row = s.view(snapshot(db))['rows'][0]
    assert row['needs_review'] == 1 and row['students'] == 11
    db, *_ = setup()
    course = db.database.subjectDetails.find_one({'semester': 1})
    other = deepcopy(course); other.pop('_id'); other['subject_code'] = 'OTHER'
    db.database.subjectDetails.insert_one(other)
    r = db.database.academic_transcripts.find_one({'student_id': 'EN002', 'semester_no': 1})
    r['subjects'][0] = {'subject': course['subject_name'], 'grade': 'A'}
    db.database.academic_transcripts.update_one({'_id': r['_id']}, {'$set': {'subjects': r['subjects']}})
    assert s.view(snapshot(db))['rows'][0]['needs_review'] == 1


def test_multiple_batches_open_on_one_batch_and_mismatched_scope_is_refused():
    db, *_ = setup()
    other = db.database.batchDetails.insert_one({'institute_id': I, 'programme_id': P, 'department_id': D, 'batch_name': 'Other batch'}).inserted_id
    report = run(s.read(db, I))
    assert not report.get('needs_selection') and report['scope']['batch'] in (str(B), str(other))
    with pytest.raises(HTTPException): run(s.read(db, I, programme=str(FOREIGN), batch=str(B)))


def test_legacy_tgpa_is_used_but_invalid_gpa_is_not_zero():
    db, *_ = setup()
    db.database.academic_transcripts.update_many({'semester_no': 1}, {'$unset': {'sgpa': ''}, '$set': {'tgpa': 6.5}})
    assert s.view(snapshot(db))['rows'][0]['average_sgpa'] == 6.5
    db.database.academic_transcripts.update_many({'semester_no': 1}, {'$set': {'tgpa': float('nan')}})
    data = run(s.read(db, I, str(P), str(D), str(B), refresh=True))
    assert s.view(data)['rows'][0]['average_sgpa'] is None


def test_zero_credit_course_not_required_and_real_zero_pass_rate_survives():
    db, _, students, _ = setup()
    cid = db.database.subjectDetails.insert_one({'institute_id': I, 'programme_id': P, 'department_id': D,
        'batch_id': B, 'semester': 1, 'credits': 0, 'subject_name': 'Audit'}).inserted_id
    for sid in students:
        db.database.StudentSubjectRelationModel.insert_one({'student_id': sid, 'subject_id': cid})
    for r in db.database.academic_transcripts.find({'semester_no': 1}):
        for q in r['subjects']: q['grade'] = 'F'
        db.database.academic_transcripts.update_one({'_id': r['_id']}, {'$set': {'subjects': r['subjects'], 'sgpa': 0}})
    row = s.view(snapshot(db))['rows'][0]
    assert row['pass_pct'] == 0 and row['average_sgpa'] == 0 and row['students'] == 12


def test_common_sgpa_uses_a_fixed_valid_gpa_subset_across_semesters():
    db, *_ = setup()
    db.database.academic_transcripts.update_one({'student_id': 'EN002', 'semester_no': 2}, {'$unset': {'sgpa': ''}})
    data = snapshot(db)
    common = s.view(data, basis='common')
    assert common['common_students'] == 12 and common['common_sgpa_students'] == 11
    assert common['rows'][0]['sgpa_students'] == common['rows'][1]['sgpa_students'] == 11
    assert s.view(data)['rows'][0]['sgpa_students'] == 12


def test_snapshot_cache_pinning_scope_isolation_and_source_race(monkeypatch):
    db, *_ = setup()
    old = snapshot(db)
    assert snapshot(db)['report_id'] == old['report_id']
    db.database.academic_transcripts.update_many({'semester_no': 1}, {'$set': {'sgpa': 10}})
    db.database.report_source_revisions.update_one({'_id': str(I)}, {'$inc': {'revision': 1}})
    fresh = snapshot(db)
    assert fresh['report_id'] != old['report_id']
    pinned = run(s.read(db, I, str(P), str(D), str(B), old['report_id']))
    assert s.view(pinned)['rows'][0]['average_sgpa'] == 6.51
    with pytest.raises(HTTPException): run(s.read(db, OTHER, report_id=old['report_id'], batch=str(B)))
    original = s.report_store.publish
    async def race(*args, **kwargs):
        db.database.report_source_revisions.update_one({'_id': str(I)}, {'$inc': {'revision': 1}})
        return await original(*args, **kwargs)
    monkeypatch.setattr(s.report_store, 'publish', race)
    with pytest.raises(HTTPException): run(s.read(db, I, str(P), str(D), str(B), refresh=True))
    key = s.digest([str(I), old['scope']])
    assert run(s.report_store.latest_id(db, I, key, s.KIND)) == fresh['report_id']


def test_exports_match_snapshot_and_escape_untrusted_names():
    db, _, ids, _ = setup()
    db.database.studentDetails.update_one({'_id': ids[0]}, {'$set': {'name': '=SUM(1,2)'}})
    data = snapshot(db)
    book = load_workbook(io.BytesIO(s.workbook(data, named=True)))
    assert book['Semester comparison']['I2'].value == 91.67
    cell = next(row[0] for row in book['Named student evidence'] if row[0].value == '=SUM(1,2)')
    assert cell.data_type == 's'
    data['batch']['name'] = '<script>bad</script>'
    assert '<script>' not in s.pdf_html(data) and 'Not available' in s.pdf_html(data)


def test_named_http_access_is_role_scoped_and_audit_failure_blocks_disclosure(monkeypatch):
    from app.api.routers import semester_comparison as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db, identity, ids, _ = setup()
    app = FastAPI(); app.include_router(router.router)
    app.dependency_overrides[get_database] = lambda: db
    app.dependency_overrides[get_current_identity] = lambda: identity
    async def scenario():
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            r = await client.get('/reports/semester-comparison', params={'batch': str(B)})
            assert r.status_code == 200
            params = {'batch': str(B), 'report_id': r.json()['report_id'], 'semester': 1}
            r = await client.get('/reports/semester-comparison/students', params=params)
            assert r.status_code == 200 and r.json()['total'] == 12
            assert db.database.reportAccessLog.count_documents({}) == 1
            identity['role'] = 3
            assert (await client.get('/reports/semester-comparison', params={'batch': str(B)})).status_code == 403
            identity['role'] = 2
            async def fail(*args, **kwargs): raise HTTPException(503, 'Audit unavailable')
            monkeypatch.setattr(router, 'record_access', fail)
            r = await client.get('/reports/semester-comparison/students', params=params)
            assert r.status_code == 503 and 'Student' not in r.text
    run(scenario())


def test_opens_on_newest_batch_and_marks_unfinished_semesters_projected(monkeypatch):
    from datetime import date
    db, identity, ids, courses = setup()
    newer = db.database.batchDetails.insert_one({'institute_id': I, 'programme_id': P, 'department_id': D,
        'batch_name': 'Newer batch', 'start_year': 2030}).inserted_id
    db.database.batchDetails.update_one({'_id': B}, {'$set': {'start_year': 2024}})
    report = run(s.read(db, I))
    assert report['scope']['batch'] == str(newer)
    report = run(s.read(db, I, batch=str(B)))
    assert s.semester_end(2024, 1) == date(2024, 12, 31) and s.semester_end(2024, 2) == date(2025, 6, 30)
    monkeypatch.setattr(s, 'today', lambda: date(2025, 1, 15))
    data = s.view(report)
    assert data['projected_semesters'] == [2, 3] and data['latest']['semester'] == 1
    monkeypatch.setattr(s, 'today', lambda: date(2026, 1, 1))
    assert s.view(report)['projected_semesters'] == []
