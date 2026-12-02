"""Async adapter around mongomock for real Mongo update/filter semantics, offline."""
from weakref import WeakKeyDictionary
import copy
import mongomock


class Cursor:
    def __init__(self, cursor): self.cursor = cursor
    def sort(self, *args): self.cursor = self.cursor.sort(*args); return self
    def limit(self, count): self.cursor = self.cursor.limit(count); return self
    def skip(self, count): self.cursor = self.cursor.skip(count); return self
    def batch_size(self, size): return self
    def __aiter__(self):
        async def rows():
            for row in self.cursor: yield row
        return rows()
    async def to_list(self, length): return list(self.cursor if length is None else self.cursor.limit(length))


class Collection:
    def __init__(self, collection): self.collection = collection
    @property
    def name(self): return self.collection.name
    def with_options(self, **kwargs): return Collection(self.collection.with_options(**kwargs))
    def find(self, *args, **kwargs):
        kwargs.pop('session', None)
        return Cursor(self.collection.find(*args, **kwargs))
    async def bulk_write(self, requests, **kwargs):
        for request in requests:
            self.collection.update_one(request._filter, request._doc, upsert=request._upsert)
    def __getattr__(self, name):
        async def call(*args, **kwargs):
            kwargs.pop('session', None)
            return getattr(self.collection, name)(*args, **kwargs)
        return call


class StoreDb:
    def __init__(self): self.database = mongomock.MongoClient().report_store_test
    def __getitem__(self, name): return Collection(self.database[name])
    @property
    def client(self): return Client(self)


class Session:
    def __init__(self, db): self.db, self.in_transaction = db, False
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def with_transaction(self, operation, **kwargs):
        database = self.db.database
        before = {name: list(database[name].find()) for name in database.list_collection_names()}
        self.in_transaction = True
        try: return await operation(self)
        except BaseException:
            for name in database.list_collection_names():
                database[name].delete_many({})
                if before.get(name): database[name].insert_many(copy.deepcopy(before[name]))
            raise
        finally: self.in_transaction = False


class Client:
    def __init__(self, db): self.db = db
    async def start_session(self, **kwargs): return Session(self.db)


def attach_store(monkeypatch):
    from tests.test_bulk_update_apply import Db
    original = Db.__getitem__
    stores = WeakKeyDictionary()
    def getitem(db, name):
        if name in {'report_heads', 'report_manifests', 'report_rows', 'report_builds',
                    'report_source_revisions', 'report_outbox', 'report_write_receipts', 'report_reconciliations',
                    'report_course_facts', 'report_student_facts'}:
            if db not in stores: stores[db] = StoreDb()
            return stores[db][name]
        return original(db, name)
    monkeypatch.setattr(Db, '__getitem__', getitem)
