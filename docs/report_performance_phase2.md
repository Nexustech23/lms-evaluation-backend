# Report performance: phase 2

Date: 30 November 2026. Scope: durable completed CO/PO Attainment snapshots and Redis fallback. Other report pages migrate in phase 6.

## Implemented behavior

The attainment stream reads the current completed generation from an indexed MongoDB head. It then loads the immutable report from Redis or, if the cache is absent or unavailable, from MongoDB. A successful MongoDB read repopulates Redis when possible. Cache expiry never makes a completed durable snapshot expire.

Refresh still calculates a new report in the current request. A report-only worker is phase 3; automatic updates when marks or settings change are phase 4. Until then, use Refresh after changing reporting inputs. The response retains its original calculation date and explicitly records `freshness_checked: false`, `source_revision: null` and `refresh_mode: manual`. This is a saved working snapshot, not a promise that inputs have not changed.

## Storage and publication

`app/services/report_store.py` owns three new collections:

| Collection | Purpose |
| --- | --- |
| `report_heads` | A deterministic institution/report/scope identity, generation counter and pointer to the latest completed compatible snapshot |
| `report_manifests` | Immutable report identity, schema/rules versions, calculation date, byte count, part count and SHA-256 checksum |
| `report_rows` | Bounded binary parts of the JSON report, at most 1 MiB per part |

Parts are a storage mechanism in this phase. They are not yet individually queryable course rows; paginated read models are part of later phases. The full result is reconstructed for the existing frontend and exporters.

Publication writes parts first, then the complete manifest, then advances the head atomically. These writes request majority acknowledgement. A failed write before publication leaves the previous head unchanged. Interrupted candidate parts can remain unreferenced; no automatic retention or deletion policy is introduced in this phase.

Generation numbers are allocated before calculation. An older build finishing after a newer published generation cannot replace the newer head. This guards publication order, not source freshness; full input revision fencing remains phase 4.

The head and manifest identities use MongoDB's unique `_id` index. A unique `(institute_id, manifest_id, part)` index supports exact part retrieval, and an institution/date manifest index supports future history management. Startup creates the report indexes separately from the application's legacy indexes.

## Cache and export compatibility

- Redis report bodies use the new `reports:attainment:v2:` namespace and a 900-second eviction TTL. That TTL is not a report retention period.
- The durable head is authoritative on every normal stream read. An out-of-order Redis latest-pointer update cannot select an older report.
- Cache operations have a 500 ms timeout and fail over to durable storage. Existing authentication has its own dependency handling and remains unchanged.
- Missing, malformed or mismatched cache entries fall back to an institution- and scope-checked MongoDB load.
- Reassembly verifies part sequence, byte count and checksum; incomplete or corrupt snapshots return an error rather than partial figures.
- New persistent reports return `expires_at: null`, so the existing frontend does not disable exports after Redis expiry. No frontend application changes are required.
- Excel and PDF with a `report_id` load the same immutable saved result. Prior completed generations remain addressable after a refresh.
- An already-open page holding a version-1 report ID can still export its old cache snapshot while its original Redis TTL remains valid. It is not silently converted into a newly calculated report.

## Scope and operational boundaries

The first migrated path is `/reports/attainment/stream`, with exact-snapshot Excel/PDF retrieval. The legacy JSON summary and legacy exports without `report_id` retain their existing live calculation behavior. Other report families have not been converted yet.

Authorization and the college-only guard remain in the router. Every stored read uses institution identity and scope checks. Source marks, rubrics, transcripts, issued evidence packs and the approved dashboard layout are unchanged by the storage implementation.

The worker queue is not started or modified. No external model call is needed. A genuinely new scope, a rules-version change or an explicit Refresh can still require the full calculation. Saved snapshots survive application restarts and Redis eviction; they still depend on the MongoDB database and its backups remaining available.

## Verification evidence

Offline tests cover cache eviction, unavailable and slow Redis, corrupt cache recovery, scope/institution isolation, bounded multi-part UTF-8 round trips, missing/corrupt parts, failed publication, build-order fencing, rules changes and exact old-snapshot exports. Existing calculation, golden report, PDF, stream and compression tests are included in the verification run.

Final verification: **143 backend tests passed**. The exact-snapshot PDF route was checked offline after cache eviction and a simulated source-mark change; rendering remains the existing PDF implementation.

The live local check uses saved Demo University data and only writes report storage/cache. It builds a 500-course snapshot, evicts its single Redis key, reloads it, restarts the API, evicts that key again, and verifies the same report ID and calculation date are returned with a single complete event. It also requests Excel from that exact report ID. It never flushes Redis or changes source marks.

Local scripts and measurements are saved under `D:/LMS github/output/report-performance/verify_phase2.py` and `phase2-results.json`. These are local observations, not production P95 guarantees.

| Live check through the frontend proxy | Observation |
| --- | --- |
| First calculation and durable publication, 500 courses | 108.953 seconds |
| Read after deleting only the report's Redis key | 1.021 seconds, original report ID and calculation date |
| Read after API restart and deleting the same Redis key | 1.030 seconds, original report ID and calculation date |
| Exact-snapshot Excel before/after API restart | HTTP 200 in 2.154 / 1.946 seconds |
| Stored snapshot | 185,485 JSON bytes, one bounded part |

Both recovery reads returned a single complete event, with no calculation progress events. Redis was repopulated. The first full calculation has not been accelerated by this phase; recovery reads reuse completed work.
