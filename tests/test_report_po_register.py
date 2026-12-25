"""Read-only PO/PSO distinction, ownership and complete safe downloads."""
import asyncio
import io

import httpx
import pytest
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import load_workbook

from app.services import report_po_register as service
from tests.report_store_fakes import StoreDb

I, OTHER, P, SECOND, EMPTY, D, FOREIGN, USER = [ObjectId() for _ in range(8)]


def world():
    db = StoreDb()
    db.database.users.insert_one({'_id': USER})
    db.database.instituteDetails.insert_one({'_id': I, 'user_id': USER, 'institute_type': 'college', 'institute_name': 'Test University'})
    db.database.programmeDetails.insert_many([
        {'_id': P, 'institute_id': I, 'programme_name': 'B.Tech', 'programme_code': 'BT',
         'po': [{'po_code': 'PO1', 'description': 'Apply engineering knowledge'}],
         'pso': [{'pso_code': 'PSO1', 'description': 'Design secure software'}]},
        {'_id': SECOND, 'institute_id': I, 'programme_name': 'B.Sc', 'po': [{'po_code': 'PO1', 'description': 'Analyse problems'}]},
        {'_id': EMPTY, 'institute_id': I, 'programme_name': 'MBA'},
        {'_id': ObjectId(), 'institute_id': I, 'programme_name': 'Deleted', 'is_deleted': True},
        {'_id': FOREIGN, 'institute_id': OTHER, 'programme_name': 'Secret programme', 'po': [{'po_code': 'PO1', 'description': 'Secret'}]}])
    db.database.departmentDetails.insert_many([
        {'_id': D, 'institute_id': I, 'programme_id': P, 'department_name': 'CSE'},
        {'_id': FOREIGN, 'institute_id': OTHER, 'programme_id': FOREIGN, 'department_name': 'Private'}])
    return db


def build(db, **kwargs):
    return asyncio.run(service.build(db, I, **kwargs))


def test_separate_types_missing_data_and_scope_totals():
    db = world()
    data = build(db)
    assert data['summary'] == {'total': 3, 'po_entries': 2, 'pso_entries': 1, 'needs_review': 2}
    assert len(data['coverage']) == 3
    assert 'Secret' not in str(data) and 'Private' not in str(data) and 'Deleted' not in str(data)
    complete = next(p for p in data['programmes']['items'] if p['id'] == str(P))
    assert complete['outcomes']['PO'][0]['code'] == 'PO1'
    assert complete['outcomes']['PSO'][0]['code'] == 'PSO1'
    assert build(db, department=str(D))['summary']['total'] == 1
    assert db.database.report_outbox.count_documents({}) == 0


@pytest.mark.parametrize('record,expected_kind,expected_state,issue', [
    ({'po': [{'po_code': 'PSO1', 'description': 'Specific'}]}, 'PSO', 'documented', None),
    ({'po': [{'po_code': 'PO1', 'description': 'Broad'}]}, 'PSO', 'missing', None),
    ({'pso': [{'pso_code': 'PO1', 'description': 'Wrong type'}]}, 'PSO', 'incomplete', 'invalid_code'),
    ({'po': [{'po_code': '', 'description': 'A'}]}, 'PO', 'incomplete', 'missing_code'),
    ({'po': [{'po_code': 'PO1', 'description': '  '}]}, 'PO', 'incomplete', 'missing_statement'),
    ({'po': ['legacy invalid']}, 'PO', 'incomplete', 'missing_code'),
    ({'po': [{'po_code': 'PO1', 'description': 'A'}, {'po_code': 'po-1', 'description': 'B'}]}, 'PO', 'incomplete', 'duplicate_code'),
    ({'po': [{'po_code': 'PSO1', 'description': 'A'}], 'pso': [{'pso_code': 'PSO1', 'description': 'B'}]}, 'PSO', 'incomplete', 'duplicate_code'),
])
def test_malformed_legacy_and_duplicate_definitions_are_visible(record, expected_kind, expected_state, issue):
    families, states = service.definitions(record)
    assert states[expected_kind] == expected_state
    if issue:
        assert issue in families[expected_kind][0]['issues']


def test_type_and_status_search_do_not_change_summary_or_invent_definitions():
    db = world()
    assert build(db, kind='PO', search='secure')['programmes']['total'] == 0
    assert build(db, kind='PSO', search='secure')['programmes']['total'] == 1
    missing_pso = build(db, kind='PSO', status='missing')
    assert missing_pso['programmes']['total'] == 2
    assert missing_pso['summary']['total'] == 3
    assert build(db, status='documented')['programmes']['total'] == 1
    assert build(db, status='incomplete')['programmes']['total'] == 1
    assert build(db, status='missing')['programmes']['total'] == 1


@pytest.mark.parametrize('field', ['programme', 'department'])
def test_foreign_and_invalid_ids_are_rejected(field):
    for value, status in [(str(FOREIGN), 404), ('bad', 400)]:
        with pytest.raises(HTTPException) as error:
            build(world(), **{field: value})
        assert error.value.status_code == status


def test_scope_compatibility_empty_states_and_validation():
    db = world()
    with pytest.raises(HTTPException) as error:
        build(db, programme=str(SECOND), department=str(D))
    assert error.value.status_code == 400
    for kwargs in [{'kind': 'CO'}, {'status': 'approved'}, {'page_size': 101}, {'page': 0}]:
        with pytest.raises(HTTPException):
            build(db, **kwargs)
    result = build(db, search='nothing', page=99)
    assert result['programmes']['items'] == [] and result['programmes']['page'] == 1
    db.database.instituteDetails.update_one({'_id': I}, {'$set': {'institute_type': 'school'}})
    with pytest.raises(HTTPException) as error:
        build(db)
    assert error.value.status_code == 403


def test_excel_and_pdf_keep_types_and_include_missing_families():
    db = world()
    db.database.programmeDetails.update_one({'_id': P}, {'$set': {'programme_name': '=HYPERLINK("x")',
        'pso': [{'pso_code': 'PSO1', 'description': '<script>x</script> & secure'}]}})
    report = build(db, export=True)
    rows = list(service.export_rows(report))
    assert len(rows) == 6
    assert len([r for r in rows if r[2] == 'PSO' and r[5] == 'Missing']) == 2
    book = load_workbook(io.BytesIO(service.workbook(report)))
    assert book.active['A2'].value.startswith('=') and book.active['A2'].data_type == 's'
    markup = service.pdf_html(report)
    assert '<script>' not in markup and '&lt;script&gt;' in markup
    pso_only = list(service.export_rows(build(db, kind='PSO', page_size=1, export=True)))
    assert len(pso_only) == 3 and all(r[2] == 'PSO' for r in pso_only)
    assert len(build(db, page_size=1)['programmes']['items']) == 1


def test_http_role_isolation_and_export_all_pages():
    from app.main import app
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    from app.models.user import INSTITUTE, FACULTY
    db = world()
    identity = {'role': INSTITUTE, 'user_id': str(USER)}
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_database] = lambda: db
    app.dependency_overrides[get_current_identity] = lambda: identity
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.get('/reports/programme-outcome-register', params={'page_size': 1, 'kind': 'PSO'})
            assert result.status_code == 200 and len(result.json()['programmes']['items']) == 1
            assert result.headers['cache-control'] == 'no-store'
            export = await client.get('/reports/programme-outcome-register/export', params={'kind': 'PSO'})
            assert load_workbook(io.BytesIO(export.content)).active.max_row == 4
            assert (await client.get('/reports/programme-outcome-register', params={'programme': str(FOREIGN)})).status_code == 404
            identity['role'] = FACULTY
            assert (await client.get('/reports/programme-outcome-register')).status_code == 403
    try:
        asyncio.run(scenario())
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
