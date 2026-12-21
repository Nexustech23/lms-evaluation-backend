"""Assessment Methodology / Continuous Assessment read a small kept part of the CO report, and a semester without its
own saved copy uses the batch copy filtered to that semester. No network."""
import asyncio
import json
import zlib

import pytest
from bson import Binary
from fastapi import HTTPException

from app.services import report_assessment_analysis as aa
from app.services import report_consolidated_co as co


def run(coro):
    return asyncio.run(coro)


class Collection:
    def __init__(self):
        self.docs = {}

    async def find_one(self, query, projection=None, **kwargs):
        doc = self.docs.get(query.get('_id'))
        return dict(doc) if doc and all(doc.get(k) == v for k, v in query.items() if k != '_id') else None

    async def update_one(self, query, update, upsert=False):
        self.docs.setdefault(query['_id'], {'_id': query['_id'], 'institute_id': query['institute_id']}).update(update['$set'])


class Db:
    def __init__(self):
        self.c = {}

    def __getitem__(self, name):
        return self.c.setdefault(name, Collection())


REPORT = {'report_id': 'r1', 'snapshot': {'source_revision': 3}, 'generated_at': '2026-12-19T00:00:00', 'rules': 'x',
          'scope': {'semester': None}, 'filters': {'departments': []}, 'institute': 'DU',
          'courses': [{'id': 'c1', 'name': 'Maths', 'semester': 3, 'department_id': 'd', 'assessment_analysis': {'schema': 1},
                       '_students': [{'key': 'S1', 'cos': {}}], 'cos': [{'code': 'CO1', 'students': ['S1']}]},
                      {'id': 'c2', 'name': 'Physics', 'semester': 4, 'department_id': 'd', 'assessment_analysis': {'schema': 1}}]}


def manifest(db, rid='r1', key='K'):
    db['report_manifests'].docs[rid] = {'_id': rid, 'institute_id': 'I', 'report_type': co.KIND, 'scope_key': key,
                                        'state': 'complete'}


def test_the_part_keeps_labels_and_course_analysis_but_never_student_rows():
    p = aa.part(REPORT)
    assert p['report_id'] == 'r1' and p['snapshot'] == {'source_revision': 3} and p['rules'] == 'x'
    assert [c['id'] for c in p['courses']] == ['c1', 'c2'] and p['courses'][0]['assessment_analysis'] == {'schema': 1}
    assert 'S1' not in json.dumps(p) and '_students' not in json.dumps(p)


def test_building_keeps_the_part_compressed_and_reading_uses_it_without_the_whole_report(monkeypatch):
    aa._PART_CACHE.clear()
    db = Db()
    run(aa.keep_part(db, 'I', REPORT, 'K'))
    manifest(db)
    kept = db[aa.PARTS].docs['r1']
    assert isinstance(kept['payload'], Binary) and json.loads(zlib.decompress(bytes(kept['payload'])))['courses']

    async def never(*args):
        raise AssertionError('the whole CO report was read')
    monkeypatch.setattr(aa.__dict__.get('report_store', co.report_store), 'load', never)
    monkeypatch.setattr(co.report_store, 'load', never)
    data = run(aa.load_part(db, 'I', 'r1', 'K', co.KIND))
    assert [c['name'] for c in data['courses']] == ['Maths', 'Physics']


def test_without_a_kept_part_the_whole_report_is_read(monkeypatch):
    aa._PART_CACHE.clear()

    async def full(db, institute, rid, key, kind):
        return REPORT
    monkeypatch.setattr(co.report_store, 'load', full)
    data = run(aa.load_part(Db(), 'I', 'r1', 'K', co.KIND))
    assert len(data['courses']) == 2 and '_students' not in json.dumps(data)


def test_a_kept_part_whose_report_is_no_longer_complete_is_not_used():
    aa._PART_CACHE.clear()
    db = Db()
    run(aa.keep_part(db, 'I', REPORT, 'K'))
    with pytest.raises(HTTPException) as error:
        run(aa.load_part(db, 'I', 'r1', 'K', co.KIND))
    assert error.value.status_code == 404


def test_another_institutes_or_scopes_part_is_never_used(monkeypatch):
    aa._PART_CACHE.clear()
    db = Db()
    run(aa.keep_part(db, 'OTHER', REPORT, 'K'))
    calls = []

    async def full(db_, institute, rid, key, kind):
        calls.append((institute, key))
        return REPORT
    monkeypatch.setattr(co.report_store, 'load', full)
    run(aa.load_part(db, 'I', 'r1', 'K', co.KIND))
    run(aa.load_part(db, 'OTHER', 'r1', 'K2', co.KIND))
    assert calls == [('I', 'K'), ('OTHER', 'K2')]


def test_a_failure_while_keeping_never_fails_the_build():
    class Broken(Db):
        def __getitem__(self, name):
            raise RuntimeError('the database went away')
    run(aa.keep_part(Broken(), 'I', REPORT, 'K'))


def test_narrow_shows_only_the_chosen_semester():
    out = aa.narrow(aa.part(REPORT), 3)
    assert [c['name'] for c in out['courses']] == ['Maths'] and out['scope']['semester'] == 3


@pytest.fixture
def fake_read(monkeypatch):
    calls = []
    heads = {}

    async def latest(db, institute, key, kind):
        return heads.get(key)

    async def read(db, institute, programme=None, batch=None, semester=None, report_id=None, rebuild=False, loader=None):
        calls.append(semester)
        return {'state': 'ready', 'data': aa.part(REPORT), 'report_id': 'r1', 'stale': False}
    monkeypatch.setattr(co.report_store, 'latest_id', latest)
    monkeypatch.setattr(co, 'read', read)
    monkeypatch.setattr(co, 'scope_key', lambda i, p, b, s: f'{p}-{b}-{s}')
    return calls, heads


def test_a_semester_without_its_own_copy_uses_the_batch_copy_filtered(fake_read):
    calls, heads = fake_read
    heads['P-B-None'] = 'r1'
    out = run(aa.read(Db(), 'I', 'P', 'B', 3))
    assert calls == [None] and out['semester_from_wider_copy'] is True
    assert [c['name'] for c in out['data']['courses']] == ['Maths']


def test_a_semester_with_its_own_copy_uses_it(fake_read):
    calls, heads = fake_read
    heads['P-B-3'], heads['P-B-None'] = 'r3', 'r1'
    out = run(aa.read(Db(), 'I', 'P', 'B', 3))
    assert calls == [3] and 'semester_from_wider_copy' not in out


def test_a_download_with_the_batch_copys_id_uses_that_copy_for_the_semester(fake_read):
    calls, heads = fake_read
    db = Db()
    db['report_manifests'].docs['old'] = {'_id': 'old', 'institute_id': 'I', 'scope_key': 'P-B-None'}
    heads['P-B-None'] = 'newer'
    out = run(aa.read(db, 'I', 'P', 'B', 3, report_id='old'))
    assert calls == [None] and [c['name'] for c in out['data']['courses']] == ['Maths']
