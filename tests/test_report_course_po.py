import asyncio
import io

import httpx
import pytest
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import load_workbook

from app.services import report_course_po as service
from tests.test_report_co_register import world as catalogue_world, I, P, D, B, FOREIGN


def world():
    db = catalogue_world(3)
    db.database.programmeDetails.update_one({'_id': P}, {'$set': {'po': [
        {'po_code': 'PO1', 'description': 'Problem analysis'}, {'po_code': 'PO2', 'description': 'Design solutions'}]}})
    for i in range(3):
        db.database.subjectDetails.update_one({'subject_code': f'S{i}'}, {'$set': {'co': [
            {'co_code': 'CO1', 'description': 'Explain'}, {'co_code': 'CO2', 'description': 'Apply'}]}})
    db.database.subjectDetails.update_one({'subject_code': 'S0'}, {'$set': {'co_po_matrix': {
        'CO1': {'PO1': 3, 'PO2': 0, 'PSO1': 3}, 'CO2': {'PO1': 1, 'PO2': 0}}}})
    db.database.subjectDetails.update_one({'subject_code': 'S1'}, {'$set': {'co_po_matrix': {'CO1': {'PO1': 3}}}})
    return db


def build(db, **kwargs):
    return asyncio.run(service.build(db, I, **kwargs))


def test_complete_zero_partial_and_absent_are_distinct():
    data = build(world())
    rows = {r['code']: r for r in data['courses']['items']}
    assert data['summary'] == {'total': 3, 'with_matrix': 2, 'missing': 1, 'partial': 1}
    assert rows['S0']['status'] == 'recorded'
    assert rows['S0']['cells']['PO1'] == {'mean': 2.0, 'recorded': 2, 'expected': 2}
    assert rows['S0']['cells']['PO2']['mean'] == 0
    assert rows['S1']['cells']['PO1'] == {'mean': 3.0, 'recorded': 1, 'expected': 2}
    assert rows['S1']['status'] == 'partial'  # Missing CO2 was not silently treated as zero.
    assert rows['S2']['status'] == 'missing' and rows['S2']['cells']['PO1']['mean'] is None
    assert 'PSO1' not in [c['code'] for c in data['groups'][0]['columns']]
    assert data['coverage'][0]['recorded'] == data['coverage'][0]['partial'] == data['coverage'][0]['missing'] == 1


@pytest.mark.parametrize('value', [True, -1, 4, '2', float('nan'), float('inf'), None])
def test_invalid_weights_never_become_valid_numbers_or_zero(value):
    db = world()
    db.database.subjectDetails.update_one({'subject_code': 'S0'}, {'$set': {'co_po_matrix.CO1.PO1': value}})
    row = next(r for r in build(db)['courses']['items'] if r['code'] == 'S0')
    assert row['cells']['PO1']['mean'] == 1.0 and row['cells']['PO1']['recorded'] == 1
    assert row['status'] == 'partial' and 'invalid_weight' in row['issues']


def test_unknown_co_excluded_and_unknown_po_does_not_invalidate_unrelated_courses():
    db = world()
    db.database.subjectDetails.update_one({'subject_code': 'S1'}, {'$set': {'co_po_matrix': {
        'CO1': {'PO1': 3, 'PO2': 0}, 'CO2': {'PO1': 1, 'PO2': 0}, 'CO99': {'PO1': 3, 'PO99': 2}}}})
    data = build(db)
    rows = {r['code']: r for r in data['courses']['items']}
    assert rows['S0']['status'] == 'recorded'
    assert rows['S1']['cells']['PO1']['mean'] == 2
    assert rows['S1']['cells']['PO99']['mean'] is None
    assert 'unlisted_co' in rows['S1']['issues'] and 'unlisted_po' in rows['S1']['issues']
    assert next(c for c in data['groups'][0]['columns'] if c['code'] == 'PO99')['declared'] is False


def test_duplicate_matrix_codes_are_not_averaged():
    db = world()
    db.database.subjectDetails.update_one({'subject_code': 'S0'}, {'$set': {'co_po_matrix': {
        'CO1': {'PO1': 3, 'po-1': 1}, 'CO2': {'PO1': 2, 'PO2': 0}}}})
    row = next(r for r in build(db)['courses']['items'] if r['code'] == 'S0')
    assert row['cells']['PO1']['mean'] == 2 and row['cells']['PO1']['recorded'] == 1
    assert 'duplicate_code' in row['issues']


def test_programmes_do_not_share_po_columns_or_definitions():
    db = world()
    other = ObjectId()
    db.database.programmeDetails.insert_one({'_id': other, 'institute_id': I, 'programme_name': 'MBA',
        'po': [{'po_code': 'PO1', 'description': 'Business decision making'}]})
    db.database.subjectDetails.insert_one({'institute_id': I, 'programme_id': other, 'subject_name': 'Management',
        'co': [{'co_code': 'CO1', 'description': 'Decide'}], 'co_po_matrix': {'CO1': {'PO1': 1}}})
    data = build(db)
    assert len(data['groups']) == 2
    mba = next(g for g in data['groups'] if g['id'] == str(other))
    assert mba['columns'] == [{'code': 'PO1', 'statement': 'Business decision making', 'declared': True}]


def test_filters_exports_safe_strings_and_missing_courses():
    db = world()
    db.database.subjectDetails.update_one({'subject_code': 'S0'}, {'$set': {'subject_name': '=HYPERLINK("x")',
        'co': [{'co_code': 'CO1', 'description': '<script>x</script>'}, {'co_code': 'CO2', 'description': 'Apply'}]}})
    page = build(db, page_size=1, page=2)
    assert len(page['courses']['items']) == 1 and page['summary']['total'] == 3
    missing = build(db, status='missing', export=True)
    assert missing['courses']['total'] == 1 and missing['summary']['total'] == 3
    report = build(db, export=True)
    book = load_workbook(io.BytesIO(service.workbook(report)))
    assert book['Matrix 1'].max_row == 5
    assert book['Matrix 1']['A3'].value.startswith('=') and book['Matrix 1']['A3'].data_type == 's'
    assert book['Matrix 1']['H3'].value == 0
    missing_row = next(row for row in book['Matrix 1'].iter_rows(min_row=3) if row[1].value == 'S2')
    assert missing_row[6].value is None
    assert book['CO detail 1']['D3'].value == '<script>x</script>'
    assert '<script>' not in service.pdf_html(report)
    assert build(db, search='nothing')['courses']['items'] == []


def test_authorisation_scope_validation_and_no_source_writes():
    db = world()
    for kwargs, code in [({'programme': str(FOREIGN)}, 404), ({'department': 'bad'}, 400), ({'status': 'approved'}, 400)]:
        with pytest.raises(HTTPException) as error:
            build(db, **kwargs)
        assert error.value.status_code == code
    build(db, programme=str(P), department=str(D), batch=str(B))
    assert db.database.report_outbox.count_documents({}) == 0


def test_http_pagination_export_and_role():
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
            result = await client.get('/reports/course-po-matrix', params={'page_size': 1})
            assert result.status_code == 200 and len(result.json()['courses']['items']) == 1
            assert result.headers['cache-control'] == 'no-store'
            export = await client.get('/reports/course-po-matrix/export', params={'status': 'missing'})
            assert load_workbook(io.BytesIO(export.content))['Matrix 1'].max_row == 3
            identity['role'] = FACULTY
            assert (await client.get('/reports/course-po-matrix')).status_code == 403
    try:
        asyncio.run(scenario())
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_with_mappings_filter_includes_complete_and_partial_across_export_pages():
    db = world()
    data = build(db, status='with_matrix', page_size=1)
    assert data['courses']['total'] == 2 and len(data['courses']['items']) == 1
    assert data['summary']['total'] == 3 and data['summary']['missing'] == 1
    exported = build(db, status='with_matrix', page_size=1, export=True)
    assert {r['status'] for r in exported['courses']['items']} == {'recorded', 'partial'}
    book = load_workbook(io.BytesIO(service.workbook(exported)))
    assert book.active.max_row > 1
    assert build(db, status='all')['courses']['total'] == 3
    assert build(db, status='with_matrix', search='not-found')['courses']['total'] == 0


def test_exact_course_link_filters_rows_and_export_without_changing_scope():
    db=world();sid=str(db.database.subjectDetails.find_one({'subject_code':'S0'})['_id'])
    data=build(db,course=sid)
    assert data['courses']['total']==1 and data['courses']['items'][0]['id']==sid
    assert data['summary']['total']==3
    assert len(build(db,course=sid,export=True)['courses']['items'])==1



def test_pso_view_shows_pso_columns_only_and_po_stays_the_default():
    db = world()
    db.database.programmeDetails.update_one({'_id': P}, {'$set': {'pso': [{'pso_code': 'PSO1', 'description': 'Data products'}]}})
    po, pso = build(db, status='all'), build(db, status='all', family='PSO')
    assert [c['code'] for c in po['groups'][0]['columns']] == ['PO1', 'PO2'] and po['selection']['family'] == 'PO'
    assert [c['code'] for c in pso['groups'][0]['columns']] == ['PSO1'] and pso['selection']['family'] == 'PSO'
    assert pso['groups'][0]['columns'][0]['statement'] == 'Data products' and 'PSO columns' in pso['note']
    row = next(r for r in pso['courses']['items'] if r['code'] == 'S0')
    assert row['cells']['PSO1']['mean'] == 3 and row['co_rows'][0]['weights'] == {'PSO1': 3}
    with pytest.raises(HTTPException) as error:
        build(db, family='XYZ')
    assert error.value.status_code == 400
