"""Course-offering pass rates from non-stale final transcripts, never raw exam marks."""
import html
import io
from collections import defaultdict

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from app.services import report_credit_distribution as catalogue
from app.services.report_co_register import oid
from app.services.reports_overview import FAIL_GRADES, GRADE_ORDER, PASS_TARGET_PERCENT
from app.services import reports_privacy as privacy
from app.utils.grade_points import GRADE_POINTS

PASS_GRADES = (set(GRADE_ORDER) | set(GRADE_POINTS)) - FAIL_GRADES
STATUSES = {'all', 'available', 'below_target', 'suppressed', 'no_results', 'review'}
METRICS = ('appeared', 'passed', 'failed', 'pass_pct', 'unclassified', 'stale', 'conflicts')
NOTE = ('Pass % = passed / (passed + failed) × 100, using saved final transcript grades. F/U are failures; '
        'recognised passing grades follow the existing report/grade-point vocabulary. Blank or unrecognised grades, '
        'stale transcripts and duplicate/conflicting results are excluded, never counted as failures. '
        'Appeared means classified final results, not attendance or enrolment. Courses are separate by saved offering ID. '
        'Legacy entries match only a unique course within the same batch and semester, by ID, code or exact normalised name. '
        'Ambiguous or unmatched entries are not guessed. No result does not mean zero pass %. '
        'Fewer than 10 classified students: all result counts and rates are hidden in the screen and downloads. '
        'Cards/charts cover the academic scope; search/status filter the course table and downloads. '
        'The comparison target is a report benchmark, not a course passing mark. This is a working report, not an issued result.')


def norm(value):
    return ' '.join(str(value or '').strip().casefold().split())


def counts(rows):
    return {'courses': len(rows), 'available': sum(r['status'] == 'available' for r in rows),
            'below_target': sum(r['status'] == 'available' and r['pass_pct'] < PASS_TARGET_PERCENT for r in rows),
            'suppressed': sum(r['status'] == 'suppressed' for r in rows),
            'no_results': sum(r['status'] == 'no_results' for r in rows),
            'review': sum(r['needs_review'] for r in rows)}


async def build(db, institute_id, programme=None, department=None, batch=None, semester=None,
                search='', status='all', page=1, page_size=25, export=False):
    if status not in STATUSES or page < 1 or not 1 <= page_size <= 100:
        raise HTTPException(400, 'Invalid result status or pagination')
    # Include sibling departments during matching: a name shared in a batch is ambiguous even under a department filter.
    base = await catalogue.build(db, institute_id, programme, None, batch, semester, export=True)
    department_id = oid(department, 'department')
    if department_id:
        selected = next((d for d in base['filters']['departments'] if d['id'] == str(department_id)), None)
        if not selected:
            raise HTTPException(404, 'Department not found')
        if programme and selected['programme_id'] and selected['programme_id'] != programme:
            raise HTTPException(400, 'Department does not belong to this programme')
        selected_batch = next((b for b in base['filters']['batches'] if b['id'] == batch), {})
        if selected_batch.get('department_id') and selected_batch['department_id'] != str(department_id):
            raise HTTPException(400, 'Batch does not belong to this department')
    courses = base['courses']['items']
    by_id = {r['id']: r for r in courses}
    aliases = defaultdict(set)
    for r in courses:
        for field in ('name', 'code'):
            if norm(r[field]) and r['batch_id'] and r['semester'] is not None:
                aliases[(r['batch_id'], r['semester'], field, norm(r[field]))].add(r['id'])
    batch_ids = {r['batch_id'] for r in courses if r['batch_id']}
    from bson import ObjectId
    query = {'institute_id': institute_id, 'batch_id': {'$in': [ObjectId(b) for b in batch_ids] + list(batch_ids)},
             'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}, 'is_active': {'$ne': False}}
    if semester is not None:
        query['semester_no'] = semester
    records = await db['academic_transcripts'].find(query, {'batch_id': 1, 'semester_no': 1, 'student_id': 1,
        'subjects': 1, 'is_stale': 1}).to_list(None) if batch_ids else []
    grouped = defaultdict(list)
    for record in records:
        sid, sem = norm(record.get('student_id')), record.get('semester_no')
        if sid and type(sem) is int:
            grouped[(str(record.get('batch_id')), sem, sid)].append(record)
    slots = defaultdict(dict)
    unresolved = False
    for (bid, sem, sid), documents in grouped.items():
        entries = defaultdict(list)
        for record in documents:
            subjects = record.get('subjects')
            for entry in subjects if isinstance(subjects, list) else []:
                if not isinstance(entry, dict):
                    unresolved = True
                    continue
                if entry.get('subject_id'):
                    candidate = by_id.get(str(entry['subject_id']))
                    candidates = {candidate['id']} if candidate and candidate['batch_id'] == bid and candidate['semester'] == sem else set()
                elif entry.get('subject_code'):
                    candidates = aliases[(bid, sem, 'code', norm(entry['subject_code']))]
                else:
                    candidates = aliases[(bid, sem, 'name', norm(entry.get('subject')))]
                if len(candidates) != 1:
                    unresolved = True
                    continue
                entries[next(iter(candidates))].append((record, entry))
        for cid, matched in entries.items():
            if len(documents) != 1 or len(matched) != 1:
                result = 'conflicts'
            elif matched[0][0].get('is_stale'):
                result = 'stale'
            else:
                grade = str(matched[0][1].get('grade') or '').strip().upper()
                result = 'failed' if grade in FAIL_GRADES else 'passed' if grade in PASS_GRADES else 'unclassified'
            slots[cid][sid] = result
    rows = []
    for course in courses:
        if department_id and course['department_id'] != str(department_id):
            continue
        values = list(slots[course['id']].values())
        totals = {key: values.count(key) for key in ('passed', 'failed', 'unclassified', 'stale', 'conflicts')}
        n = totals['passed'] + totals['failed']
        state = 'available' if n >= privacy.SMALL_GROUP else 'suppressed' if n else 'no_results'
        row = {k: course[k] for k in ('id', 'name', 'code', 'programme', 'department', 'batch', 'semester',
                                     'programme_id', 'department_id', 'batch_id')}
        row.update(totals, appeared=n, pass_pct=round(100 * totals['passed'] / n, 1) if n else None,
                   status=state, low_n=privacy.SMALL_GROUP <= n < privacy.LOW_NUMBER,
                   needs_review=any(totals[k] for k in ('unclassified', 'stale', 'conflicts')))
        if state != 'available':
            row.update({k: None for k in METRICS})
        rows.append(row)
    needle = norm(search)
    matches = [r for r in rows if (status == 'all' or r['status'] == status or status == 'review' and r['needs_review']
        or status == 'below_target' and r['status'] == 'available' and r['pass_pct'] < PASS_TARGET_PERCENT)
        and (not needle or needle in norm(' '.join(r[k] for k in ('name', 'code', 'programme', 'department', 'batch'))))]
    matches.sort(key=lambda r: (r['pass_pct'] is None, r['pass_pct'] if r['pass_pct'] is not None else 101,
                               r['name'].casefold(), r['id']))
    pages = max(1, (len(matches) + page_size - 1) // page_size)
    page = min(page, pages)
    chart = sorted((r for r in rows if r['status'] == 'available'), key=lambda r: (r['pass_pct'], r['name'], r['id']))
    return {'institute': base['institute'], 'generated_at': base['generated_at'],
        'scope': {**base['scope'], 'department': str(department_id) if department_id else None},
        'scope_labels': {**base['scope_labels'], 'department': selected['name'] if department_id else 'All'},
        'filters': base['filters'], 'selection': {'search': search.strip(), 'status': status},
        'summary': counts(rows), 'matching_summary': counts(matches), 'target': PASS_TARGET_PERCENT,
        'privacy_minimum': privacy.SMALL_GROUP, 'unresolved_entries': unresolved,
        'comparison': chart[:12], 'comparison_total': len(chart),
        'courses': {'items': matches if export else matches[(page - 1) * page_size:page * page_size],
                    'total': len(matches), 'page': page, 'pages': pages}, 'note': NOTE}


HEADERS = ['Programme', 'Department', 'Batch', 'Semester', 'Course code', 'Course name',
           'Classified results (appeared)', 'Passed', 'Failed', 'Pass %', 'Unclassified', 'Stale', 'Conflicts', 'Status', 'Needs review']


def export_rows(report):
    for r in report['courses']['items']:
        yield [r[k] for k in ('programme', 'department', 'batch', 'semester', 'code', 'name', *METRICS,
                              'status', 'needs_review')]


def workbook(report):
    book = Workbook()
    sheet = book.active
    sheet.title = 'Course pass percentage'
    sheet.append(HEADERS)
    for row in export_rows(report):
        sheet.append(row)
    info = book.create_sheet('Report info')
    for k, v in [('Institute', report['institute']), ('Generated UTC', report['generated_at']),
        *report['scope_labels'].items(), *report['selection'].items(), ('Comparison target %', report['target']),
        ('Unresolved transcript entries', report['unresolved_entries']), ('Method', NOTE)]:
        info.append([k, v])
    for scope in ('summary', 'matching_summary'):
        for k, v in report[scope].items():
            info.append([f'{scope}: {k}', v])
    for tab in book:
        tab.freeze_panes = 'A2'
        tab.auto_filter.ref = tab.dimensions
        for cell in tab[1]:
            cell.font = Font(bold=True)
        for column in tab.columns:
            tab.column_dimensions[column[0].column_letter].width = 25
        for row in tab:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
                cell.alignment = Alignment(wrap_text=True, vertical='top')
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def pdf_html(report):
    e = lambda v: html.escape(str(v if v is not None and v != '' else '—'))
    rows = []
    for r in report['courses']['items']:
        context = f'{r["programme"]}\n{r["department"]}\n{r["batch"]} / S{r["semester"]}'
        notes = r['status'] + (' / review source results' if r['needs_review'] else '')
        rows.append([f'{r["code"]}\n{r["name"]}', context, r['appeared'], r['passed'], r['failed'], r['pass_pct'], notes])
    cells = ''.join('<tr>' + ''.join(f'<td>{e(v)}</td>' for v in row) + '</tr>' for row in rows)
    scope = ' · '.join(f'{k}: {v}' for k, v in {**report['scope_labels'], **report['selection']}.items())
    return ('<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}'
        'body{font:10px Arial;color:#20364a}table{width:100%;border-collapse:collapse}th,td{padding:7px;border:1px solid #d9e0e7;'
        'white-space:pre-line;vertical-align:top;overflow-wrap:break-word}th{background:#f1f5f9}thead{display:table-header-group}'
        '</style></head><body><h1>Course-wise Pass Percentage</h1>'
        f'<p>{e(report["institute"])} · {e(report["generated_at"][:16])} UTC</p><p>{e(scope)}</p><p>{e(NOTE)}</p>'
        f'<p>{report["courses"]["total"]} matching offerings. Benchmark: {report["target"]}%.</p>'
        '<table><thead><tr>' + ''.join(f'<th>{e(v)}</th>' for v in ['Course', 'Academic scope', 'Appeared', 'Passed', 'Failed', 'Pass %', 'Status'])
        + '</tr></thead><tbody>' + (cells or '<tr><td colspan="7">No matching courses.</td></tr>') + '</tbody></table></body></html>')
