"""Consolidated CO and its level-wise student view read small saved pieces instead of the whole report. No network."""
import asyncio
import json

import pytest
from fastapi import HTTPException

from app.services import report_consolidated_co as co


def run(coro):
    return asyncio.run(coro)


class Collection:
    def __init__(self):
        self.docs, self.reads = {}, 0

    async def find_one(self, query, projection=None, **kwargs):
        self.reads += 1
        doc = self.docs.get(query.get('_id'))
        return dict(doc) if doc and all(doc.get(k) == v for k, v in query.items() if k != '_id') else None

    async def update_one(self, query, update, upsert=False):
        self.docs.setdefault(query['_id'], {'_id': query['_id'], 'institute_id': query['institute_id']}).update(update['$set'])

    async def bulk_write(self, ops, ordered=False):
        for op in ops:
            doc = op._doc if hasattr(op, '_doc') else op._update
            self.docs.setdefault(op._filter['_id'], {'_id': op._filter['_id'], 'institute_id': op._filter['institute_id']}).update(doc['$set'])


class Db:
    def __init__(self):
        self.c = {}

    def __getitem__(self, name):
        return self.c.setdefault(name, Collection())


STUDENTS = [{'key': f'S{i}', 'name': f'Student {i}', 'cos': {'CO1': {'percent': 50 + i}}} for i in range(12)]
REPORT = {'report_id': 'r1', 'snapshot': {'source_revision': 2}, 'rules': 'consolidated-co-v2', 'filters': {'departments': []},
          'scope': {'programme': None, 'batch': None, 'semester': None},
          'courses': [{'id': 'c1', 'name': 'Maths', 'department_id': 'd', 'status': 'ready', 'assessed': 5, 'met': 3,
                       'cos': [{'code': 'CO1'}], '_students': STUDENTS},
                      {'id': 'c2', 'name': 'Physics', 'department_id': 'd', 'status': 'ready', 'assessed': 5, 'met': 4,
                       'cos': [{'code': 'CO1'}], '_students': STUDENTS[:3]}]}


@pytest.fixture(autouse=True)
def clear():
    co._PIECE_CACHE.clear()


def complete(db, rid='r1', key='K'):
    db['report_manifests'].docs[rid] = {'_id': rid, 'institute_id': 'I', 'report_type': co.KIND, 'scope_key': key,
                                        'state': 'complete'}


def test_summary_drops_only_student_rows():
    s = co.summary_part(REPORT)
    assert [c['id'] for c in s['courses']] == ['c1', 'c2'] and s['courses'][0]['met'] == 3
    assert '_students' not in json.dumps(s) and 'Student 1' not in json.dumps(s) and REPORT['courses'][0]['_students']


def test_building_keeps_a_summary_and_one_piece_per_course():
    db = Db()
    run(co.keep_pieces(db, 'I', REPORT, 'K'))
    assert set(db[co.SUMMARIES].docs) == {'r1'} and set(db[co.COURSE_ROWS].docs) == {'r1:c1', 'r1:c2'}
    assert co._unpack(db[co.COURSE_ROWS].docs['r1:c1']['payload'])['_students'] == STUDENTS


def test_reads_use_the_pieces_and_never_the_whole_report(monkeypatch):
    db = Db()
    run(co.keep_pieces(db, 'I', REPORT, 'K'))
    complete(db)

    async def never(*args):
        raise AssertionError('the whole CO report was read')
    monkeypatch.setattr(co.report_store, 'load', never)
    summary = run(co.load_summary(db, 'I', 'r1', 'K'))
    row = run(co.load_course(db, 'I', 'r1', 'K', 'c1'))
    assert [c['id'] for c in summary['courses']] == ['c1', 'c2'] and len(row['_students']) == 12


def test_without_pieces_the_whole_report_is_read(monkeypatch):
    async def full(db, institute, rid, key, kind):
        return REPORT
    monkeypatch.setattr(co.report_store, 'load', full)
    assert '_students' not in json.dumps(run(co.load_summary(Db(), 'I', 'r1', 'K')))
    assert len(run(co.load_course(Db(), 'I', 'r1', 'K', 'c2'))['_students']) == 3
    assert run(co.load_course(Db(), 'I', 'r1', 'K', 'missing')) is None


def test_pieces_of_a_report_that_is_no_longer_complete_are_not_used():
    db = Db()
    run(co.keep_pieces(db, 'I', REPORT, 'K'))
    for call in (co.load_summary(db, 'I', 'r1', 'K'), co.load_course(db, 'I', 'r1', 'K', 'c1')):
        with pytest.raises(HTTPException) as error:
            run(call)
        assert error.value.status_code == 404


def test_another_institutes_or_scopes_pieces_are_never_used(monkeypatch):
    db = Db()
    run(co.keep_pieces(db, 'OTHER', REPORT, 'K'))
    calls = []

    async def full(db_, institute, rid, key, kind):
        calls.append((institute, key))
        return REPORT
    monkeypatch.setattr(co.report_store, 'load', full)
    run(co.load_course(db, 'I', 'r1', 'K', 'c1'))
    run(co.load_summary(db, 'OTHER', 'r1', 'OTHER-SCOPE'))
    assert calls == [('I', 'K'), ('OTHER', 'OTHER-SCOPE')]


def test_a_failure_while_keeping_never_fails_the_build():
    class Broken(Db):
        def __getitem__(self, name):
            raise RuntimeError('the database went away')
    run(co.keep_pieces(Broken(), 'I', REPORT, 'K'))


def test_level_wise_route_returns_one_courses_students(monkeypatch):
    from app.api.routers import reports_consolidated_co as router
    db = Db()
    run(co.keep_pieces(db, 'I', REPORT, co.scope_key('I', None, None, None)))
    complete(db, key=co.scope_key('I', None, None, None))

    async def institute(identity, db_):
        return 'I'

    async def read(db_, inst, programme=None, batch=None, semester=None, report_id=None, rebuild=False, loader=None):
        return {'state': 'ready', 'data': await loader(db_, inst, report_id, co.scope_key(inst, programme, batch, semester), co.KIND)}

    async def logged(*args, **kwargs):
        return None
    monkeypatch.setattr(router, '_attainment_institute', institute)
    monkeypatch.setattr(router.report, 'read', read)
    monkeypatch.setattr(router, 'record_access', logged)
    seen = {}
    monkeypatch.setattr(router.report, 'student_view', lambda row, *a, **k: seen.setdefault('row', row) and {'students': {'items': []}})

    class R:
        headers = {}
    run(router.students(R(), report_id='r1', course='c1', programme=None, batch=None, semester=None, search='', page=1, page_size=10, co=None, band='all', component='combined', identity={'user_id': 'u'}, db=db))
    assert seen['row']['id'] == 'c1' and len(seen['row']['_students']) == 12
    with pytest.raises(HTTPException) as error:
        run(router.students(R(), report_id='r1', course='nope', programme=None, batch=None, semester=None, search='', page=1, page_size=10, co=None, band='all', component='combined', identity={'user_id': 'u'}, db=db))
    assert error.value.status_code == 404
