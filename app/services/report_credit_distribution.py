"""Exact sums of recorded course-offering credits; no degree-requirement inference."""
import asyncio
import html
import io
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone

from bson.decimal128 import Decimal128
from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from app.models.institute import institute_type_of
from app.services.report_co_register import label, oid
from app.services.reports_overview import institute_name_of

NOTE = ('Totals sum each saved course offering once by record ID. The same subject in different batches or offerings '
        'is counted separately. Select one batch to inspect its recorded curriculum. Totals are not approved degree '
        'credit requirements. Missing and invalid credit values are excluded, never replaced with zero. '
        'Explicit zero-credit courses remain included and are not automatically invalid. Categories and contact hours '
        'are not inferred. Cards/charts cover the academic scope; search/status filter the course list and its separate matching totals.')
STATUSES = {'all', 'positive', 'zero', 'missing', 'invalid', 'review'}


def credit_value(raw):
    if raw is None or isinstance(raw, str) and not raw.strip():
        return None, 'missing'
    if isinstance(raw, bool) or not isinstance(raw, (int, float, Decimal, Decimal128)):
        return None, 'invalid'
    try:
        value = raw.to_decimal() if isinstance(raw, Decimal128) else Decimal(str(raw))
        if not value.is_finite() or value < 0:
            return None, 'invalid'
        return value, 'zero' if value == 0 else 'positive'
    except (InvalidOperation, ValueError, OverflowError):
        return None, 'invalid'


def number(value):
    if value is None:
        return None
    return int(value) if value == value.to_integral_value() else float(value)


def totals(rows):
    available = [r['_credit'] for r in rows if r['_credit'] is not None]
    counts = {status: sum(r['status'] == status for r in rows) for status in ('positive', 'zero', 'missing', 'invalid')}
    return {'credits': number(sum(available, Decimal(0))) if available else None,
            'courses': len(rows), 'included': len(available), 'needs_review': counts['missing'] + counts['invalid'], **counts}


async def build(db, institute_id, programme=None, department=None, batch=None, semester=None,
                search='', status='all', page=1, page_size=25, export=False):
    if status not in STATUSES or page < 1 or not 1 <= page_size <= 100:
        raise HTTPException(400, 'Invalid credit status or pagination')
    if semester is not None and (type(semester) is not int or not 1 <= semester <= 20):
        raise HTTPException(400, 'Invalid semester')
    institute = await db['instituteDetails'].find_one({'_id': institute_id})
    if not institute or institute_type_of(institute) != 'college':
        raise HTTPException(403, 'This report is available for colleges only')
    scope = {k: oid(v, k) for k, v in [('programme', programme), ('department', department), ('batch', batch)]}
    async def catalogue(collection, fields):
        return await db[collection].find({'institute_id': institute_id, 'is_deleted': {'$ne': True},
                                          'deleted': {'$ne': True}}, fields).to_list(None)
    programmes, departments, batches = await asyncio.gather(
        catalogue('programmeDetails', {'programme_name': 1}),
        catalogue('departmentDetails', {'department_name': 1, 'programme_id': 1}),
        catalogue('batchDetails', {'batch_name': 1, 'programme_id': 1, 'department_id': 1}))
    lookup = {k: {r['_id']: r for r in rows} for k, rows in [('programme', programmes), ('department', departments), ('batch', batches)]}
    for key, value in scope.items():
        if value and value not in lookup[key]:
            raise HTTPException(404, f'{key.title()} not found')
    for key in ('department', 'batch'):
        parent = lookup[key].get(scope[key], {}).get('programme_id')
        if scope['programme'] and parent and parent != scope['programme']:
            raise HTTPException(400, f'{key.title()} does not belong to this programme')
    parent_department = lookup['batch'].get(scope['batch'], {}).get('department_id')
    if scope['department'] and parent_department and parent_department != scope['department']:
        raise HTTPException(400, 'Batch does not belong to this department')
    query = {'institute_id': institute_id, 'is_deleted': {'$ne': True}}
    query.update({f'{k}_id': v for k, v in scope.items() if v})
    subjects = await db['subjectDetails'].find(query, {'subject_name': 1, 'subject_code': 1, 'credits': 1,
        'programme_id': 1, 'department_id': 1, 'batch_id': 1, 'semester': 1}).to_list(None)
    semesters = sorted({s['semester'] for s in subjects if type(s.get('semester')) is int and 1 <= s['semester'] <= 20})
    rows, by_semester, by_batch = [], {}, {}
    for subject in subjects:
        saved_semester = subject.get('semester')
        current_semester = saved_semester if type(saved_semester) is int and 1 <= saved_semester <= 20 else None
        if semester is not None and current_semester != semester:
            continue
        value, state = credit_value(subject.get('credits'))
        row = {'id': str(subject['_id']), 'name': label(subject.get('subject_name')), 'code': label(subject.get('subject_code')),
               'semester': current_semester,
               '_credit': value, 'credits': number(value), 'status': state,
               'saved_value': str(subject['credits']) if subject.get('credits') is not None else ''}
        for key in scope:
            ref = subject.get(f'{key}_id')
            row[key] = label(lookup[key].get(ref, {}).get(f'{key}_name'))
            row[f'{key}_id'] = str(ref) if ref else None
        rows.append(row)
        by_semester.setdefault(row['semester'], []).append(row)
        by_batch.setdefault((row['programme_id'], row['batch_id']), []).append(row)
    rows.sort(key=lambda r: (r['programme'].casefold(), r['batch'].casefold(), r['semester'] or 0, r['name'].casefold(), r['id']))
    needle = search.strip().casefold()
    matches = [r for r in rows if (status == 'all' or r['status'] == status or status == 'review' and r['status'] in ('missing', 'invalid'))
               and (not needle or needle in ' '.join(r[k] for k in ('name', 'code', 'programme', 'department', 'batch')).casefold())]
    total = len(matches)
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    if export and total > 20000:
        raise HTTPException(400, 'Too many course rows to export; choose a smaller scope')
    return {'institute': institute_name_of(institute), 'generated_at': datetime.now(timezone.utc).isoformat(),
        'scope': {**{k: str(v) if v else None for k, v in scope.items()}, 'semester': semester},
        'scope_labels': {**{k: lookup[k].get(v, {}).get(f'{k}_name') or 'All' for k, v in scope.items()},
                         'semester': semester if semester is not None else 'All'},
        'selection': {'search': search.strip(), 'status': status}, 'summary': totals(rows), 'matching_summary': totals(matches),
        'semesters': [{'semester': key, **totals(members)} for key, members in sorted(by_semester.items(), key=lambda item: item[0] or 99)],
        'programme_batches': [{'programme_id': pid, 'batch_id': bid, 'programme': members[0]['programme'],
            'batch': members[0]['batch'], **totals(members)} for (pid, bid), members in sorted(by_batch.items(),
                key=lambda item: (item[1][0]['programme'].casefold(), item[1][0]['batch'].casefold(), str(item[0])))],
        'filters': {'programmes': [{'id': str(p['_id']), 'name': p.get('programme_name') or ''} for p in programmes],
            'departments': [{'id': str(d['_id']), 'name': d.get('department_name') or '',
                             'programme_id': str(d['programme_id']) if d.get('programme_id') else None} for d in departments],
            'batches': [{'id': str(b['_id']), 'name': b.get('batch_name') or '',
                        'programme_id': str(b['programme_id']) if b.get('programme_id') else None,
                        'department_id': str(b['department_id']) if b.get('department_id') else None} for b in batches], 'semesters': semesters},
        'courses': {'items': [{k: v for k, v in r.items() if k != '_credit'}
                            for r in (matches if export else matches[(page - 1) * page_size:page * page_size])],
                    'total': total, 'page': page, 'pages': pages}, 'note': NOTE}


HEADERS = ['Programme', 'Department', 'Batch', 'Semester', 'Course code', 'Course name', 'Credits', 'Credit status', 'Saved credit value']
SUMMARY_LABELS = {'credits': 'Recorded credits', 'courses': 'Course offerings', 'included': 'Offerings with usable credits',
                  'needs_review': 'Missing or invalid credit values', 'positive': 'Positive-credit courses',
                  'zero': 'Zero-credit courses', 'missing': 'Missing credit values', 'invalid': 'Invalid credit values'}


def export_rows(report):
    for row in report['courses']['items']:
        yield [row['programme'], row['department'], row['batch'], row['semester'], row['code'], row['name'],
               row['credits'], row['status'], row['saved_value']]


def workbook(report):
    book = Workbook()
    courses = book.active
    courses.title = 'Matching courses'
    courses.append(HEADERS)
    for row in export_rows(report):
        courses.append(row)
    summary = book.create_sheet('Summary')
    summary.append(['Academic scope totals (before search/status)', 'Value'])
    for key, value in report['summary'].items():
        summary.append([SUMMARY_LABELS[key], value])
    summary.append(['Matching courses (after search/status)', 'Value'])
    for key, value in report['matching_summary'].items():
        summary.append([SUMMARY_LABELS[key], value])
    semesters = book.create_sheet('Semester totals')
    semesters.append(['Academic scope — semester', 'Recorded credits', 'Courses', 'Missing', 'Invalid', 'Zero'])
    for row in report['semesters']:
        semesters.append([row['semester'], row['credits'], row['courses'], row['missing'], row['invalid'], row['zero']])
    batches = book.create_sheet('Programme batch totals')
    batches.append(['Academic scope — programme', 'Batch', 'Recorded credits', 'Courses', 'Missing', 'Invalid', 'Zero'])
    for row in report['programme_batches']:
        batches.append([row['programme'], row['batch'], row['credits'], row['courses'], row['missing'], row['invalid'], row['zero']])
    info = book.create_sheet('Report info')
    for key, value in [('Institute', report['institute']), ('Generated UTC', report['generated_at']),
                        *report['scope_labels'].items(), *report['selection'].items(), ('Method', NOTE)]:
        info.append([key, value])
    for sheet in book:
        sheet.freeze_panes = 'A2'
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for column in sheet.columns:
            sheet.column_dimensions[column[0].column_letter].width = 28
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
                cell.alignment = Alignment(wrap_text=True, vertical='top')
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def pdf_html(report):
    e = lambda v: html.escape(str(v if v is not None and v != '' else '-'))
    def table(headers, rows):
        return '<table><thead><tr>' + ''.join(f'<th>{e(h)}</th>' for h in headers) + '</tr></thead><tbody>' + (
            ''.join('<tr>' + ''.join(f'<td>{e(v)}</td>' for v in row) + '</tr>' for row in rows) or
            f'<tr><td colspan="{len(headers)}">No matching records.</td></tr>') + '</tbody></table>'
    scope = ' · '.join(f'{k.title()}: {v}' for k, v in {**report['scope_labels'], **report['selection']}.items())
    return ('<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}'
        'body{font:11px Arial;color:#20364a}table{width:100%;border-collapse:collapse;margin:12px 0 22px}'
        'th,td{border:1px solid #d9e0e7;padding:6px;text-align:left;vertical-align:top;overflow-wrap:anywhere}'
        'th{background:#f1f5f9}thead{display:table-header-group}h2{font-size:15px}</style></head><body>'
        f'<h1>Curriculum Credit Distribution</h1><p>{e(report["institute"])} · {e(report["generated_at"][:16].replace("T", " "))} UTC</p>'
        f'<p>{e(scope)}</p><p>{e(NOTE)}</p>'
        + table(['Summary', 'Recorded credits', 'Courses', 'Missing', 'Invalid', 'Zero'],
            [[title, r['credits'], r['courses'], r['missing'], r['invalid'], r['zero']]
             for title, r in [('Academic scope', report['summary']), ('Matching course list', report['matching_summary'])]])
        + '<h2>Academic scope — semester totals</h2>'
        + table(['Semester', 'Recorded credits', 'Courses'], [[r['semester'], r['credits'], r['courses']] for r in report['semesters']])
        + '<h2>Academic scope — programme and batch totals</h2>'
        + table(['Programme', 'Batch', 'Recorded credits', 'Courses'], [[r['programme'], r['batch'], r['credits'], r['courses']] for r in report['programme_batches']])
        + '<h2>Matching course list</h2>' + table(HEADERS, export_rows(report)) + '</body></html>')
