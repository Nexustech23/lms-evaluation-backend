import asyncio, hashlib, importlib.util, json, os, zlib
from bson import Binary
from app.services import report_store as store
from tests.report_store_fakes import StoreDb

spec = importlib.util.spec_from_file_location('compress', os.path.join(os.path.dirname(__file__), '..', 'scripts', 'compress_saved_reports.py'))
compress = importlib.util.module_from_spec(spec); spec.loader.exec_module(compress)
def run(c): return asyncio.run(c)

def old_style_copy(db, report, chunk=1000):
    body = json.dumps(report).encode()
    db.database.report_manifests.insert_one({'_id': 'r1', 'institute_id': 'A', 'report_type': 'consolidated-co', 'scope_key': 'all',
        'state': 'complete', 'schema': store.SCHEMA, 'parts': (len(body) + chunk - 1) // chunk, 'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()})
    for i in range(0, len(body), chunk):
        db.database.report_rows.insert_one({'institute_id': 'A', 'manifest_id': 'r1', 'part': i // chunk, 'payload': Binary(body[i:i + chunk])})
    return body

def test_conversion_keeps_content_identical_and_restore_puts_it_back(monkeypatch):
    db = StoreDb(); report = {'courses': [{'name': f'Course {i}', 'outcomes': ['CO1', 'CO2'] * 20} for i in range(100)]}
    body = old_style_copy(db, report)
    manifest = db.database.report_manifests.find_one({'_id': 'r1'})
    assert run(compress.original(db, manifest)) == body
    manifest['_target_encoding'] = 'zlib'; stored = zlib.compress(body, 6)
    run(compress.swap(db.client, db, manifest, compress.chunks(manifest, stored), len(stored)))
    after = db.database.report_manifests.find_one({'_id': 'r1'})
    assert after['encoding'] == 'zlib' and after['sha256'] == manifest['sha256'] and after['bytes'] == len(body)
    assert db.database.report_rows.count_documents({'manifest_id': 'r1'}) == after['parts'] < manifest['parts']
    assert run(store.load(db, 'A', 'r1', 'all', 'consolidated-co')) == report
    after['_target_encoding'] = None
    run(compress.swap(db.client, db, after, compress.chunks(after, body), len(body)))
    restored = db.database.report_manifests.find_one({'_id': 'r1'})
    assert 'encoding' not in restored and run(store.load(db, 'A', 'r1', 'all', 'consolidated-co')) == report

def test_damaged_copy_is_never_converted():
    db = StoreDb(); old_style_copy(db, {'courses': list(range(500))})
    db.database.report_rows.update_one({'part': 0}, {'$set': {'payload': Binary(b'damaged')}})
    assert run(compress.original(db, db.database.report_manifests.find_one({'_id': 'r1'}))) is None
