"""Reporting-aware database boundary with atomic source/outbox writes."""
from app.services import report_outbox as outbox
from pymongo.write_concern import WriteConcern

WRITES = frozenset({'insert_one', 'insert_many', 'update_one', 'update_many', 'replace_one',
    'delete_one', 'delete_many', 'find_one_and_update', 'find_one_and_replace', 'find_one_and_delete', 'bulk_write'})



class Session:
    def __init__(self, raw, db): self.raw, self.db = raw, db
    async def __aenter__(self): await self.raw.__aenter__(); return self
    async def __aexit__(self, *args): return await self.raw.__aexit__(*args)
    def __getattr__(self, name): return getattr(self.raw, name)
    async def with_transaction(self, operation, *args, **kwargs):
        async def captured(session): return await outbox.captured(self.db, session, operation)
        kwargs.setdefault('write_concern', WriteConcern(w='majority'))
        return await self.raw.with_transaction(captured, *args, **kwargs)


class Client:
    def __init__(self, db): self.db = db
    def __getattr__(self, name): return getattr(self.db.client, name)
    async def start_session(self, *args, **kwargs):
        return Session(await self.db.client.start_session(*args, **kwargs), self.db)


class Database:
    def __init__(self, raw): self.raw = raw
    @property
    def client(self): return Client(self.raw)
    def __getitem__(self, name):
        raw = self.raw[name]
        return Collection(raw, self.raw) if name in outbox.WATCHED else raw
    def get_collection(self, name, *args, **kwargs):
        raw = self.raw.get_collection(name, *args, **kwargs)
        return Collection(raw, self.raw) if name in outbox.WATCHED else raw
    def with_options(self, *args, **kwargs): return Database(self.raw.with_options(*args, **kwargs))
    def __getattr__(self, name):
        if name in outbox.WATCHED: return self[name]
        return getattr(self.raw, name)


class Collection:
    def __init__(self, raw, db): self.raw, self.db = raw, db
    def with_options(self, *args, **kwargs): return Collection(self.raw.with_options(*args, **kwargs), self.db)
    def __getattr__(self, name):
        if name not in WRITES: return getattr(self.raw, name)
        async def write(*args, **kwargs):
            session = kwargs.pop('session', None)
            if isinstance(session, Session): session = session.raw
            if name in {'update_one', 'update_many', 'find_one_and_update'} and not kwargs.get('upsert'):
                update = args[1] if len(args) > 1 else kwargs.get('update')
                if not outbox.relevant_update(self.raw.name, update):
                    return await getattr(self.raw, name)(*args, **kwargs, session=session)
            async def operation(active):
                query = {} if name == 'bulk_write' else ((args[0] if args else kwargs.get('filter', {})) if not name.startswith('insert') else None)
                before = []
                if query is not None:
                    cursor = self.raw.find(query, outbox.projection(self.raw.name), session=active)
                    if kwargs.get('sort'): cursor = cursor.sort(kwargs['sort'])
                    before = await cursor.to_list(length=None)
                force_after = (name in {'find_one_and_update', 'find_one_and_replace'}
                    and not before and kwargs.get('upsert') and not kwargs.get('return_document'))
                options = {**kwargs, **({'return_document': True} if force_after else {})}
                result = await getattr(self.raw, name)(*args, **options, session=active)
                ids = [row['_id'] for row in before]
                ids.extend(getattr(result, 'inserted_ids', []))
                for key in ('inserted_id', 'upserted_id'):
                    value = getattr(result, key, None)
                    if value is not None: ids.append(value)
                if isinstance(result, dict) and '_id' in result: ids.append(result['_id'])
                if name == 'bulk_write':
                    after = await self.raw.find({}, outbox.projection(self.raw.name), session=active).to_list(length=None)
                else:
                    after = await self.raw.find({'_id': {'$in': ids}}, outbox.projection(self.raw.name), session=active).to_list(length=None) if ids else []
                await outbox.record(self.db, active, self.raw.name, before, after)
                return None if force_after else result
            if session is not None and session.in_transaction:
                return await operation(session)
            if session is not None:
                return await session.with_transaction(lambda active: outbox.captured(self.db, active, operation),
                                                       write_concern=WriteConcern(w='majority'))
            async with await self.db.client.start_session() as active:
                return await active.with_transaction(lambda current: outbox.captured(self.db, current, operation),
                                                      write_concern=WriteConcern(w='majority'))
        return write
