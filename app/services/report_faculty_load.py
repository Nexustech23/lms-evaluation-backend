"""Recorded allocations and periods only; never infers delivered hours or overload."""
import asyncio
import html
import io
from collections import defaultdict
from decimal import Decimal

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from app.models.user import FACULTY

from app.services import report_credit_distribution as catalogue
from app.services.report_co_register import label, oid

NOTE = ('This report sums saved course allocations in the selected academic scope. Each course offering is counted once. '
        'Different batches/semesters are separate offerings. Credits are not converted to hours. Teaching periods are '
        'reported in their stored unit: duration, weekly/annual basis, delivered hours and workload limits are not inferred. '
        'Missing/invalid values are excluded; recorded zeroes remain included. Unassigned or unresolved links are not '
        'credited to a guessed faculty member. Search, faculty and allocation status filter the detail tables/downloads; '
        'cards/charts retain the academic scope. Inactive profiles can appear in historical allocations.')


def ref(value):
    return str(value).lower() if value is not None else ''


def metric(rows, field):
    values = [r[f'_{field}'] for r in rows if r[f'_{field}'] is not None]
    return catalogue.number(sum(values, Decimal(0))) if values else None


def summary(rows):
    assigned = [r for r in rows if r['allocation'] == 'assigned']
    return {'courses': len(rows), 'assigned': len(assigned), 'faculty': len({r['faculty_id'] for r in assigned}),
            'unassigned': sum(r['allocation'] == 'unassigned' for r in rows),
            'unresolved': sum(r['allocation'] == 'unresolved' for r in rows),
            'gaps': len(rows) - len(assigned), 'assigned_periods': metric(assigned, 'periods'),
            'assigned_credits': metric(assigned, 'credits'),
            **{f'{field}_{state}': sum(r[f'{field}_status'] == state for r in rows)
               for field in ('credits', 'periods') for state in ('missing', 'invalid', 'zero')}}


def faculty_totals(rows, roster):
    groups = defaultdict(list)
    for row in rows:
        if row['allocation'] == 'assigned':
            groups[row['faculty_id']].append(row)
    return sorted([{**roster[key], 'courses': len(members), 'credits': metric(members, 'credits'),
        'periods': metric(members, 'periods'),
        **{f'{field}_{state}': sum(r[f'{field}_status'] == state for r in members)
           for field in ('credits', 'periods') for state in ('missing', 'invalid', 'zero')}}
        for key, members in groups.items()], key=lambda r: (r['name'].casefold(), r['employee_code'].casefold(), r['id']))


async def build(db, institute_id, programme=None, department=None, batch=None, semester=None,
                faculty=None, search='', status='all', page=1, page_size=25, export=False):
    if status not in ('all', 'assigned', 'unassigned', 'unresolved') or page < 1 or not 1 <= page_size <= 100:
        raise HTTPException(400, 'Invalid allocation status or pagination')
    base = await catalogue.build(db, institute_id, programme, department, batch, semester, export=True)
    courses = base['courses']['items']
    ids = [ObjectId(c['id']) for c in courses]
    details, staff = await asyncio.gather(
        db['subjectDetails'].find({'institute_id': institute_id, '_id': {'$in': ids}},
            {'faculty_id': 1, 'credits': 1, 'teaching_periods': 1}).to_list(None),
        db['facultyDetails'].find({'institute_id': institute_id, 'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}},
            {'user_id': 1, 'employee_code': 1, 'designation': 1, 'is_active': 1}).to_list(None))
    details = {str(d['_id']): d for d in details}
    user_ids = []
    for f in staff:
        uid = f.get('user_id')
        if uid is not None:
            user_ids.append(uid)
            if ObjectId.is_valid(str(uid)):
                user_ids.extend([ObjectId(str(uid)), str(uid)])
    users = await db['users'].find({'_id': {'$in': user_ids}},
        {'fullName': 1, 'full_name': 1, 'name': 1, 'role': 1, 'is_active': 1, 'institute_id': 1}).to_list(None) if user_ids else []
    users = {ref(u['_id']): u for u in users}
    aliases, roster = defaultdict(set), {}
    for f in staff:
        key = str(f['_id'])
        user = users.get(ref(f.get('user_id')), {})
        # A corrupt cross-institute user reference must not disclose that user's name.
        if user.get('institute_id') is not None and ref(user['institute_id']) != ref(institute_id):
            user = {}
        if user.get('role') is not None and user['role'] != FACULTY:
            user = {}
        name = label(user.get('fullName') or user.get('full_name') or user.get('name'))
        roster[key] = {'id': key, 'name': name, 'employee_code': label(f.get('employee_code')),
                       'designation': label(f.get('designation')), 'name_missing': not bool(name),
                       'inactive': f.get('is_active') is False or user.get('is_active') is False}
        aliases[ref(f['_id'])].add(key)
        if f.get('user_id') is not None:
            aliases[ref(f['user_id'])].add(key)
    faculty_id = oid(faculty, 'faculty')
    if faculty_id and str(faculty_id) not in roster:
        raise HTTPException(404, 'Faculty not found')
    rows = []
    for course in courses:
        source = details.get(course['id'], {})
        raw = source.get('faculty_id')
        candidates = aliases.get(ref(raw), set())
        allocation = 'unassigned' if raw is None or raw == '' else 'assigned' if len(candidates) == 1 else 'unresolved'
        selected = next(iter(candidates)) if allocation == 'assigned' else None
        profile = roster.get(selected, {})
        credits, cstate = catalogue.credit_value(source.get('credits'))
        periods, pstate = catalogue.credit_value(source.get('teaching_periods'))
        rows.append({**{k: course[k] for k in ('id', 'name', 'code', 'programme', 'programme_id', 'department', 'batch', 'semester')},
            'faculty_id': selected, 'faculty_name': profile.get('name', ''), 'employee_code': profile.get('employee_code', ''),
            'inactive': profile.get('inactive', False), 'name_missing': profile.get('name_missing', False),
            'allocation': allocation, '_credits': credits, '_periods': periods,
            'credits': catalogue.number(credits), 'periods': catalogue.number(periods),
            'credits_status': cstate, 'periods_status': pstate})
    needle = search.strip().casefold()
    matches = [r for r in rows if (not faculty_id or r['faculty_id'] == str(faculty_id)) and
        (status == 'all' or r['allocation'] == status) and (not needle or needle in ' '.join(
            r[k] for k in ('name', 'code', 'programme', 'department', 'batch', 'faculty_name', 'employee_code')).casefold())]
    groups = defaultdict(list)
    for row in rows:
        groups[row['programme_id']].append(row)
    coverage = [{'id': key or 'unassigned', 'name': members[0]['programme'],
        **{state: sum(r['allocation'] == state for r in members) for state in ('assigned', 'unassigned', 'unresolved')}}
        for key, members in groups.items()]
    count = len(matches)
    pages = max(1, (count + page_size - 1) // page_size)
    page = min(page, pages)
    return {**{k: base[k] for k in ('institute', 'generated_at', 'scope', 'scope_labels')},
        'selection': {'faculty': str(faculty_id) if faculty_id else None,
                      'faculty_name': (roster.get(str(faculty_id), {}).get('name') or roster.get(str(faculty_id), {}).get('employee_code') or 'Name not recorded') if faculty_id else '',
                      'search': search.strip(), 'status': status},
        'filters': {**base['filters'], 'faculty': sorted(roster.values(), key=lambda r: (r['name'].casefold(), r['id']))},
        'summary': summary(rows), 'matching_summary': summary(matches), 'coverage': coverage,
        'faculty_load': faculty_totals(rows, roster), 'matching_faculty': faculty_totals(matches, roster),
        'courses': {'items': [{k: v for k, v in r.items() if k not in ('_credits', '_periods')}
                            for r in (matches if export else matches[(page - 1) * page_size:page * page_size])],
                    'total': count, 'page': page, 'pages': pages}, 'note': NOTE}


HEADERS = ['Programme', 'Department', 'Batch', 'Semester', 'Course code', 'Course name', 'Faculty', 'Employee code',
           'Allocation status', 'Credits', 'Recorded teaching periods', 'Credit status', 'Period status', 'Inactive profile']


def export_rows(report):
    for r in report['courses']['items']:
        name = r['faculty_name'] or ('Name not recorded' if r['allocation'] == 'assigned' else '')
        yield [r['programme'], r['department'], r['batch'], r['semester'], r['code'], r['name'], name, r['employee_code'],
               r['allocation'], r['credits'], r['periods'], r['credits_status'], r['periods_status'], 'Yes' if r['inactive'] else '']


def workbook(report):
    book = Workbook()
    courses = book.active
    courses.title = 'Matching allocations'
    courses.append(HEADERS)
    for row in export_rows(report):
        courses.append(row)
    for title, rows in [('Scope faculty load', report['faculty_load']), ('Matching faculty load', report['matching_faculty'])]:
        sheet = book.create_sheet(title)
        sheet.append(['Faculty', 'Employee code', 'Designation', 'Courses', 'Credits', 'Recorded periods', 'Inactive profile',
                      'Missing period values', 'Invalid period values', 'Zero period values'])
        for r in rows:
            sheet.append([r['name'] or 'Name not recorded', r['employee_code'], r['designation'], r['courses'], r['credits'], r['periods'],
                          'Yes' if r['inactive'] else '', r['periods_missing'], r['periods_invalid'], r['periods_zero']])
    info = book.create_sheet('Report info')
    for k, v in [('Institute', report['institute']), ('Generated UTC', report['generated_at']), *report['scope_labels'].items(),
                 ('Selected faculty', report['selection']['faculty_name']), ('Search', report['selection']['search']),
                 ('Allocation status', report['selection']['status']), ('Method', NOTE)]:
        info.append([k, v])
    for label, totals in [('Academic scope', report['summary']), ('Matching allocations', report['matching_summary'])]:
        for key in ('courses', 'assigned', 'faculty', 'unassigned', 'unresolved', 'assigned_periods', 'assigned_credits'):
            info.append([f'{label} — {key.replace("_", " ")}', totals[key]])
    for sheet in book:
        sheet.freeze_panes = 'A2'
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for column in sheet.columns:
            sheet.column_dimensions[column[0].column_letter].width = 25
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
    scope = ' · '.join(f'{k.title()}: {v}' for k, v in {**report['scope_labels'],
        'faculty': report['selection']['faculty_name'] or 'All', 'search': report['selection']['search'], 'status': report['selection']['status']}.items())
    details = []
    for r in report['courses']['items']:
        staff = r['faculty_name'] or ('Name not recorded' if r['allocation'] == 'assigned' else '')
        if r['employee_code']:
            staff += '\n' + r['employee_code']
        if r['inactive']:
            staff += '\nInactive profile'
        notes = [f'{field.title()}: {r[field + "_status"]}' for field in ('credits', 'periods')
                 if r[field + '_status'] != 'positive']
        details.append([f'{r["code"]}\n{r["name"]}', f'{r["programme"]}\n{r["department"]}',
            f'{r["batch"]}\nSemester {r["semester"] if r["semester"] is not None else "-"}',
            staff, r['allocation'], r['credits'], r['periods'], '\n'.join(notes)])
    return ('<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}body{font:10px Arial;color:#20364a}'
        'table{width:100%;border-collapse:collapse;margin:10px 0 14px}th,td{border:1px solid #d9e0e7;padding:5px;text-align:left;'
        'vertical-align:top;white-space:pre-line;overflow-wrap:break-word}th{background:#f1f5f9}thead{display:table-header-group}h2{font-size:15px;margin:14px 0 8px}'
        '</style></head><body><h1>Faculty Teaching Load</h1>'
        f'<p>{e(report["institute"])} · {e(report["generated_at"][:16].replace("T", " "))} UTC</p><p>{e(scope)}</p><p>{e(NOTE)}</p>'
        + '<h2>Scope and matching totals</h2>' + table(['Scope', 'Courses', 'Assigned', 'Faculty', 'Allocation gaps', 'Periods on assigned courses'],
            [[name, r['courses'], r['assigned'], r['faculty'], r['gaps'], r['assigned_periods']]
             for name, r in [('Academic scope', report['summary']), ('Matching allocations', report['matching_summary'])]])
        + '<h2>Faculty load — matching allocations</h2>' + table(['Faculty', 'Employee code', 'Courses', 'Credits', 'Recorded periods'],
            [[r['name'] or 'Name not recorded', r['employee_code'], r['courses'], r['credits'], r['periods']] for r in report['matching_faculty']])
        + '<h2>Matching course allocations</h2>' + table(['Course', 'Programme / department', 'Batch / semester',
            'Faculty / employee', 'Allocation', 'Credits', 'Recorded periods', 'Data notes'], details) + '</body></html>')
