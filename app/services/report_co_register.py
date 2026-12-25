"""Read-only CO catalogue. No transcript, answer-sheet, or AI reads are needed."""
import asyncio
import html
import io
from collections import Counter
from datetime import datetime, timezone

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from app.models.institute import institute_type_of
from app.services.reports_overview import institute_name_of

STATUSES = {'all', 'documented', 'incomplete', 'missing', 'attention'}
NOTE = ('This register lists the currently saved course outcomes. Documentation status checks codes and statements only; '
        'it does not certify academic quality or approval. Recent changes are tracked from feature activation only. Charts cover the academic scope; '
        'search and documentation status filter the register and downloads.')


def label(value):
    return value.strip() if isinstance(value, str) else ''


def oid(value, name):
    if not value:
        return None
    if not ObjectId.is_valid(str(value)):
        raise HTTPException(400, f'Invalid {name}')
    return ObjectId(str(value))


def outcome_rows(raw):
    """Retain malformed/duplicate entries as issues rather than inventing statements."""
    if raw is None or raw == []:
        return [], 'missing'
    entries = raw if isinstance(raw, list) else [raw]
    rows = [{'code': label(entry.get('co_code')), 'statement': label(entry.get('description'))}
            if isinstance(entry, dict) else {'code': '', 'statement': ''} for entry in entries]
    codes = Counter(row['code'].casefold() for row in rows if row['code'])
    for row in rows:
        row['issues'] = (["missing_code"] if not row['code'] else []) + (["missing_statement"] if not row['statement'] else [])
        if row['code'] and codes[row['code'].casefold()] > 1:
            row['issues'].append('duplicate_code')
    return rows, 'incomplete' if any(row['issues'] for row in rows) else 'documented'


async def build(db, institute_id, programme=None, department=None, batch=None, semester=None,
                search='', status='all', page=1, page_size=25, export=False, grouped=False, review="all"):
    if review not in ('all', 'overdue', 'due_soon', 'up_to_date', 'unscheduled'):
        raise HTTPException(400, 'Invalid review filter')
    if status not in STATUSES:

        raise HTTPException(400, 'Invalid documentation status')
    if page < 1 or page_size < 1 or page_size > 100:
        raise HTTPException(400, 'Invalid pagination')
    institute = await db['instituteDetails'].find_one({'_id': institute_id})
    if not institute or institute_type_of(institute) != 'college':
        raise HTTPException(403, 'This report is available for colleges only')
    scope = {key: oid(value, key) for key, value in
             [('programme', programme), ('department', department), ('batch', batch)]}
    if semester is not None and (type(semester) is not int or not 1 <= semester <= 20):
        raise HTTPException(400, 'Invalid semester')
    async def catalogue(collection, fields):
        return await db[collection].find({'institute_id': institute_id,
            'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}}, fields).to_list(None)
    programmes, departments, batches = await asyncio.gather(
        catalogue('programmeDetails', {'programme_name': 1}),
        catalogue('departmentDetails', {'department_name': 1, 'programme_id': 1}),
        catalogue('batchDetails', {'batch_name': 1, 'programme_id': 1, 'department_id': 1}))
    lookup = {key: {row['_id']: row for row in rows} for key, rows in
              [('programme', programmes), ('department', departments), ('batch', batches)]}
    for key, value in scope.items():
        if value and value not in lookup[key]:
            raise HTTPException(404, f'{key.title()} not found')
    if scope['programme']:
        for key in ('department', 'batch'):
            selected = lookup[key].get(scope[key], {})
            if selected.get('programme_id') and selected['programme_id'] != scope['programme']:
                raise HTTPException(400, f'{key.title()} does not belong to this programme')
    selected_batch = lookup['batch'].get(scope['batch'], {})
    if scope['department'] and selected_batch.get('department_id') and selected_batch['department_id'] != scope['department']:
        raise HTTPException(400, 'Batch does not belong to this department')
    query = {'institute_id': institute_id, 'is_deleted': {'$ne': True}}
    for key, value in scope.items():
        if value:
            query[f'{key}_id'] = value
    # Semester options come from courses in the academic scope, not exam results.
    subjects = await db['subjectDetails'].find(query, {'subject_name': 1, 'subject_code': 1, 'co': 1,
        'programme_id': 1, 'department_id': 1, 'batch_id': 1, 'semester': 1, 'co_register': 1}).to_list(None)
    semesters = sorted({s['semester'] for s in subjects if type(s.get('semester')) is int and 1 <= s['semester'] <= 20})
    courses, groups = [], {}
    for subject in subjects:
        if semester is not None and subject.get('semester') != semester:
            continue
        outcomes, state = outcome_rows(subject.get('co'))
        row = {'id': str(subject['_id']), 'name': label(subject.get('subject_name')),
               'code': label(subject.get('subject_code')), 'semester': subject.get('semester'),
               'status': state, 'outcomes': outcomes, 'co_count': len(outcomes)}
        for key in scope:
            ref = subject.get(f'{key}_id')
            row[key] = lookup[key].get(ref, {}).get(f'{key}_name') or ''
            row[f'{key}_id'] = str(ref) if ref else None
        from app.services.co_register_maintenance import review_state
        row['maintenance'] = subject.get('co_register') or {}
        row['review_state'] = review_state(row['maintenance'])
        courses.append(row)
        group_id = row['programme_id'] or 'unassigned'
        group = groups.setdefault(group_id, {'id': group_id, 'name': row['programme'],
                                            'documented': 0, 'incomplete': 0, 'missing': 0})
        group[state] += 1
    courses.sort(key=lambda r: (r['programme'].casefold(), r['semester'] or 0, r['name'].casefold(), r['id']))
    summary = {'total': len(courses), 'with_entries': sum(r['co_count'] > 0 for r in courses),
               'missing': sum(r['status'] == 'missing' for r in courses),
               'incomplete': sum(r['status'] == 'incomplete' for r in courses),
               'documented': sum(r['status'] == 'documented' for r in courses)}
    needle = search.strip().casefold()
    reviews = {key: sum(r['review_state'] == key for r in courses) for key in ('overdue', 'due_soon', 'up_to_date', 'unscheduled')}
    filtered = [r for r in courses if (review == 'all' or r['review_state'] == review) and (status == 'all' or r['status'] == status or (status == 'attention' and r['status'] != 'documented')) and
                (not needle or needle in ' '.join([r['name'], r['code'], r['programme'],
                 *[f"{co['code']} {co['statement']}" for co in r['outcomes']]]).casefold())]
    total = len(filtered)
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    if export and sum(max(1, r['co_count']) for r in filtered) > 20000:
        raise HTTPException(400, 'Too many outcome rows to export; choose a smaller academic scope')
    course_groups = None
    if grouped and not export:
        # Group the complete filtered scope before pagination: never split one name across pages.
        by_name = {}
        for row in filtered:
            key = (row['programme_id'], row['name'].casefold() if row['name'] else row['id'])
            group = by_name.setdefault(key, {'id': row['id'], 'name': row['name'],
                                            'programme': row['programme'], 'offerings': []})
            group['offerings'].append(row)
        groups_list = sorted(by_name.values(), key=lambda g: (g['programme'].casefold(), g['name'].casefold(), g['id']))
        group_pages = max(1, (len(groups_list) + page_size - 1) // page_size)
        group_page = min(page, group_pages)
        course_groups = {'items': groups_list[(group_page - 1) * page_size:group_page * page_size],
                         'total': len(groups_list), 'page': group_page, 'pages': group_pages, 'page_size': page_size}
    attention = [r for r in courses if r['status'] != 'documented']
    attention.sort(key=lambda r: (r['status'] != 'missing', r['name'].casefold(), r['id']))
    return {'course_groups': course_groups, 'reviews': reviews,
        'attention': {'total': len(attention), 'items': attention[:5]},
        'institute': institute_name_of(institute), 'generated_at': datetime.now(timezone.utc).isoformat(),
        'scope': {**{k: str(v) if v else None for k, v in scope.items()}, 'semester': semester},
        'scope_labels': {**{k: lookup[k].get(v, {}).get(f'{k}_name') or 'All' for k, v in scope.items()},
                         'semester': semester if semester is not None else 'All'},
        'selection': {'search': search.strip(), 'status': status, 'review': review}, 'summary': summary,
        'coverage': sorted(groups.values(), key=lambda g: (g['name'].casefold(), g['id'])),
        'filters': {'programmes': [{'id': str(p['_id']), 'name': p.get('programme_name') or ''} for p in programmes],
            'departments': [{'id': str(d['_id']), 'name': d.get('department_name') or '',
                             'programme_id': str(d['programme_id']) if d.get('programme_id') else None} for d in departments],
            'batches': [{'id': str(b['_id']), 'name': b.get('batch_name') or '',
                        'programme_id': str(b['programme_id']) if b.get('programme_id') else None,
                        'department_id': str(b['department_id']) if b.get('department_id') else None} for b in batches],
            'semesters': semesters},
        'courses': {'items': filtered if export else filtered[(page - 1) * page_size:page * page_size],
                    'total': total, 'page': page, 'pages': pages, 'page_size': page_size}, 'note': NOTE}


HEADERS = ['Programme', 'Department', 'Batch', 'Semester', 'Course code', 'Course name', 'CO code', 'Outcome statement', 'Status', 'Issues']
ISSUES = {'missing_code': 'CO code missing', 'missing_statement': 'Outcome statement missing',
          'duplicate_code': 'Duplicate CO code', 'missing_outcomes': 'No CO entries saved'}


def export_rows(report):
    for course in report['courses']['items']:
        for co in course['outcomes'] or [{'code': '', 'statement': '', 'issues': ['missing_outcomes']}]:
            yield [course['programme'], course['department'], course['batch'], course['semester'],
                   course['code'], course['name'], co['code'], co['statement'], course['status'].title(),
                   ', '.join(ISSUES[issue] for issue in co['issues'])]


def workbook(report):
    book = Workbook()
    sheet = book.active
    sheet.title = 'Course Outcome Register'
    sheet.append(HEADERS)
    for row in export_rows(report):
        sheet.append(row)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = 's'  # Stored statements cannot become spreadsheet formulas.
            cell.alignment = Alignment(vertical='top', wrap_text=True)
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for col in 'ABCDEFGHIJ':
        sheet.column_dimensions[col].width = 70 if col == 'H' else 24
    maintenance = book.create_sheet('CO maintenance')
    maintenance.append(['Course ID', 'Course', 'Batch', 'Semester', 'Owner faculty ID', 'Last review', 'Review due', 'Review status', 'CO', 'Bloom level', 'Topic', 'Unit'])
    for course in report['courses']['items']:
        saved = course.get('maintenance') or {}
        for item in saved.get('metadata') or [{}]:
            maintenance.append([course['id'], course['name'], course['batch'], course['semester'], saved.get('owner_id'),
                saved.get('reviewed_on'), saved.get('review_due'), course.get('review_state'), item.get('code'), item.get('bloom'), item.get('topic'), item.get('unit')])
            for cell in maintenance[maintenance.max_row]:
                if isinstance(cell.value, str): cell.data_type = 's'
    maintenance.freeze_panes = 'A2'
    info = book.create_sheet('Report info')
    for key, value in [('Institute', report['institute']), ('Generated UTC', report['generated_at']),
                       *report['scope_labels'].items(), *report['selection'].items(), ('Notes', NOTE)]:
        info.append([key, value])
        for cell in info[info.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = 's'
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def pdf_html(report):
    e = lambda value: html.escape(str(value if value is not None and value != '' else '-'))
    rows = ''.join('<tr>' + ''.join(f'<td>{e(v)}</td>' for v in row) + '</tr>' for row in export_rows(report))
    scope = ' · '.join(f'{key.title()}: {value}' for key, value in report['scope_labels'].items())
    return ('<!doctype html><html><head><meta charset="utf-8"><style>'
        '@page{size:A4 landscape}body{font:11px Arial;color:#20364a}h1{font-size:22px}'
        'table{border-collapse:collapse;width:100%;table-layout:fixed}thead{display:table-header-group}'
        'th,td{border:1px solid #d9e0e7;padding:6px;text-align:left;vertical-align:top;overflow-wrap:anywhere}'
        'th{background:#f1f5f9}td:nth-child(8),th:nth-child(8){width:24%}</style></head><body>'
        f'<h1>Course Outcome Register</h1><p>{e(report["institute"])} · {e(report["generated_at"][:16].replace("T", " "))} UTC</p>'
        f'<p>{e(scope)} · Search: {e(report["selection"]["search"])} · '
        f'Status: {e(report["selection"]["status"])} · Matching courses: {report["courses"]["total"]}</p>'
        '<p>' + e(NOTE) + '</p><table><thead><tr>' + ''.join(f'<th>{h}</th>' for h in HEADERS) +
        '</tr></thead><tbody>' + (rows or '<tr><td colspan="10">No matching courses.</td></tr>') + '</tbody></table></body></html>')
