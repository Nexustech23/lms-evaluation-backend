import asyncio
import io
from decimal import Decimal

import httpx
import pytest
from bson import ObjectId
from bson.decimal128 import Decimal128
from fastapi import HTTPException
from openpyxl import load_workbook

from app.services import report_credit_distribution as service
from tests.test_report_co_register import world as catalogue_world, I, P, D, B, FOREIGN


def world():
    db = catalogue_world(8)
    for i, value in enumerate([3, 2.5, 0, None, -1, '4', Decimal128('0.1'), Decimal128('0.2')]):
        db.database.subjectDetails.update_one({'subject_code': f'S{i}'}, {'$set': {'credits': value}})
    return db


def build(db, **kwargs):
    return asyncio.run(service.build(db, I, **kwargs))


def test_exact_credit_totals_quality_and_semester_sums():
    data = build(world())
    assert data['summary'] == {'credits': 5.8, 'courses': 8, 'included': 5, 'needs_review': 3,
                               'positive': 4, 'zero': 1, 'missing': 1, 'invalid': 2}
    assert [r['credits'] for r in data['semesters']] == [3.1, 2.7]
    assert sum(r['courses'] for r in data['semesters']) == 8
    assert len(data['programme_batches']) == 1 and data['programme_batches'][0]['credits'] == 5.8


@pytest.mark.parametrize('raw,state,amount', [
    (None, 'missing', None), (' ', 'missing', None), ('4', 'invalid', None), ('=SUM(A1)', 'invalid', None),
    (True, 'invalid', None), (False, 'invalid', None), (-1, 'invalid', None),
    (float('nan'), 'invalid', None), (float('inf'), 'invalid', None), (Decimal('NaN'), 'invalid', None),
    (0, 'zero', Decimal(0)), (2.5, 'positive', Decimal('2.5')), (Decimal128('0.1'), 'positive', Decimal('0.1')),
])
def test_credit_validation_does_not_invent_values(raw, state, amount):
    value, actual = service.credit_value(raw)
    assert actual == state and value == amount


def test_zero_credit_is_not_missing_and_all_missing_is_not_zero():
    db = world()
    db.database.subjectDetails.update_many({'institute_id': I}, {'$set': {'credits': None}})
    assert build(db)['summary']['credits'] is None
    db.database.subjectDetails.update_one({'subject_code': 'S0'}, {'$set': {'credits': 0}})
    result = build(db)
    assert result['summary']['credits'] == 0 and result['summary']['included'] == 1
    zero = build(db, status='zero')
    assert zero['matching_summary']['needs_review'] == 0 and zero['matching_summary']['credits'] == 0


def test_same_subject_in_distinct_batches_is_counted_separately():
    db = world()
    second = ObjectId()
    db.database.batchDetails.insert_one({'_id': second, 'institute_id': I, 'programme_id': P, 'department_id': D, 'batch_name': '2027–2031'})
    db.database.subjectDetails.insert_one({'institute_id': I, 'programme_id': P, 'department_id': D, 'batch_id': second,
        'subject_code': 'S0', 'subject_name': 'Course 000', 'semester': 1, 'credits': 3})
    result = build(db)
    assert result['summary']['credits'] == 8.8 and result['summary']['courses'] == 9
    assert len(result['programme_batches']) == 2
    assert sorted(r['credits'] for r in result['programme_batches']) == [3, 5.8]
    assert build(db, batch=str(B))['summary']['credits'] == 5.8
    assert build(db, batch=str(second))['summary']['credits'] == 3


def test_unknown_semester_does_not_become_a_selected_semester():
    db = world()
    db.database.subjectDetails.update_one({'subject_code': 'S0'}, {'$set': {'semester': True}})
    data = build(db)
    assert next(r for r in data['semesters'] if r['semester'] is None)['credits'] == 3
    assert build(db, semester=1)['summary']['credits'] == 0.1


def test_scope_isolation_compatibility_and_no_unrelated_reads():
    db = world()
    original = db.__class__.__getitem__
    class CatalogueOnly(db.__class__):
        def __getitem__(self, name):
            assert name in {'instituteDetails', 'programmeDetails', 'departmentDetails', 'batchDetails', 'subjectDetails'}
            return original(self, name)
    db.__class__ = CatalogueOnly
    result = build(db)
    assert 'Secret' not in str(result) and 'Private' not in str(result) and 'Deleted' not in str(result)
    for kwargs, code in [({'programme': str(FOREIGN)}, 404), ({'department': 'bad'}, 400), ({'status': 'approved'}, 400)]:
        with pytest.raises(HTTPException) as error:
            build(db, **kwargs)
        assert error.value.status_code == code
    other = ObjectId()
    db.database.programmeDetails.insert_one({'_id': other, 'institute_id': I})
    with pytest.raises(HTTPException):
        build(db, programme=str(other), batch=str(B))
    assert db.database.report_outbox.count_documents({}) == 0


def test_search_pagination_and_exports_preserve_distinct_scope_and_matching_totals():
    db = world()
    result = build(db, search='Course 000', page_size=1)
    assert result['summary']['credits'] == 5.8 and result['matching_summary']['credits'] == 3
    assert result['courses']['total'] == 1
    assert len(build(db, page_size=1, page=2)['courses']['items']) == 1
    report = build(db, status='review', export=True)
    assert len(report['courses']['items']) == 3 and report['matching_summary']['credits'] is None
    book = load_workbook(io.BytesIO(service.workbook(report)))
    assert book['Matching courses'].max_row == 4
    assert all(row[6].value is None for row in book['Matching courses'].iter_rows(min_row=2))
    assert len(book.sheetnames) == 5
    assert 'Academic scope' in service.pdf_html(report) and 'Matching course list' in service.pdf_html(report)


def test_export_safe_strings_and_numeric_zero_are_preserved():
    db = world()
    db.database.subjectDetails.update_one({'subject_code': 'S0'}, {'$set': {'subject_name': '=HYPERLINK("x")'}})
    db.database.subjectDetails.update_one({'subject_code': 'S5'}, {'$set': {'credits': '<script>alert(1)</script>'}})
    report = build(db, export=True)
    book = load_workbook(io.BytesIO(service.workbook(report)))
    rows = list(book['Matching courses'].iter_rows(min_row=2))
    formula = next(row[5] for row in rows if row[4].value == 'S0')
    zero = next(row[6] for row in rows if row[4].value == 'S2')
    assert formula.value.startswith('=') and formula.data_type == 's'
    assert zero.value == 0 and zero.data_type == 'n'
    assert '<script>' not in service.pdf_html(report) and '&lt;script&gt;' in service.pdf_html(report)


def test_http_role_and_full_filtered_export():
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
            response = await client.get('/reports/credit-distribution', params={'status': 'review', 'page_size': 1})
            assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
            assert len(response.json()['courses']['items']) == 1 and response.json()['courses']['total'] == 3
            export = await client.get('/reports/credit-distribution/export', params={'status': 'review'})
            assert load_workbook(io.BytesIO(export.content))['Matching courses'].max_row == 4
            identity['role'] = FACULTY
            assert (await client.get('/reports/credit-distribution')).status_code == 403
    try:
        asyncio.run(scenario())
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
