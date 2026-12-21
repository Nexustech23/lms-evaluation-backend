"""The PO/PSO trend reads only a small kept part of each CO report, written when that report is built. No network."""
import asyncio

import pytest

from app.services import outcome_trends as t


def run(coro):
    return asyncio.run(coro)


class Collection:
    def __init__(self):
        self.docs, self.writes = {}, 0

    async def find_one(self, query, projection=None):
        doc = self.docs.get(query['_id'])
        return dict(doc) if doc and all(doc.get(k) == v for k, v in query.items() if k != '_id') else None

    async def update_one(self, query, update, upsert=False):
        self.writes += 1
        self.docs.setdefault(query['_id'], {'_id': query['_id'], 'institute_id': query['institute_id']}).update(update['$set'])


class Db:
    def __init__(self):
        self.c = {}

    def __getitem__(self, name):
        return self.c.setdefault(name, Collection())


REPORT = {'report_id': 'r1', 'snapshot': {'source_revision': 7},
          'courses': [{'id': 'c1', 'name': 'Maths', 'cos': [{'code': 'CO1'}], '_students': [
              {'key': f's{i}', 'cos': {'CO1': {'status': 'ready', 'percent': 70}}} for i in range(12)]}]}


def test_building_a_co_report_keeps_only_its_revision_and_student_counts():
    db = Db()
    run(t.keep_co_coverage(db, 'I', REPORT, 'K'))
    kept = db[t.COVERAGE].docs['r1']
    assert kept['source_revision'] == 7 and kept['scope_key'] == 'K'
    assert kept['courses'] == [{'id': 'c1', '_coverage': {'CO1': 12}}]
    assert 's0' not in str(kept)                                   # never a student key


def test_reads_use_the_kept_part_and_never_load_the_whole_report(monkeypatch):
    db = Db()
    run(t.keep_co_coverage(db, 'I', REPORT, 'K'))

    async def never(*args):
        raise AssertionError('the whole CO report was read')
    monkeypatch.setattr(t.heat, 'saved_source', never)
    part = run(t.co_coverage(db, 'I', 'r1', 'K'))
    assert part == {'snapshot': {'source_revision': 7}, 'courses': [{'id': 'c1', '_coverage': {'CO1': 12}}]}


def test_without_a_kept_part_the_read_falls_back_to_the_report_and_writes_nothing(monkeypatch):
    db = Db()

    async def full(db_, institute, report_id, key, kind):
        return t.heat.compact(REPORT, kind)
    monkeypatch.setattr(t.heat, 'saved_source', full)
    part = run(t.co_coverage(db, 'I', 'r1', 'K'))
    assert part['courses'] == [{'id': 'c1', '_coverage': {'CO1': 12}}] and db[t.COVERAGE].writes == 0


def test_another_institutes_or_scopes_kept_part_is_not_used(monkeypatch):
    db = Db()
    run(t.keep_co_coverage(db, 'OTHER', REPORT, 'K'))
    calls = []

    async def full(db_, institute, report_id, key, kind):
        calls.append(institute)
        return t.heat.compact(REPORT, kind)
    monkeypatch.setattr(t.heat, 'saved_source', full)
    run(t.co_coverage(db, 'I', 'r1', 'K'))
    run(t.co_coverage(db, 'OTHER', 'r1', 'OTHER-SCOPE'))
    assert calls == ['I', 'OTHER']


def test_a_failure_while_keeping_never_fails_the_build():
    class Broken(Db):
        def __getitem__(self, name):
            raise RuntimeError('the database went away')
    run(t.keep_co_coverage(Broken(), 'I', REPORT, 'K'))            # no exception


@pytest.mark.parametrize('present', [True, False])
def test_snapshots_load_each_batch_in_parallel(monkeypatch, present):
    started, gate = [], asyncio.Event()

    class Heads:
        def find(self, *args, **kwargs):
            class Cursor:
                async def to_list(self, n):
                    return [{'_id': t.heat.report_store.head_id('I', k, 'direct-po'), 'manifest_id': f'm-{k}'}
                            for k in ('k-None', 'k-b1', 'k-b2')] if present else []
            return Cursor()

    class Fake:
        def __getitem__(self, name):
            return Heads()

    async def revision(db, institute):
        return 1

    async def saved(db, institute, rid, key, kind):
        started.append(rid)
        if len(started) == 3:
            gate.set()
        await asyncio.wait_for(gate.wait(), 2)                    # only finishes if all three run together
        return {'snapshot': {'source_revision': 1}, 'rules': next(iter(t.heat.FAMILIES['PO'][2])), 'courses': []}
    monkeypatch.setattr(t.heat, 'scope_key', lambda i, p, b, s: f'k-{b}')
    monkeypatch.setattr(t.report_outbox, 'revision', revision)
    monkeypatch.setattr(t.heat, 'saved_source', saved)
    found = run(t.snapshots(Fake(), 'I', 'PO', 'P', ['b1', 'b2']))
    assert len(found) == (3 if present else 0)
