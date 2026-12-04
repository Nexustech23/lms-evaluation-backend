"""Recorded allocations and periods only; never infers delivered hours or overload."""
import asyncio
import io
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from app.models.user import FACULTY

from app.services import report_credit_distribution as catalogue
from app.services.report_co_register import label, oid
from app.services.report_faculty_load_pdf import pdf_html  # noqa: F401  (used by the router)

NOTE = ('This report sums saved course allocations in the selected academic scope. Each course offering is counted once. '
        'Different batches/semesters are separate offerings. Credits are not converted to hours. Teaching periods are '
        'reported in their stored unit: duration, weekly/annual basis, delivered hours and workload limits are not inferred. '
        'Missing/invalid values are excluded; recorded zeroes remain included. Unassigned or unresolved links are not '
        'credited to a guessed faculty member. Search, faculty and allocation status filter the detail tables/downloads; '
        'cards/charts retain the academic scope. '
        'The current semester is worked out from the batch start year (saved, or written in the batch name), with two semesters '
        'a year from July; batches whose year is not known are left out and counted. Inactive profiles can appear in historical allocations.')


SESSIONS = ('current', 'all')
STATUSES = ('all', 'assigned', 'unassigned', 'unresolved', 'gaps')
SESSION_START_MONTH = 7  # the college year starts in July and has two semesters
YEARS_IN_NAME = re.compile(r'(?<!\d)((?:19|20)\d{2})\s*[-\u2013/]\s*(?:(?:19|20)\d{2}|\d{2})(?!\d)')


def start_year_of(batch):
    """The saved start year, else the year written in the batch name, else None (never guessed)."""
    saved = batch.get('start_year')
    if type(saved) is int and 1900 <= saved <= 2100:
        return saved
    found = YEARS_IN_NAME.search(label(batch.get('batch_name')))
    return int(found.group(1)) if found else None


def current_semester(batch, duration_years, today, programme_semesters=None):
    """(semester, state): state is running, not_started, finished or unknown."""
    start = start_year_of(batch)
    # The programme's count wins: a batch may hold only the semesters created so far.
    total = next((n for n in (programme_semesters, batch.get('total_semesters')) if type(n) is int and n > 0), None)
    if type(duration_years) is int and duration_years > 0:
        if total and total != 2 * duration_years:
            return None, 'unknown'  # not two semesters a year, so the rule below does not apply
        total = total or 2 * duration_years
    if start is None:
        return None, 'unknown'
    value = 2 * (today.year - start) + (1 if today.month >= SESSION_START_MONTH else 0)
    if value < 1:
        return None, 'not_started'
    if total and value > total:
        return None, 'finished'
    return value, 'running'


def ref(value):
    return str(value).lower() if value is not None else ''


def metric(rows, field):
    values = [r[f'_{field}'] for r in rows if r[f'_{field}'] is not None]
    return catalogue.number(sum(values, Decimal(0))) if values else None


def average(assigned):
    """Average periods of the teachers who have at least one usable period value."""
    usable = [r for r in assigned if r['_periods'] is not None]
    people = {r['faculty_id'] for r in usable}
    return round(float(sum((r['_periods'] for r in usable), Decimal(0)) / len(people)), 1) if people else None


def subject_key(row):
    return (row['programme_id'], row['name'].casefold() or row['id'])


def by_semester(members):
    groups = defaultdict(list)
    for row in members:
        groups[row['semester']].append(row)
    return [{'semester': key, 'courses': len(rows), 'periods': metric(rows, 'periods')}
            for key, rows in sorted(groups.items(), key=lambda item: item[0] or 99)]


def summary(rows):
    assigned = [r for r in rows if r['allocation'] == 'assigned']
    return {'courses': len(rows), 'assigned': len(assigned), 'faculty': len({r['faculty_id'] for r in assigned}),
            'unassigned': sum(r['allocation'] == 'unassigned' for r in rows),
            'unresolved': sum(r['allocation'] == 'unresolved' for r in rows),
            'gaps': len(rows) - len(assigned), 'average_periods': average(assigned), 'assigned_periods': metric(assigned, 'periods'),
            'assigned_credits': metric(assigned, 'credits'),
            **{f'{field}_{state}': sum(r[f'{field}_status'] == state for r in rows)
               for field in ('credits', 'periods') for state in ('missing', 'invalid', 'zero')}}


def faculty_totals(rows, roster):
    groups = defaultdict(list)
    for row in rows:
        if row['allocation'] == 'assigned':
            groups[row['faculty_id']].append(row)
    return sorted([{**roster[key], 'courses': len(members), 'subjects': len({subject_key(r) for r in members}),
        'departments': sorted({r['department'] for r in members if r['department']}, key=str.casefold),
        'semesters': by_semester(members), 'credits': metric(members, 'credits'),
        'periods': metric(members, 'periods'),
        **{f'{field}_{state}': sum(r[f'{field}_status'] == state for r in members)
           for field in ('credits', 'periods') for state in ('missing', 'invalid', 'zero')}}
        for key, members in groups.items()], key=lambda r: (r['name'].casefold(), r['employee_code'].casefold(), r['id']))


async def build(db, institute_id, programme=None, department=None, batch=None, semester=None,
                faculty=None, search='', status='all', page=1, page_size=25, export=False, session='all', today=None):
    if status not in STATUSES or session not in SESSIONS or page < 1 or not 1 <= page_size <= 100:
        raise HTTPException(400, 'Invalid allocation status or pagination')
    base = await catalogue.build(db, institute_id, programme, department, batch, semester, export=True)
    courses = base['courses']['items']
    ids = [ObjectId(c['id']) for c in courses]
    today = today or datetime.now(timezone(timedelta(hours=5, minutes=30))).date()  # India
    details, staff, batches, programmes, links = await asyncio.gather(
        db['subjectDetails'].find({'institute_id': institute_id, '_id': {'$in': ids}},
            {'faculty_id': 1, 'credits': 1, 'teaching_periods': 1}).to_list(None),
        db['facultyDetails'].find({'institute_id': institute_id, 'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}},
            {'user_id': 1, 'employee_code': 1, 'designation': 1, 'is_active': 1}).to_list(None),
        db['batchDetails'].find({'institute_id': institute_id},
            {'batch_name': 1, 'start_year': 1, 'total_semesters': 1, 'programme_id': 1}).to_list(None),
        db['programmeDetails'].find({'institute_id': institute_id}, {'duration_years': 1, 'total_semesters': 1}).to_list(None),
        # The whole college, not only this scope: a teacher busy in another department is not free.
        db['subjectDetails'].find({'institute_id': institute_id, 'is_deleted': {'$ne': True}, 'faculty_id': {'$nin': [None, '']}},
            {'faculty_id': 1, 'batch_id': 1, 'semester': 1}).to_list(None))
    length = {p['_id']: (p.get('duration_years'), p.get('total_semesters')) for p in programmes}
    running = {}
    for b in batches:
        duration, semesters = length.get(b.get('programme_id'), (None, None))
        running[str(b['_id'])] = current_semester(b, duration, today, semesters)

    def in_session(batch_id, semester_no):
        """True, False, or None when the batch's current semester is not known."""
        value, state = running.get(str(batch_id), (None, 'unknown'))
        return None if state == 'unknown' else state == 'running' and value == semester_no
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
        rows.append({**{k: course[k] for k in ('id', 'name', 'code', 'programme', 'programme_id', 'department', 'department_id', 'batch', 'batch_id', 'semester')},
            'faculty_id': selected, 'faculty_name': profile.get('name', ''), 'employee_code': profile.get('employee_code', ''),
            'inactive': profile.get('inactive', False), 'name_missing': profile.get('name_missing', False),
            'allocation': allocation, '_credits': credits, '_periods': periods,
            'credits': catalogue.number(credits), 'periods': catalogue.number(periods),
            'credits_status': cstate, 'periods_status': pstate})
    states = [(in_session(c['batch_id'], c['semester']), c) for c in courses]
    if session == 'current':
        keep = {c['id'] for state, c in states if state}
        rows = [r for r in rows if r['id'] in keep]
    busy = set()
    for link in links:
        if session == 'all' or in_session(link.get('batch_id'), link.get('semester')) is not False:
            busy |= aliases.get(ref(link['faculty_id']), set())
    free = sorted([f for key, f in roster.items() if key not in busy and not f['inactive']],
                  key=lambda r: (r['name'].casefold(), r['id']))
    shown_batches = {c['batch_id'] for _, c in states}
    unknown = {c['batch_id'] for state, c in states if state is None}
    needle = search.strip().casefold()
    matches = [r for r in rows if (not faculty_id or r['faculty_id'] == str(faculty_id)) and
        (status == 'all' or r['allocation'] == status or status == 'gaps' and r['allocation'] != 'assigned') and (not needle or needle in ' '.join(
            r[k] for k in ('name', 'code', 'programme', 'department', 'batch', 'faculty_name', 'employee_code')).casefold())]
    groups = defaultdict(list)
    for row in rows:
        groups[row['programme_id']].append(row)
    coverage = [{'id': key or 'unassigned', 'name': members[0]['programme'],
        **{state: sum(r['allocation'] == state for r in members) for state in ('assigned', 'unassigned', 'unresolved')}}
        for key, members in groups.items()]
    groups = defaultdict(list)
    for row in rows:
        groups[row['department_id']].append(row)
    departments = sorted([{'id': key or 'unassigned', 'name': members[0]['department'], 'programme': members[0]['programme'],
        **{state: sum(r['allocation'] == state for r in members) for state in ('assigned', 'unassigned', 'unresolved')}}
        for key, members in groups.items()], key=lambda g: (-(g['unassigned'] + g['unresolved']), g['name'].casefold(), g['id']))
    count = len(matches)
    pages = max(1, (count + page_size - 1) // page_size)
    page = min(page, pages)
    return {**{k: base[k] for k in ('institute', 'generated_at', 'scope', 'scope_labels')},
        'session': {'mode': session, 'date': today.isoformat(), 'unknown_batches': len(unknown),
                    'unknown_courses': sum(state is None for state, _ in states),
                    'batches': sorted([{'id': str(b['_id']), 'name': label(b.get('batch_name')), 'semester': running[str(b['_id'])][0],
                                        'state': running[str(b['_id'])][1]} for b in batches if str(b['_id']) in shown_batches],
                                      key=lambda b: (b['name'].casefold(), b['id']))},
        'free_faculty': free, 'department_coverage': departments,
        'selection': {'faculty': str(faculty_id) if faculty_id else None,
                      'faculty_name': (roster.get(str(faculty_id), {}).get('name') or roster.get(str(faculty_id), {}).get('employee_code') or 'Name not recorded') if faculty_id else '',
                      'search': search.strip(), 'status': status},
        'filters': {**base['filters'], 'faculty': sorted(roster.values(), key=lambda r: (r['name'].casefold(), r['id']))},
        'summary': {**summary(rows), 'free': len(free)}, 'matching_summary': summary(matches), 'coverage': coverage,
        'faculty_load': faculty_totals(rows, roster), 'matching_faculty': faculty_totals(matches, roster),
        'courses': {'items': [{k: v for k, v in r.items() if k not in ('_credits', '_periods')}
                            for r in (matches if export else matches[(page - 1) * page_size:page * page_size])],
                    'total': count, 'page': page, 'pages': pages}, 'note': NOTE}


def session_label(report):
    return f"Current semester on {report['session']['date']}" if report['session']['mode'] == 'current' else 'All sessions'


def left_out(report):
    return report['session']['unknown_courses'] if report['session']['mode'] == 'current' else 0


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
                      'Missing period values', 'Invalid period values', 'Zero period values', 'Different subjects', 'Departments of courses'])
        for r in rows:
            sheet.append([r['name'] or 'Name not recorded', r['employee_code'], r['designation'], r['courses'], r['credits'], r['periods'],
                          'Yes' if r['inactive'] else '', r['periods_missing'], r['periods_invalid'], r['periods_zero'],
                          r['subjects'], ', '.join(r['departments'])])
    sheet = book.create_sheet('Teachers without courses')
    sheet.append(['Faculty', 'Employee code', 'Designation'])
    for r in report['free_faculty']:
        sheet.append([r['name'] or 'Name not recorded', r['employee_code'], r['designation']])
    info = book.create_sheet('Report info')
    for k, v in [('Institute', report['institute']), ('Generated UTC', report['generated_at']), *report['scope_labels'].items(),
                 ('Session', session_label(report)), ('Courses left out: current semester not known', left_out(report)),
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
