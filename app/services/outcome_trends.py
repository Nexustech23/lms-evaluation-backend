"""PO/PSO history: current results from saved direct reports, automatic yearly records and records saved by hand."""
import asyncio
import hashlib
import html
import io
import json
import re
from copy import deepcopy
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from openpyxl import Workbook
from pymongo import UpdateOne
from pymongo.errors import DuplicateKeyError
from app.services import outcome_heatmap as heat, report_direct_po as direct, report_outbox

COLLECTION = 'outcome_period_history'
RULE = 'outcome-period-v1'
METHOD = ('Direct attainment only. Each dated record preserves its source snapshot, definitions, targets and calculation basis. '
          'Programme percentages sum attained and applicable mapping weights, never average course percentages. '
          'Periods and evidence dates are explicitly declared by an Institute Admin, not inferred from snapshot creation dates. '
          'Only the same semester, outcome definition, calculation basis and data classification receive a change in percentage points. '
          'Incomplete, suppressed and unmapped periods remain gaps. Different cohorts are comparisons, not proof of teaching effectiveness. '
          'An absent period is not zero. The latest recorded revision of each period is displayed; earlier records remain immutable.')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


async def ensure_indexes(db):
    await db[COLLECTION].create_index([('institute_id', 1), ('programme', 1), ('family', 1), ('semester', 1), ('academic_year', 1)])
    # Kept CO coverage outlives nothing important: old reports are cleaned up, so their kept parts expire too.
    await db['report_co_coverage'].create_index('created_at', expireAfterSeconds=60 * 60 * 24 * 60)


def period(year, as_of):
    if not re.fullmatch(r'20\d{2}-20\d{2}', year) or int(year[5:]) != int(year[:4])+1:
        raise HTTPException(400, 'Academic year must be consecutive, for example 2025-2026')
    try:
        day = date.fromisoformat(as_of)
    except (TypeError, ValueError):
        raise HTTPException(400, 'Evidence date must be YYYY-MM-DD')
    if day.year not in (int(year[:4]), int(year[5:])) or day > datetime.now(ZoneInfo('Asia/Kolkata')).date():
        raise HTTPException(400, 'Evidence date must belong to the declared year and cannot be in the future')
    return day.isoformat()


def summarise(envelope):
    """Programme-level values for one envelope's courses, computed from saved weights. Writes nothing.

    Suppressed (small-group) values are hidden. Partial values keep their percentage here; record()
    removes every non-ready percentage before anything is saved as a historical period.
    """
    raw, columns = heat.rows(envelope)
    if not raw or not columns:
        return None
    source = envelope['data']
    ids = {r['id'] for r in raw}
    source_rows = [r for r in source['courses'] if r['id'] in ids]
    for course in source_rows:
        for column in columns:
            cell = course.get('po', {}).get(column['code'], {})
            if cell.get('status') != 'ready': continue
            numerator, denominator, percent = [heat.finite(cell.get(k)) for k in ('attained_weight','total_weight','percent')]
            if (numerator is None or denominator is None or percent is None or denominator <= 0
                    or not 0 <= numerator <= denominator or not 0 <= percent <= 100
                    or abs(percent-round(numerator/denominator*100,2)) > .011):
                raise HTTPException(409, 'Saved direct percentages and mapping weights are inconsistent; rebuild the source report')
    values = direct.roll_up(source_rows, columns, source.get('target'))
    for value in values:
        code = value['code']
        hidden = any(r['cells'][code]['status'] == 'suppressed' for r in raw)
        if hidden:
            value.update(percent=None, attained_weight=None, total_weight=None, attained=None, status='suppressed')
        value['definition_key'] = digest([code, ' '.join(value['statement'].split()).casefold()])
    dep = envelope.get('_dependency') or {}
    mappings = {c['id']:c.get('po', {}) for c in source_rows}
    policy = []
    for c in dep.get('courses', []):
        if c['id'] not in ids: continue
        config = {'course':str(c.get('code') or c.get('name')).strip().casefold(), 'scale':c.get('scale'),
                  'cos':sorted([{'code':co['code'],'statement':' '.join((co.get('description') or '').split()).casefold(),
                     'target':co.get('target'),'categories':sorted([{k:cat.get(k) for k in ('category','component','weight')}
                      for cat in co.get('categories') or []],key=lambda cat:json.dumps(cat,sort_keys=True))}
                      for co in c.get('cos', [])],key=lambda co:co['code']),
                  'mapping':{code:sorted([(e['code'], e.get('weight')) for e in cell.get('evidence',[])])
                     for code,cell in mappings.get(c['id'],{}).items()}}
        policy.append(json.dumps(config,sort_keys=True))
    policy.sort()
    return {'raw': raw, 'values': values, 'basis_key': digest([source['rules'], dep.get('rules'), policy]),
            'course_set': digest(sorted((r['code'] or r['name']) for r in raw))}


def record(envelope, academic_year, as_of, classification, actor, origin='manual'):
    if envelope.get('state') != 'ready' or envelope.get('stale') or not envelope.get('_dependency'):
        raise HTTPException(409, 'A current completed direct report with its CO dependency is required')
    scope = envelope['scope']
    if not scope.get('batch') or not scope.get('semester'):
        raise HTTPException(400, 'Choose one batch and one semester; cumulative and semester results cannot be mixed')
    if classification not in ('institution', 'synthetic_demo'):
        raise HTTPException(400, 'Declare institutional or synthetic demo evidence')
    as_of = period(academic_year, as_of)
    summary = summarise(envelope)
    if not summary:
        raise HTTPException(409, 'No course/outcome evidence exists for this selection')
    raw, values, source = summary['raw'], summary['values'], envelope['data']
    for value in values:
        # Publish no provisional percentage as a complete historical period.
        if value['status'] != 'ready':
            value.update(percent=None, attained_weight=None, total_weight=None, attained=None)
    return {'schema': 1, 'rules': RULE, 'programme': scope['programme'], 'department': scope.get('department'),
            'batch': scope['batch'], 'semester': scope['semester'], 'family': envelope['family'],
            'academic_year': academic_year, 'as_of': as_of, 'classification': classification,
            'origin': origin, 'recorded_at': datetime.now(timezone.utc).isoformat(), 'recorded_by': str(actor),
            'source_report_id': envelope['report_id'], 'source_revision': envelope['current_revision'],
            'source_generated_at': source['generated_at'], 'dependency_id': source['dependency']['report_id'],
            'source_rules': source['rules'], 'basis_key': summary['basis_key'],
            'batch_label': next((r['batch'] for r in raw), scope['batch']), 'courses': len(raw),
            'course_set': summary['course_set'], 'outcomes': values}


async def candidate(db, institute, family, programme, department, batch, semester, report_id=None, expected_revision=None):
    if not batch:
        raise HTTPException(400, 'Select a source batch')
    try:
        envelope = await heat.read(db, institute, family, programme, department, batch, semester, report_id, expected_revision, heal=False)
    except HTTPException as exc:
        if exc.status_code != 404 and not (exc.status_code == 409 and exc.detail == 'Report snapshot does not match the selected scope'): raise
        envelope = None
    if not envelope or not envelope.get('data'):
        # A frozen cumulative source may be safely projected to its recorded semester courses.
        # Never reassign the cumulative programme percentage to a semester.
        envelope = await heat.read(db, institute, family, programme, department, batch, None, report_id, expected_revision, heal=False)
        if envelope.get('data'):
            envelope = deepcopy(envelope)
            envelope['scope']['semester'] = semester
            envelope['data']['courses'] = [c for c in envelope['data']['courses'] if c.get('semester') == semester]
    return envelope


async def capture(db, institute, actor, *, family, programme, department, batch, semester,
                  report_id, expected_revision, academic_year, as_of, classification):
    if family not in ('PO', 'PSO'):
        raise HTTPException(400, 'Choose PO or PSO')
    envelope = await candidate(db, institute, family, programme, department, batch, semester, report_id, expected_revision)
    item = record(envelope, academic_year, as_of, classification, actor)
    item['institute_id'] = str(institute)
    item['_id'] = digest({k: item[k] for k in ('institute_id','programme','department','batch','semester','family','academic_year','as_of','source_report_id','classification')})
    if await report_outbox.revision(db, institute) != expected_revision:
        raise HTTPException(409, 'Source changed; refresh before recording this period')
    try:
        await db[COLLECTION].insert_one(item)
    except DuplicateKeyError:
        return {'id': item['_id'], 'already_recorded': True}
    return {'id': item['_id'], 'already_recorded': False}


def comparison(items, code=None, mode='years', batch=None, year=None):
    if mode not in ('years', 'batches'):
        raise HTTPException(400, 'Choose year trend or batch comparison')
    # One revision per logical period, deterministically selected; no summing overlapping snapshots.
    slots = {}
    # A record an admin saved by hand outranks the automatic yearly record for the same period.
    for r in sorted(items, key=lambda r: (r.get('origin') != 'automatic', r['recorded_at'], r['_id'])):
        slots[(r['batch'], r['academic_year'])] = r
    records = list(slots.values())
    batches = sorted({(r['batch'], r['batch_label']) for r in records})
    years = sorted({r['academic_year'] for r in records})
    options = sorted({o['code'] for r in records for o in r['outcomes']}, key=lambda c: (len(c), c))
    # The outcome may come from current results only; history then simply has no value for it.
    code = code or (options[0] if options else None)
    selected = [r for r in records if (not batch or r['batch'] == batch) and (mode == 'years' or not year or r['academic_year'] == year)]
    selection_required = mode == 'years' and len({r['academic_year'] for r in selected}) < len(selected)
    if selection_required:
        selected = []
    if mode == 'batches':
        # Latest selected academic period per cohort, never two bars for the same cohort.
        selected = list({r['batch']:r for r in sorted(selected,key=lambda r:r['academic_year'])}.values())
    selected.sort(key=lambda r: (r['academic_year'], r['batch_label']))
    rows = []
    for r in selected:
        row = {k: r[k] for k in ('_id','batch','batch_label','semester','academic_year','as_of','classification','courses','source_report_id','source_revision','source_generated_at','recorded_at')}
        row['origin'] = r.get('origin', 'manual')
        row['revision_count'] = sum(i['batch']==r['batch'] and i['academic_year']==r['academic_year'] for i in items)
        row['cells'] = {o['code']: {**o, 'delta': None, 'comparison_note': ''} for o in r['outcomes']}
        rows.append(row)
    for index, row in enumerate(rows):
        for outcome, cell in row['cells'].items():
            if not index:
                cell['comparison_note'] = 'First available period'
                continue
            previous, current = selected[index-1], selected[index]
            prev = next((c for c in previous['outcomes'] if c['code'] == outcome), None)
            reasons = []
            if not prev or prev['definition_key'] != cell['definition_key']: reasons.append('Outcome definition differs')
            if previous['basis_key'] != current['basis_key']: reasons.append('Calculation basis differs')
            if previous['classification'] != current['classification']: reasons.append('Saved under a different data type')
            if not prev or prev['status'] != 'ready' or cell['status'] != 'ready': reasons.append('Complete publishable evidence required')
            if mode == 'years' and int(current['academic_year'][:4])-int(previous['academic_year'][:4]) != 1: reasons.append('Missing academic year between records')
            if not reasons:
                cell['delta'] = round(cell['percent']-prev['percent'], 2)
            if previous['course_set'] != current['course_set']: reasons.append('Course composition differs; comparison is descriptive')
            if previous['batch'] != current['batch']: reasons.append('Different student cohorts; comparison is descriptive')
            if prev and prev.get('target') != cell.get('target'): reasons.append('Saved target changed')
            cell['comparison_note'] = '; '.join(reasons) or 'Comparable saved calculation basis'
    latest = next((r['cells'].get(code) for r in reversed(rows) if r['cells'].get(code)), None)
    changes = [r['cells'][code]['delta'] for r in rows if code in r['cells'] and r['cells'][code]['delta'] is not None]
    # Which two saved periods the latest change compares, so the screen can name them, and whether the newest
    # period was left out of it (it then has no comparable earlier record).
    pairs = [(rows[i - 1], r) for i, r in enumerate(rows) if i and code in r['cells'] and r['cells'][code]['delta'] is not None]
    period = lambda r: {'academic_year': r['academic_year'], 'batch': r['batch'], 'batch_label': r['batch_label']}
    newest = rows[-1] if rows else None
    newest_left_out = bool(pairs and newest is not pairs[-1][1] and code in newest['cells'])
    # No comparable pair means the change is unknown, not zero.
    return {'mode':mode,'selected_batch':batch,'selected_year':year,'selected_code':code,
            'batches':[{'id':i,'name':n} for i,n in batches], 'years':years,'outcome_options':options,
            'rows':rows,'selection_required':selection_required,
            'summary':{'periods':len(rows),'latest':latest.get('percent') if latest else None,
                       'comparable':len(changes),'last_change':changes[-1] if changes else None,
                       'change_from':period(pairs[-1][0]) if pairs else None,
                       'change_to':period(pairs[-1][1]) if pairs else None,
                       'change_same_batch':pairs[-1][0]['batch'] == pairs[-1][1]['batch'] if pairs else None,
                       'newest_not_compared':period(newest) if newest_left_out else None,
                       'improved':sum(v>0 for v in changes) if changes else None,
                       'declined':sum(v<0 for v in changes) if changes else None},
            'method':METHOD,'revision':digest(sorted(r['_id'] for r in selected))}


LIVE_BATCHES = 30
SESSION_START_MONTH = 7  # A college year runs July to June, as in the faculty load report.
CO_KIND = heat.FAMILIES['CO'][0]


def year_of(start, semester):
    """Academic year of a semester: two semesters a year from the batch start year; None if unknown."""
    if type(start) is not int or type(semester) is not int or semester < 1:
        return None
    first = start + (semester - 1) // 2
    return f'{first}-{first + 1}'


def year_started(academic_year, today):
    return today >= date(int(academic_year[:4]), SESSION_START_MONTH, 1)


def year_closed(academic_year, today):
    return today >= date(int(academic_year[5:]), SESSION_START_MONTH, 1)


def today_india():
    return datetime.now(ZoneInfo('Asia/Kolkata')).date()


def synthetic(doc):
    return isinstance((doc or {}).get('demo_seed'), dict) and doc['demo_seed'].get('synthetic') is True


async def batch_details(db, institute, ids):
    from app.services.report_faculty_load import start_year_of
    wanted = [heat.oid(i) for i in ids if i]
    docs = await db['batchDetails'].find({'_id': {'$in': wanted}, 'institute_id': institute},
        {'batch_name': 1, 'start_year': 1, 'department_id': 1, 'demo_seed': 1}).to_list(len(wanted) + 1)
    return {str(d['_id']): {'start': start_year_of(d), 'name': d.get('batch_name'), 'synthetic': synthetic(d),
            'department': str(d['department_id']) if d.get('department_id') else None} for d in docs}


async def synthetic_courses(db, institute, programme):
    docs = await db['subjectDetails'].find({'institute_id': institute, 'programme_id': heat.oid(programme),
        'demo_seed.synthetic': True}, {'_id': 1}).to_list(5001)
    return {str(d['_id']) for d in docs}


COVERAGE = 'report_co_coverage'


def coverage_part(compacted):
    """From a (compacted) CO report, only what current results need: its revision and how many students each course
    CO counts, for hiding small groups."""
    return {'snapshot': {'source_revision': compacted.get('snapshot', {}).get('source_revision')},
            'courses': [{'id': c.get('id'), '_coverage': c.get('_coverage', {})} for c in compacted.get('courses', [])]}


async def keep_co_coverage(db, institute, report, key):
    """Called when a CO report is published: keep its small coverage part in its own document, so current results
    never read the whole report (CO reports can be tens of MB). A saved report never changes, so this cannot go
    stale. Keeping it is only a speed-up: a failure here never fails the build."""
    try:
        part = coverage_part(heat.compact(report, CO_KIND))
        await db[COVERAGE].update_one({'_id': report['report_id'], 'institute_id': str(institute)}, {'$set': {
            'scope_key': key, 'source_revision': part['snapshot']['source_revision'], 'courses': part['courses'],
            'created_at': datetime.now(timezone.utc)}}, upsert=True)
    except Exception:
        pass


async def co_coverage(db, institute, report_id, key):
    """The coverage part of a CO report: from its kept document when there is one, otherwise from the report itself.
    Read-only either way."""
    kept = await db[COVERAGE].find_one({'_id': report_id, 'institute_id': str(institute), 'scope_key': key})
    if kept:
        return {'snapshot': {'source_revision': kept.get('source_revision')}, 'courses': kept.get('courses', [])}
    return coverage_part(await heat.saved_source(db, institute, report_id, key, CO_KIND))


async def snapshots(db, institute, family, programme, batches):
    """Latest saved direct report for the programme and for each batch, read-only. Never queues a build."""
    kind = heat.FAMILIES[family][0]
    keys = {b: heat.scope_key(institute, programme, b, None) for b in [None, *batches]}
    heads = await db['report_heads'].find({
        '_id': {'$in': [heat.report_store.head_id(str(institute), k, kind) for k in keys.values()]},
        'institute_id': str(institute), 'schema': heat.report_store.SCHEMA,
        'rules_version': heat.report_store.RULES_VERSION, 'retired': {'$ne': True}}, {'manifest_id': 1}).to_list(len(keys) + 1)
    by_head = {h['_id']: h.get('manifest_id') for h in heads}
    revision = await report_outbox.revision(db, institute)

    async def one(batch, key):
        rid = by_head.get(heat.report_store.head_id(str(institute), key, kind))
        if not rid:
            return None
        try:
            saved = await heat.saved_source(db, institute, rid, key, kind)
        except HTTPException as exc:
            if exc.status_code in (404, 409, 503):
                return None
            raise
        link = saved.get('dependency') or {}
        dep = None
        if link.get('report_id'):
            try:
                dep = await co_coverage(db, institute, link['report_id'], key)
            except HTTPException as exc:
                if exc.status_code not in (404, 409, 503):
                    raise
        own = saved.get('snapshot', {}).get('source_revision')
        stale = (own != revision or saved.get('rules') not in heat.FAMILIES[family][2]
                 or link.get('source_revision') != own
                 or bool(dep and dep.get('snapshot', {}).get('source_revision') != own))
        return {'family': family, 'data': saved, '_dependency': dep, 'stale': stale,
                'state': 'ready', 'report_id': rid, 'current_revision': revision}

    loaded = await asyncio.gather(*(one(batch, key) for batch, key in keys.items()))
    return {batch: value for batch, value in zip(keys, loaded) if value}


def part(envelope, programme, batch, semester, department=None):
    data = envelope['data']
    courses = [c for c in data.get('courses', []) if str(c.get('batch_id')) == batch and c.get('semester') == semester]
    return {**envelope, 'scope': {'programme': programme, 'department': department, 'batch': batch, 'semester': semester},
            'data': {**data, 'courses': courses}}


def current_row(envelope, programme, department, batch, semester, info, demo_courses):
    """One batch and semester from the saved direct report, or an explicit reason it is unavailable."""
    row = {'batch': batch, 'batch_label': (info or {}).get('name') or 'Unnamed batch', 'semester': semester,
           'academic_year': year_of((info or {}).get('start'), semester), 'cells': {}, 'courses': 0,
           'synthetic': bool((info or {}).get('synthetic')), 'generated_at': None, 'report_id': None}
    if not envelope:
        return row | {'state': 'no_report'}
    subset = part(envelope, programme, batch, semester, department)
    row.update(generated_at=envelope['data'].get('generated_at'), report_id=envelope['report_id'])
    if not subset['data']['courses']:
        return row | {'state': 'no_courses'}
    try:
        summary = summarise(subset)
    except HTTPException:
        return row | {'state': 'inconsistent'}
    if not summary:
        return row | {'state': 'no_courses'}
    row['courses'] = len(summary['raw'])
    row['synthetic'] = row['synthetic'] or any(r['id'] in demo_courses for r in summary['raw'])
    for value in summary['values']:
        shown = value['status'] in ('ready', 'partial')
        row['cells'][value['code']] = {k: value.get(k) for k in ('code', 'statement', 'status', 'target', 'included_courses',
            'blocked_courses', 'not_mapped_courses')} | {'percent': value['percent'] if shown else None,
            'attained': value['attained'] if value['status'] == 'ready' else None}
    return row | {'state': 'stale' if envelope['stale'] else 'ready'}


async def current(db, institute, family, programme, department, semester, batches, focus=None):
    """Current direct results from saved reports: every batch in one semester, and one batch across semesters."""
    truncated = len(batches) > LIVE_BATCHES
    ids = [b['id'] for b in batches[:LIVE_BATCHES]]
    info, sources, demo = await asyncio.gather(batch_details(db, institute, ids),
        snapshots(db, institute, family, programme, ids), synthetic_courses(db, institute, programme))
    source = lambda b: sources.get(b) or sources.get(None)
    compare = [current_row(source(b), programme, department, b, semester, info.get(b), demo) for b in ids]
    def start(b): return (info.get(b) or {}).get('start') or 0
    with_data = [b for b in ids if source(b) and any(str(c.get('batch_id')) == b for c in source(b)['data'].get('courses', []))]
    focus = focus if focus in ids else max(with_data, key=lambda b: (start(b), b), default=None)
    journey = []
    if focus:
        semesters = sorted({c.get('semester') for c in source(focus)['data'].get('courses', [])
                            if str(c.get('batch_id')) == focus and type(c.get('semester')) is int})
        journey = [current_row(source(focus), programme, department, focus, s, info.get(focus), demo) for s in semesters]
    compare.sort(key=lambda r: (r['academic_year'] or '9999', r['batch_label']))
    options = sorted({code for r in compare + journey for code in r['cells']}, key=lambda c: (len(c), c))
    return {'semester': semester, 'focus_batch': focus, 'batches': compare, 'journey': journey,
            'outcome_options': options, 'truncated': truncated}


async def auto_save(db, institute, scope_key, family, today=None):
    """After a direct PO/PSO build: keep one automatic yearly record per batch and semester.

    The academic year comes from the batch start year. A record follows rebuilds until its academic
    year ends (30 June), then stays fixed. Future semesters, unknown years and suppressed or
    incomplete values are skipped. Records saved by hand are never touched.
    """
    kind = heat.FAMILIES[family][0]
    rid = await heat.report_store.latest_id(db, institute, scope_key, kind)
    if not rid:
        return 0
    saved = await heat.saved_source(db, institute, rid, scope_key, kind)
    link = saved.get('dependency') or {}
    if not link.get('report_id'):
        return 0
    dep = await heat.saved_source(db, institute, link['report_id'], scope_key, CO_KIND)
    own = saved.get('snapshot', {}).get('source_revision')
    if link.get('source_revision') != own or dep.get('snapshot', {}).get('source_revision') != own:
        return 0
    today = today or today_india()
    groups = {}
    for course in saved.get('courses', []):
        if course.get('programme_id') and course.get('batch_id') and type(course.get('semester')) is int:
            groups.setdefault((str(course['programme_id']), str(course['batch_id']), course['semester']), True)
    info = await batch_details(db, institute, {b for _, b, _ in groups})
    # Work out every period first, then read and write in two batched calls: the build's lease
    # ends soon after publication, so this must stay short even for a large programme.
    periods = []
    for programme, batch, semester in sorted(groups):
        details = info.get(batch)
        year = year_of((details or {}).get('start'), semester)
        if year and year_started(year, today):
            periods.append((programme, batch, semester, year, details, digest({'institute_id': str(institute),
                'programme': programme, 'batch': batch, 'semester': semester, 'family': family,
                'academic_year': year, 'origin': 'automatic'})))
    if not periods:
        return 0
    existing = {r['_id']: r for r in await db[COLLECTION].find(
        {'_id': {'$in': [p[-1] for p in periods]}, 'institute_id': str(institute)},
        {'outcomes': 1, 'basis_key': 1, 'course_set': 1}).to_list(len(periods) + 1)}
    envelope = {'family': family, 'data': saved, '_dependency': dep, 'stale': False, 'state': 'ready',
                'report_id': rid, 'current_revision': own}
    writes = []
    for programme, batch, semester, year, details, record_id in periods:
        old = existing.get(record_id)
        if old and year_closed(year, today):
            continue  # The year has ended: its record stays as it was.
        end = date(int(year[5:]), SESSION_START_MONTH - 1, 30)
        subset = part(envelope, programme, batch, semester)
        # Seeded data is shown as the college's own (no demo labels on screen), so every automatic record is
        # saved as the college's data and stays comparable with the others.
        try:
            item = record(subset, year, min(today, end, today_india()).isoformat(),
                          'institution', 'automatic', origin='automatic')
        except HTTPException:
            continue
        if not any(o['status'] == 'ready' for o in item['outcomes']):
            continue
        item.update(department=details.get('department'), institute_id=str(institute), _id=record_id)
        if old and all(old.get(k) == item[k] for k in ('outcomes', 'basis_key', 'course_set')):
            continue
        writes.append(UpdateOne({'_id': record_id, 'institute_id': str(institute)},
                                {'$set': {k: v for k, v in item.items() if k != '_id'}}, upsert=True))
    if writes:
        await db[COLLECTION].bulk_write(writes, ordered=False)
    return len(writes)


async def read(db, institute, family='PO', programme=None, department=None, semester=6,
               mode='years', batch=None, year=None, code=None, focus=None):
    if family not in ('PO','PSO') or not 1 <= semester <= 20:
        raise HTTPException(400, 'Invalid family or semester')
    selected, filters, available = await heat.resolve(db, institute, programme, department, None, semester)
    if not available:
        return {'state':'choose_programme','filters':filters,'scope':selected,'data':None}
    query = {'institute_id':str(institute),'programme':selected['programme'],
             'semester':semester,'family':family,'schema':1,'rules':RULE}
    # Automatic records carry their batch's department; records saved for the whole programme have none.
    if department:
        query['department'] = department
    history = await db[COLLECTION].find(query).limit(1001).to_list(1001)
    if len(history)>1000:
        raise HTTPException(400, 'History exceeds 1,000 records; narrow the department')
    scoped = [b for b in filters['batches'] if b['programme_id']==selected['programme'] and (not department or b['department_id']==department)]
    if batch and batch not in {b['id'] for b in scoped}:
        raise HTTPException(404, 'Batch does not belong to this selection')
    live = await current(db, institute, family, selected['programme'], department, semester, scoped, focus)
    options = sorted({*live['outcome_options'], *(o['code'] for r in history for o in r['outcomes'])}, key=lambda c: (len(c), c))
    if code and code not in options:
        raise HTTPException(400, 'Outcome is not present in this selection')
    data = comparison(history, code or (options[0] if options else None), mode, batch, year)
    data['outcome_options'] = options
    data['live'] = live
    return {'state':'ready','family':family,'filters':filters,'scope':selected,'data':data}


def workbook(payload):
    book = Workbook(); sheet=book.active; sheet.title='Outcome trend'
    sheet.append(['Academic year','Batch','Semester','Evidence date','Outcome','Statement','Attainment %','Target %','Status','Change pp','Comparison note','Source snapshot','Recorded revisions'])
    for row in payload['data']['rows']:
        for code, c in row['cells'].items():
            sheet.append([row['academic_year'],row['batch_label'],row['semester'],row['as_of'],code,c['statement'],c['percent'],c['target'],c['status'],c['delta'],c['comparison_note'],row['source_report_id'],row['revision_count']])
    for row in sheet:
        for cell in row:
            if isinstance(cell.value,str): cell.data_type='s'
    sheet.freeze_panes='E2'; sheet.auto_filter.ref=sheet.dimensions
    for column in sheet.columns: sheet.column_dimensions[column[0].column_letter].width=24
    meta=book.create_sheet('Method'); meta.append(['Method',METHOD]); meta.append(['History revision',payload['data']['revision']])
    output=io.BytesIO();book.save(output);return output.getvalue()


def pdf_html(payload):
    d=payload['data']; code=d['selected_code']; rows=[]
    for r in d['rows']:
        c=r['cells'].get(code,{})
        vals=[r['academic_year'],r['batch_label'],r['as_of'],c.get('percent'),c.get('target'),c.get('status'),c.get('delta'),c.get('comparison_note')]
        rows.append('<tr>'+''.join('<td>'+html.escape(str(v) if v is not None else 'Unavailable')+'</td>' for v in vals)+'</tr>')
    return '<html><head><style>@page{size:A4 landscape;margin:15mm}body{font:11px Arial;color:#253e50}table{width:100%;border-collapse:collapse}td,th{padding:9px;border:1px solid #ddd}thead{display:table-header-group}tr{break-inside:avoid}p{line-height:1.6}</style></head><body><h1>'+html.escape(payload['family']+' Performance Trend — '+str(code or 'No outcome'))+'</h1><p>'+html.escape(METHOD)+'</p><p>History revision '+d['revision']+'</p><table><thead><tr>'+''.join('<th>'+s+'</th>' for s in ['Year','Batch','Evidence date','Actual %','Target %','Status','Change pp','Comparison note'])+'</tr></thead><tbody>'+''.join(rows)+'</tbody></table></body></html>'
