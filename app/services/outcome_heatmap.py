"""Read-only heatmap projection of existing frozen attainment calculations."""
import asyncio
import html
import io
import re
import json
import time
from copy import deepcopy
from collections import Counter, OrderedDict
from datetime import datetime, timezone

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app.services import report_store, report_outbox, report_jobs
from app.services import report_consolidated_co as co_source, report_direct_po as po_source, report_pso_attainment as pso_source
from app.services.graduation_success import metadata, oid, ACTIVE
from app.services.report_po_register import normal_code
from app.services.reports_attainment_runs import scope_key
from app.services.reports_privacy import SMALL_GROUP

FAMILIES = {'CO': ('consolidated-co', co_source, {'consolidated-co-v1', 'consolidated-co-v2'}),
            'PO': ('direct-po', po_source, {'direct-po-v1'}),
            'PSO': ('pso-attainment', pso_source, {'pso-direct-v1'})}
STATUS = {'met': 'Target met', 'below': 'Below target', 'target_missing': 'Target not set',
          'unavailable': 'Result unavailable', 'suppressed': 'Small group', 'unmapped': 'Not mapped',
          'stale': 'Source changed', 'not_defined': 'Not defined for this course'}
_CACHE = OrderedDict()


def compact(saved, kind):
    """Cache public calculation fields and anonymous coverage only, never student payloads."""
    result = {k: saved[k] for k in ('report_id','snapshot','generated_at','institute','scope','scope_labels','filters','rules','dependency','target') if k in saved}
    result['groups'] = [{'id': g.get('id'), 'name': g.get('name'), 'columns': [
        {k: c.get(k) for k in ('code','statement','declared')} for c in g.get('columns', [])]} for g in saved.get('groups', [])]
    result['courses'] = []
    for course in saved.get('courses', []):
        row = {k: course.get(k) for k in ('id','name','code','programme','programme_id','department','department_id','batch','batch_id','semester','scale','issues','status')}
        if kind == co_source.KIND:
            row['cos'] = [{k: c.get(k) for k in ('code','description','score','target','status','categories')} for c in course.get('cos', [])]
            for c in row['cos']:
                c['categories'] = [{k: item.get(k) for k in ('category','component','weight','level','achievement_percent')} for item in c.get('categories') or []]
            row['_coverage'] = {normal_code(c['code']): coverage(course, normal_code(c['code'])) for c in course.get('cos', [])}
        else:
            row['po'] = {code: {k: cell.get(k) for k in ('code','statement','status','percent','target','attained_weight','total_weight','evidence')} for code,cell in course.get('po', {}).items()}
            for c in row['po'].values():
                c['evidence'] = [{k: item.get(k) for k in ('code','statement','score','target','weight','counted_weight','reason')} for item in c.get('evidence') or []]
        result['courses'].append(row)
    return result


async def saved_source(db, institute, report_id, key, kind):
    cache_key = (str(institute), key, kind, report_id)
    manifest = await db['report_manifests'].find_one({'_id': report_id, 'institute_id': str(institute),
        'report_type': kind, 'scope_key': key, 'state': 'complete', 'schema': report_store.SCHEMA}, {'sha256': 1})
    cached = _CACHE.get(cache_key)
    if manifest and cached and cached['sha'] == manifest['sha256'] and time.monotonic()-cached['time'] < 300:
        _CACHE.move_to_end(cache_key)
        return deepcopy(cached['data'])
    saved = await report_store.load(db, institute, report_id, key, kind)
    value = compact(saved, kind)
    if manifest and len(json.dumps(value, default=str).encode()) <= 4*1024*1024:
        _CACHE[cache_key] = {'sha': manifest['sha256'], 'time': time.monotonic(), 'data': deepcopy(value)}
        while len(_CACHE) > 8: _CACHE.popitem(last=False)
    return value
METHOD = ('This heatmap reuses saved consolidated CO, direct PO and direct PSO calculations; it does not grade answers '
          'or compute new mapping scores. CO cells are attainment levels on each course\'s saved scale, not student '
          'percentages; CO1 means different things in different courses and is never averaged across courses. PO/PSO '
          'cells are course-level direct attainment percentages from positive CO mapping weights. Explicit zero '
          'mapping is non-correlation, not a zero attainment score. Programmes are kept separate. Green means value '
          'meets its saved target, amber means below it; grey covers unavailable, unmapped, small-group, missing-target '
          'and stale results. Stale values may remain visible as historical values but get no target verdict. '
          'Cells supported by fewer than 10 eligible students, or unknown student coverage, do not publish values. '
          'PO/PSO coverage uses the minimum assessed-student count over applicable CO evidence. This is a minimum '
          'across CO groups, not a claim that those groups are identical. Counts summarize cells, not students. '
          'No student names or individual marks are returned. Exports pin the source snapshot and observed revision.')


def family(value):
    if value not in FAMILIES:
        raise HTTPException(400, 'Choose CO, PO or PSO attainment')
    return FAMILIES[value]


def finite(value):
    return co_source.finite(value)


async def resolve(db, institute, programme=None, department=None, batch=None, semester=None):
    if semester is not None and (type(semester) is not int or not 1 <= semester <= 20):
        raise HTTPException(400, 'Invalid semester')
    selected = {k: str(oid(v)) if v else None for k, v in [('programme', programme), ('department', department), ('batch', batch)]}
    rows, filters = await metadata(db, institute, **selected)
    if not selected['programme']:
        pids = {r['programme_id'] for r in rows}
        if not pids:
            pids = {p['id'] for p in filters['programmes']}
        if selected['department']:
            pids = {d['programme_id'] for d in filters['departments'] if d['id'] == selected['department']}
        if len(pids) != 1:
            return selected | {'semester': semester}, filters, False
        selected['programme'] = next(iter(pids))
        rows = [r for r in rows if r['programme_id'] == selected['programme']]
    if selected['department']:
        dep = next(d for d in filters['departments'] if d['id'] == selected['department'])
        if dep['programme_id'] != selected['programme']:
            raise HTTPException(400, 'Department does not belong to this programme')
    if not selected['batch'] and len(rows) == 1:
        selected['batch'] = rows[0]['id']
    programme_doc = await db['programmeDetails'].find_one({'_id': oid(selected['programme']), 'institute_id': institute, **ACTIVE}, {'total_semesters': 1})
    course_query = {'institute_id': institute, 'programme_id': oid(selected['programme']), **ACTIVE}
    if selected['batch']:
        course_query['batch_id'] = oid(selected['batch'])
    courses = await db['subjectDetails'].find(course_query, {'semester': 1}).to_list(2001)
    if len(courses) > 2000:
        raise HTTPException(400, 'Select a batch; this programme exceeds 2,000 course offerings')
    semesters = {s['semester'] for s in courses if type(s.get('semester')) is int and 1 <= s['semester'] <= 20}
    total = (programme_doc or {}).get('total_semesters')
    if type(total) is int and 1 <= total <= 20:
        semesters.update(range(1, total + 1))
    filters['semesters'] = sorted(semesters)
    return selected | {'semester': semester}, filters, True


async def read(db, institute, outcome='CO', programme=None, department=None, batch=None, semester=None,
               report_id=None, expected_revision=None, heal=True):
    kind, _, rules = family(outcome)
    selected, filters, available = await resolve(db, institute, programme, department, batch, semester)
    if not available:
        if report_id:
            raise HTTPException(400, 'Select the programme for this saved report')
        return {'state': 'choose_programme', 'scope': selected, 'filters': filters, 'family': outcome, 'data': None}
    key = scope_key(institute, selected['programme'], selected['batch'], semester)
    rid = report_id or await report_store.latest_id(db, institute, key, kind)
    saved = await saved_source(db, institute, rid, key, kind) if rid else None
    dependency = None
    if saved and outcome != 'CO':
        dep = saved.get('dependency') or {}
        if dep.get('report_id'):
            try:
                dependency = await saved_source(db, institute, dep['report_id'], key, co_source.KIND)
            except HTTPException as exc:
                if exc.status_code not in (404, 409, 503):
                    raise
    revision = await report_outbox.revision(db, institute)
    if expected_revision is not None and expected_revision != revision:
        raise HTTPException(409, 'Source records changed. Refresh the heatmap before opening or exporting this cell.')
    job = await report_jobs.active_build(db, institute, key, kind)
    stale = bool(saved and (saved.get('snapshot', {}).get('source_revision') != revision or saved.get('rules') not in rules))
    if saved and outcome != 'CO':
        stale = stale or (saved.get('dependency') or {}).get('source_revision') != saved.get('snapshot', {}).get('source_revision')
        if dependency:
            stale = stale or dependency.get('snapshot', {}).get('source_revision') != saved.get('snapshot', {}).get('source_revision') or dependency.get('rules') not in FAMILIES['CO'][2]
    # The normal page self-heals a lost dispatch. Pinned evidence/exports remain
    # immutable reads and must never queue a rebuild as a side effect.
    # heal=False lets another report (the PO/PSO trend) read saved results without queuing a rebuild.
    if (not saved or stale) and not report_id and not job and heal:
        job = await report_jobs.ensure_refresh(db, institute, selected['programme'],
            selected['batch'], semester, report_type=kind, revision=revision)
    public_job = report_jobs.public_status(job) if job else None
    if public_job:
        lease = job.get('lease_until')
        updated = job.get('updated_at') or job.get('created_at')
        stamp = lease or updated
        public_job['stalled'] = bool(stamp and (datetime.now(timezone.utc) - stamp.replace(tzinfo=timezone.utc)).total_seconds() > (0 if lease else 120))
    state = ('failed' if job and job['state'] == 'failed' else
             'updating' if job and job['state'] in ('queued', 'running') else
             'ready' if saved and not stale else 'stale' if saved else 'preparing')
    return {'state': state,
            'scope': selected, 'filters': filters, 'family': outcome, 'data': saved,
            '_dependency': dependency if outcome != 'CO' else saved,
            'report_id': rid, 'current_revision': revision, 'stale': stale, 'job': public_job}


async def rebuild(db, institute, outcome='CO', programme=None, department=None, batch=None, semester=None):
    _, source, _ = family(outcome)
    selected, filters, available = await resolve(db, institute, programme, department, batch, semester)
    if not available:
        raise HTTPException(400, 'Choose one programme before rebuilding')
    result = await source.read(db, institute, selected['programme'], selected['batch'], semester, rebuild=True)
    return {'state': result['state'], 'scope': selected, 'filters': filters, 'job': result['job']}


def coverage(course, code):
    """Count distinct anonymous evidence keys only; never return their identities."""
    if course and '_coverage' in course:
        value = course['_coverage'].get(code)
        return value if type(value) is int and value >= 0 else 0
    keys = {str(s['key']) for s in (course or {}).get('_students', [])
            if s.get('key') and isinstance(s.get('cos'), dict) and
            isinstance(s['cos'].get(code), dict) and s['cos'][code].get('status') == 'ready'
            and finite(s['cos'][code].get('percent')) is not None}
    return len(keys)


def cell(code, statement, value, target, scale, source_status, n, stale, *, defined=True):
    value, target, scale = finite(value), finite(target), finite(scale)
    if not defined:
        status, value = 'not_defined', None
    elif source_status == 'not_mapped':
        status, value = 'unmapped', None
    elif source_status != 'ready' or value is None or scale is None or scale <= 0 or not 0 <= value <= scale:
        status, value = 'unavailable', None
    elif n < SMALL_GROUP:
        status, value = 'suppressed', None
    elif stale:
        status = 'stale'
    elif target is None or not 0 <= target <= scale:
        status, target = 'target_missing', None
    else:
        status = 'met' if value >= target else 'below'
    if target is not None and (scale is None or not 0 <= target <= scale):
        target = None
    return {'code': code, 'statement': statement or '', 'value': value, 'target': target,
            'scale': scale, 'status': status, 'label': 'Assessed-student coverage unavailable' if status == 'suppressed' and not n else STATUS[status], 'students': n if n >= SMALL_GROUP else None,
            'gap': round(value-target, 3) if status in ('met', 'below') else None}


def rows(envelope):
    saved, outcome, stale = envelope['data'], envelope['family'], envelope['stale']
    if not saved:
        return [], []
    if len(saved.get('courses', [])) > 2000:
        raise HTTPException(400, 'Select a smaller academic scope')
    selected = envelope['scope']
    raw_rows = [r for r in saved['courses'] if r.get('programme_id') == selected['programme']
                and (not selected['department'] or r.get('department_id') == selected['department'])]
    if outcome == 'CO':
        codes = sorted({normal_code(c.get('code', '')) for r in raw_rows for c in r.get('cos', []) if re.fullmatch(r'CO\d+', normal_code(c.get('code', '')))}, key=lambda k: (len(k), k))
        columns = [{'code': code, 'statement': 'Course-specific outcome; open a cell for its statement.'} for code in codes]
    else:
        group = next((g for g in saved.get('groups', []) if g['id'] == selected['programme']), {})
        columns = [{'code': c['code'], 'statement': c.get('statement', '')} for c in group.get('columns', [])
                   if c.get('declared') and re.fullmatch(outcome + r'\d+', c['code'])]
    if len(columns) > 100:
        raise HTTPException(400, 'Too many outcome columns; review programme definitions')
    dependency = {c['id']: c for c in (envelope.get('_dependency') or {}).get('courses', [])}
    result = []
    for raw in raw_rows:
        row = {k: raw.get(k) for k in ('id', 'name', 'code', 'programme', 'programme_id', 'department', 'department_id', 'batch', 'batch_id', 'semester')}
        values = {normal_code(c['code']): c for c in raw.get('cos', [])} if outcome == 'CO' else raw.get('po', {})
        course = dependency.get(raw['id'])
        cells = {}
        for column in columns:
            code = column['code']; source = values.get(code, {})
            if outcome == 'CO':
                cells[code] = cell(code, source.get('description'), source.get('score'), source.get('target'), raw.get('scale'),
                    source.get('status'), coverage(course, code), stale, defined=code in values)
            else:
                applicable = [e for e in source.get('evidence', []) if finite(e.get('weight')) is not None and e['weight'] > 0]
                n = min((coverage(course, e['code']) for e in applicable), default=0)
                cells[code] = cell(code, column['statement'], source.get('percent'), source.get('target'), 100,
                    source.get('status'), n, stale, defined=True)
        row['cells'] = cells
        row['issues'] = list(raw.get('issues') or [])
        result.append(row)
    return result, columns


def view(envelope, search='', status='all', sort='course', page=1, page_size=12, export=False, outcome_code=None):
    if status not in ('all', 'met', 'below', 'attention') or sort not in ('course', 'attention', 'semester') or page < 1 or not 1 <= page_size <= 50:
        raise HTTPException(400, 'Invalid heatmap filters')
    public = {k: v for k, v in envelope.items() if k not in ('data', '_dependency')}
    if not envelope['data']:
        return public | {'data': None}
    all_rows, columns = rows(envelope)
    options = columns
    if outcome_code:
        if outcome_code not in {c['code'] for c in columns}:
            raise HTTPException(400, 'Outcome is not defined in this selection')
        columns = [c for c in columns if c['code'] == outcome_code]
        all_rows = [{**r, 'cells': {outcome_code: r['cells'][outcome_code]}} for r in all_rows]
    needle = search.strip().casefold()
    matched = [r for r in all_rows if (not needle or needle in ' '.join(str(r.get(k) or '') for k in ('name', 'code', 'batch', 'department')).casefold())
               and (status == 'all' or any(c['status'] == status if status != 'attention' else c['status'] not in ('met', 'not_defined', 'unmapped') for c in r['cells'].values()))]
    def order(r):
        name = (str(r['name']).casefold(), str(r['batch']), r['semester'] or 0, r['id'])
        if sort == 'attention':
            return (-sum(c['status'] not in ('met', 'not_defined', 'unmapped') for c in r['cells'].values()),) + name
        if sort == 'semester':                     # semester first; courses without a semester go last
            return (r['semester'] is None, r['semester'] or 0, str(r['name']).casefold(), str(r['batch']), r['id'])
        return name
    matched.sort(key=order)
    summary = Counter(c['status'] for r in matched for c in r['cells'].values() if c['status'] != 'not_defined')
    total, pages = len(matched), max(1, (len(matched)+page_size-1)//page_size)
    page = min(page, pages)
    data = envelope['data']
    return public | {'data': {'columns': columns, 'outcome_options': options, 'rows': matched if export else matched[(page-1)*page_size:page*page_size],
        'total': total, 'page': page, 'pages': pages, 'summary': dict(summary), 'scope_courses': len(all_rows),
        'selection': {'search': search.strip(), 'status': status, 'sort': sort, 'outcome_code': outcome_code}, 'generated_at': data['generated_at'],
        'unit': 'level' if envelope['family'] == 'CO' else '%', 'method': METHOD,
        'source_rules': data.get('rules'), 'source_revision': data.get('snapshot', {}).get('source_revision'),
        'dependency_id': (data.get('dependency') or {}).get('report_id')}}


def detail(envelope, course_id, code):
    all_rows, columns = rows(envelope)
    row = next((r for r in all_rows if r['id'] == course_id), None)
    if not row or code not in row['cells'] or row['cells'][code]['status'] == 'not_defined':
        raise HTTPException(404, 'Outcome cell not found in this report selection')
    raw = next(r for r in envelope['data']['courses'] if r['id'] == course_id)
    safe = row | {'selected': row['cells'][code]}
    if envelope['family'] == 'CO':
        value = next(c for c in raw['cos'] if normal_code(c['code']) == code)
        safe['evidence'] = [{k: c.get(k) for k in ('category', 'component', 'weight', 'level', 'achievement_percent')} for c in value.get('categories', [])]
        if safe['selected']['value'] is None:
            safe['evidence'] = [{**e, 'level': None, 'achievement_percent': None} for e in safe['evidence']]
        safe['formula'] = co_source.METHOD
    else:
        value = raw.get('po', {}).get(code, {})
        safe['evidence'] = [{k: c.get(k) for k in ('code', 'statement', 'weight', 'score', 'target', 'counted_weight', 'reason')} for c in value.get('evidence', [])]
        if safe['selected']['value'] is None:
            safe['evidence'] = [{**e, 'score': None, 'counted_weight': None, 'reason': 'Result not publishable'} for e in safe['evidence']]
        safe['attained_weight'] = value.get('attained_weight') if safe['selected']['value'] is not None else None
        safe['total_weight'] = value.get('total_weight') if safe['selected']['value'] is not None else None
        safe['formula'] = po_source.METHOD if envelope['family'] == 'PO' else pso_source.METHOD
    return {'course': safe, 'family': envelope['family'], 'report_id': envelope['report_id'],
            'current_revision': envelope['current_revision'], 'stale': envelope['stale']}


def workbook(public):
    data = public['data']; book = Workbook(); tab = book.active; tab.title = 'Attainment heatmap'
    tab.append(['Course', 'Code', 'Department', 'Batch', 'Semester'] + [c['code'] for c in data['columns']])
    evidence = book.create_sheet('Cell values and status')
    evidence.append(['Course', 'Batch', 'Semester', 'Outcome', 'Statement', 'Value', 'Unit', 'Scale', 'Target', 'Status', 'Evidence students'])
    colors = {'met': 'D8EDE5', 'below': 'FFF0D5', 'target_missing': 'EDF1F5', 'unavailable': 'EDF1F5', 'suppressed': 'EDF1F5', 'unmapped': 'EDF1F5', 'stale': 'EDF1F5', 'not_defined': 'EDF1F5'}
    for row in data['rows']:
        tab.append([row[k] for k in ('name', 'code', 'department', 'batch', 'semester')] + [row['cells'][c['code']]['value'] for c in data['columns']])
        for i, column in enumerate(data['columns'], 6):
            value = row['cells'][column['code']]
            tab.cell(tab.max_row, i).fill = PatternFill('solid', fgColor=colors[value['status']])
            evidence.append([row['name'], row['batch'], row['semester'], column['code'], value['statement'], value['value'], data['unit'], value['scale'], value['target'], value['label'], value['students']])
    info = book.create_sheet('Method and snapshot')
    for k, v in [('Family', public['family']), ('Snapshot', public['report_id']), ('Source revision', data['source_revision']),
        ('Observed revision', public['current_revision']), ('Stale', public['stale']), ('Filters', str(data['selection'])), ('Method', METHOD)]:
        info.append([k, v])
    for sheet in book:
        sheet.freeze_panes = 'F2' if sheet == tab else 'A2'; sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]: cell.font = Font(bold=True)
        for col in sheet.columns: sheet.column_dimensions[col[0].column_letter].width = 24
        for cells in sheet:
            for c in cells:
                if isinstance(c.value, str): c.data_type = 's'
                c.alignment = Alignment(wrap_text=True, vertical='top')
    out = io.BytesIO(); book.save(out); return out.getvalue()


def pdf_html(public):
    data = public['data']
    if len(data['rows']) > 1000 or len(data['rows']) * max(1, len(data['columns'])) > 5000:
        raise HTTPException(400, 'Narrow the course or outcome selection for PDF')
    e = lambda v: html.escape(str(v if v is not None else 'Unavailable'))
    sections = []
    columns = data['columns']
    for offset in range(0, len(columns), 8):
        part = columns[offset:offset+8]
        body = ''
        for row in data['rows']:
            body += f'<tr><td>{e(row["name"])}<br>{e(row["code"])} / {e(row["batch"])} / S{e(row["semester"])}</td>'
            for column in part:
                c = row['cells'][column['code']]
                color = '#d8ede5' if c['status'] == 'met' else '#fff0d5' if c['status'] == 'below' else '#edf1f5'
                value = f'{c["value"]} / {c["scale"]}' if c['value'] is not None and data['unit'] == 'level' else c['value']
                body += f'<td style="background:{color}">{e(value)}{e(data["unit"]) if c["value"] is not None and data["unit"]=="%" else ""}<br><small>{e(c["label"])}<br>Target {e(c["target"])}</small></td>'
            body += '</tr>'
        sections.append('<section><table><thead><tr><th>Course offering</th>' + ''.join(f'<th>{e(c["code"])}</th>' for c in part) + '</tr></thead><tbody>'+body+'</tbody></table></section>')
    return ('<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}body{font:10px Arial;color:#253e50}'
        'table{width:100%;border-collapse:collapse;table-layout:fixed;margin:16px 0}th,td{border:1px solid #dce5ec;padding:7px;overflow-wrap:anywhere}'
        'th:first-child{width:25%}thead{display:table-header-group;background:#f0f5f7}tr{break-inside:avoid}section+section{break-before:page}p{line-height:1.6}</style></head><body>'
        f'<h1>{e(public["family"])} Attainment Heatmap</h1><p>Snapshot {e(public["report_id"])} / generated {e(data["generated_at"])} / unit {e(data["unit"])} / source changed: {e(public["stale"])}</p>'
        f'<p>{e(METHOD)}</p>'+(''.join(sections) or '<p>No courses match the filters.</p>')+'</body></html>')
