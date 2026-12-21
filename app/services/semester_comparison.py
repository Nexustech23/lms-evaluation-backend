"""Batch-bound semester comparison from final transcripts. No grading or source edits."""
import asyncio
import hashlib
import html
import io
import json
import math
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from app.services import report_store, report_outbox
from app.services.graduation_success import metadata, ACTIVE, oid
from app.services.report_credit_distribution import credit_value
from app.services.report_course_pass import norm, PASS_GRADES
from app.services.reports_overview import FAIL_GRADES, GRADE_ORDER
from app.services.reports_privacy import SMALL_GROUP
from app.services.result_revision import transaction

KIND = 'semester-comparison'
RULES = 'semester-comparison-v2'
LIMIT = 20000
METHOD = ('Semester pass % = students passing every enrolled credit-bearing course / students with complete, '
          'valid semester results × 100. Expected courses come from saved student-course enrolments, not all electives '
          'in a curriculum. Missing enrolments, unknown grades, stale results, duplicate transcripts and unmatched '
          'subjects prevent a complete result. Duplicate records are not silently merged or selected by date. '
          'SGPA is the saved finite 0–10 semester GPA (sgpa, or legacy tgpa); CGPA is never substituted. '
          'The mean uses complete results with valid SGPA and shows its own denominator. Grade mix counts course '
          'grades from complete results, not students. Current roster coverage is not an official historical intake. '
          'Same-student comparison intersects complete-result students across the semesters with complete results '
          'in the chosen range; its SGPA trend uses a fixed subset with valid GPA in every compared semester. '
          'Entirely missing semesters remain gaps. It describes this subset, not cohort-wide '
          'improvement. Groups under 10 hide academic counts, percentages, grades and means. Named admin evidence '
          'is separately access-logged. Failed subjects in an old semester are historical failures, not verified '
          'outstanding backlogs. This is a working report, not an issued transcript.')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def number(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def semester(value):
    return value if type(value) is int and 1 <= value <= 20 else None


def synthetic(record):
    return isinstance(record.get('demo_seed'), dict) and record['demo_seed'].get('synthetic') is True


async def scope(db, institute, programme=None, department=None, batch=None):
    values = {k: str(oid(v)) if v else None for k, v in
              [('programme', programme), ('department', department), ('batch', batch)]}
    rows, filters = await metadata(db, institute, **values)
    if values['programme'] and values['department']:
        dep = next(d for d in filters['departments'] if d['id'] == values['department'])
        if dep['programme_id'] != values['programme']:
            raise HTTPException(400, 'Department does not belong to this programme')
    if not values['batch']:
        if not rows:
            return values, filters, None
        if len(rows) > 1:
            # Open on the newest batch instead of an empty page.
            years = {str(b['_id']): (b.get('start_year') if type(b.get('start_year')) is int else -1)
                     for b in await db['batchDetails'].find({'_id': {'$in': [oid(r['id']) for r in rows]}}, {'start_year': 1}).to_list(None)}
            rows = sorted(rows, key=lambda r: (years.get(r['id'], -1), r['name']), reverse=True)
        values['batch'] = rows[0]['id']
    chosen = next((r for r in rows if r['id'] == values['batch']), None)
    if not chosen:
        raise HTTPException(404, 'Batch is not available in this selection')
    return values, filters, chosen


async def inputs(db, institute, chosen):
    bid, pid = oid(chosen['id']), oid(chosen['programme_id'])
    subjects, students, records, programme = await asyncio.gather(
        db['subjectDetails'].find({'institute_id': institute, 'batch_id': {'$in': [bid, str(bid)]},
            'programme_id': {'$in': [pid, str(pid)]}, **ACTIVE}, {'subject_name': 1, 'subject_code': 1,
            'semester': 1, 'credits': 1}).to_list(2001),
        db['studentDetails'].find({'institute_id': institute, 'programme_id': {'$in': [pid, str(pid)]}, **ACTIVE},
            {'name': 1, 'enrollment_no': 1, 'roll_no': 1, 'user_id': 1, 'batch_id': 1}).to_list(5001),
        db['academic_transcripts'].find({'institute_id': institute, 'batch_id': {'$in': [bid, str(bid)]}, **ACTIVE},
            {'student_id': 1, 'semester_no': 1, 'subjects': 1, 'sgpa': 1, 'tgpa': 1, 'cgpa': 1,
             'is_stale': 1, 'demo_seed': 1, 'updated_at': 1, 'created_at': 1}).to_list(LIMIT + 1),
        db['programmeDetails'].find_one({'_id': pid, 'institute_id': institute, **ACTIVE}, {'total_semesters': 1}))
    if len(subjects) > 2000 or len(students) > 5000 or len(records) > LIMIT:
        raise HTTPException(400, 'Batch exceeds the semester report size limit')
    ids = [s['_id'] for s in subjects]
    relations = await db['StudentSubjectRelationModel'].find({'subject_id': {'$in': ids + list(map(str, ids))}, **ACTIVE},
        {'student_id': 1, 'subject_id': 1}).to_list(100001)
    if len(relations) > 100000 or sum(len(r['subjects']) for r in records if isinstance(r.get('subjects'), list)) > 200000:
        raise HTTPException(400, 'Batch evidence exceeds the semester report size limit')
    enrolled = {str(r.get('student_id')) for r in relations}
    roster = [s for s in students if str(s.get('batch_id')) == str(bid)
              or not s.get('batch_id') and str(s['_id']) in enrolled]
    user_ids = [s['user_id'] for s in roster if s.get('user_id') and not s.get('name')]
    users = {str(u['_id']): u for u in await db['users'].find({'_id': {'$in': user_ids}, **ACTIVE},
        {'name': 1, 'fullName': 1, 'full_name': 1}).to_list(5001)} if user_ids else {}
    for s in roster:
        u = users.get(str(s.get('user_id')), {})
        s['name'] = s.get('name') or u.get('fullName') or u.get('full_name') or u.get('name') or 'Name not recorded'
    return subjects, roster, records, relations, programme or {}


def compose(chosen, subjects, roster, records, relations, programme):
    courses = {str(s['_id']): s for s in subjects}
    aliases, student_aliases = defaultdict(set), defaultdict(set)
    for cid, c in courses.items():
        for field in ('subject_name', 'subject_code'):
            if norm(c.get(field)):
                aliases[(semester(c.get('semester')), field, norm(c[field]))].add(cid)
    profiles = {str(s['_id']): s for s in roster}
    for sid, s in profiles.items():
        for v in (sid, s.get('user_id'), s.get('enrollment_no'), s.get('roll_no')):
            if norm(v):
                student_aliases[norm(v)].add(sid)
    expected = defaultdict(set)
    for relation in relations:
        sid, cid = str(relation.get('student_id')), str(relation.get('subject_id'))
        if sid in profiles and cid in courses:
            sem = semester(courses[cid].get('semester'))
            credit, state = credit_value(courses[cid].get('credits'))
            if sem and state != 'zero':
                expected[(sid, sem)].add(cid)
    grouped, audit = defaultdict(list), Counter()
    for r in records:
        sem = semester(r.get('semester_no'))
        matches = student_aliases[norm(r.get('student_id'))]
        if not sem:
            audit['invalid_semester_records'] += 1
        elif len(matches) != 1:
            audit['unresolved_student_records'] += 1
        else:
            grouped[(next(iter(matches)), sem)].append(r)
    all_semesters = {semester(s.get('semester')) for s in subjects} | {k[1] for k in grouped}
    total = semester(programme.get('total_semesters'))
    semesters = sorted((all_semesters - {None}) | set(range(1, (total or 0) + 1)))
    students = []
    for sid, profile in profiles.items():
        history = []
        for sem in semesters:
            docs = grouped.get((sid, sem), [])
            required = expected.get((sid, sem), set())
            issues, details = [], []
            if len(docs) > 1:
                issues.append('Duplicate semester transcripts; review before inclusion.')
                audit['duplicate_student_semesters'] += 1
            if any(d.get('is_stale') for d in docs):
                issues.append('Saved result is stale.')
                audit['stale_student_semesters'] += 1
            if not required:
                issues.append('Credit-bearing enrolments are not recorded for this student and semester.')
            if any(credit_value(courses[c].get('credits'))[1] in ('invalid', 'missing') for c in required):
                issues.append('An enrolled course has missing or invalid credits.')
            entries = defaultdict(list)
            for doc in docs:
                raw = doc.get('subjects')
                if not isinstance(raw, list):
                    issues.append('Subject result list is invalid.')
                    continue
                for entry in raw:
                    if not isinstance(entry, dict):
                        issues.append('A subject result is invalid.')
                        continue
                    if entry.get('subject_id'):
                        cid = str(entry['subject_id'])
                        matches = {cid} if cid in courses and courses[cid].get('semester') == sem else set()
                    else:
                        field = 'subject_code' if entry.get('subject_code') else 'subject_name'
                        matches = aliases[(sem, field, norm(entry.get('subject_code') if field == 'subject_code' else entry.get('subject')))]
                    if len(matches) != 1:
                        issues.append('A subject result cannot be matched uniquely to this batch and semester.')
                        continue
                    entries[next(iter(matches))].append(entry)
            for cid in sorted(required | set(entries)):
                c, matched = courses[cid], entries.get(cid, [])
                grade = str(matched[0].get('grade') or '').strip().upper() if len(matched) == 1 else ''
                valid = grade in PASS_GRADES or grade in FAIL_GRADES
                if cid in required and (len(matched) != 1 or not valid):
                    issues.append('An enrolled course result is missing, duplicated or has an unknown grade.')
                if len(matched) > 1:
                    issues.append('Duplicate subject results.')
                credit, state = credit_value(c.get('credits'))
                if cid not in required and state != 'zero':
                    issues.append('A credit-bearing subject result has no matching student enrolment.')
                details.append({'id': cid, 'name': c.get('subject_name') or 'Course', 'code': c.get('subject_code') or '',
                    'credits': float(credit) if credit is not None else None, 'grade': grade or None,
                    'marks': number(matched[0].get('marks')) if len(matched) == 1 else None,
                    'required': cid in required, 'classified': valid})
            doc = docs[0] if len(docs) == 1 else {}
            gpa = number(doc.get('sgpa') if doc.get('sgpa') is not None else doc.get('tgpa'))
            if gpa is not None and not 0 <= gpa <= 10:
                gpa = None
            complete = bool(docs) and not issues
            failed = sum(d['grade'] in FAIL_GRADES for d in details if d['required']) if complete else None
            status = ('passed' if failed == 0 else 'failed') if complete else 'review' if docs else 'missing'
            history.append({'semester': sem, 'status': status, 'sgpa': gpa if complete else None,
                'failed_subjects': failed, 'subjects': details, 'expected_courses': len(required),
                'record_count': len(docs), 'issues': list(dict.fromkeys(issues)),
                'gpa_missing': complete and gpa is None, 'synthetic': any(synthetic(d) for d in docs)})
        students.append({'id': sid, 'name': str(profile['name']), 'enrollment': str(profile.get('enrollment_no') or ''),
            'roll': str(profile.get('roll_no') or ''), 'history': history})
    students.sort(key=lambda s: (s['name'].casefold(), s['enrollment'], s['id']))
    return {'batch': chosen, 'semesters': semesters, '_students': students, 'audit': dict(audit),
        'synthetic': any(synthetic(r) for r in records), 'raw_records': len(records),
        'generated_at': datetime.now(timezone.utc).isoformat(), 'method': METHOD, 'rules': RULES}


async def read(db, institute, programme=None, department=None, batch=None, report_id=None, refresh=False):
    selected, filters, chosen = await scope(db, institute, programme, department, batch)
    if not chosen:
        if report_id:
            raise HTTPException(400, 'Select the batch for this saved report')
        return {'needs_selection': True, 'filters': filters, 'scope': selected}
    key = digest([str(institute), selected])
    if report_id:
        return await report_store.load(db, institute, report_id, key, KIND)
    revision = await report_outbox.revision(db, institute)
    old = await report_store.latest_id(db, institute, key, KIND)
    if old and not refresh:
        saved = await report_store.load(db, institute, old, key, KIND)
        if saved.get('rules') == RULES and saved['snapshot'].get('source_revision') == revision:
            return saved
    source, batch_doc = await asyncio.gather(inputs(db, institute, chosen),
        db['batchDetails'].find_one({'_id': oid(chosen['id'])}, {'start_year': 1}))
    report = await asyncio.to_thread(compose, chosen, *source)
    start = (batch_doc or {}).get('start_year')
    report.update(scope=selected, filters=filters, start_year=start if type(start) is int else None)
    await db['report_source_revisions'].update_one({'_id': str(institute)}, {'$setOnInsert': {'revision': 0}}, upsert=True)
    generation = await report_store.reserve(db, institute, key, selected, KIND)
    async def commit(advance, doc):
        async def publish(session):
            await report_outbox.fence(db, institute, revision, session)
            await advance(session)
        await transaction(db, publish)
    try:
        return await report_store.publish(db, institute, key, generation, report, commit=commit,
            source_revision=revision, report_type=KIND)
    except report_outbox.SourceChanged:
        raise HTTPException(409, 'Results changed during calculation. Refresh the report.')


def selection(report, start=None, end=None, basis='all'):
    if basis not in ('all', 'common') or start is not None and not semester(start) or end is not None and not semester(end):
        raise HTTPException(400, 'Invalid comparison selection')
    if start and end and start > end:
        raise HTTPException(400, 'Starting semester must not follow ending semester')
    semesters = [s for s in report['semesters'] if (not start or s >= start) and (not end or s <= end)]
    sets = {sem: {s['id'] for s in report['_students'] if any(h['semester'] == sem and h['status'] in ('passed', 'failed') for h in s['history'])} for sem in semesters}
    compared = [sem for sem in semesters if sets[sem]]
    common = set.intersection(*(sets[sem] for sem in compared)) if compared else set()
    return semesters, sets, compared, common


def semester_end(start_year, sem):
    """Last day of a semester for a batch starting in July of start_year: odd semesters end in December, even ones in June."""
    return date(start_year + (sem - 1) // 2, 12, 31) if sem % 2 else date(start_year + sem // 2, 6, 30)


def today():
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).date()


def view(report, start=None, end=None, basis='all'):
    if report.get('needs_selection'):
        return report
    start_year = report.get('start_year')
    semesters, sets, compared, common = selection(report, start, end, basis)
    common_gpa = {s['id'] for s in report['_students'] if s['id'] in common and all(
        any(h['semester'] == sem and h['sgpa'] is not None for h in s['history']) for sem in compared)}
    rows = []
    for sem in semesters:
        history = [h for s in report['_students'] for h in s['history'] if h['semester'] == sem]
        selected = [h for s in report['_students'] if basis == 'all' or s['id'] in common for h in s['history']
                    if h['semester'] == sem and h['status'] in ('passed', 'failed')]
        n = len(selected)
        gpas = [h['sgpa'] for st in report['_students'] if basis == 'all' or st['id'] in common_gpa
                for h in st['history'] if h['semester'] == sem and h['status'] in ('passed', 'failed') and h['sgpa'] is not None]
        grades = Counter(d['grade'] for h in selected for d in h['subjects'] if d['required'])
        state = 'ready' if n >= SMALL_GROUP else 'suppressed' if n else 'no_data'
        publish = state == 'ready'
        rows.append({'semester': sem, 'state': state, 'roster': len(history),
            'records_available': sum(h['record_count'] > 0 for h in history),
            'missing': sum(h['status'] == 'missing' for h in history),
            'needs_review': sum(h['status'] == 'review' for h in history),
            'complete': len(sets[sem]) if len(sets[sem]) >= SMALL_GROUP else None,
            'students': n if publish else None, 'passed': sum(h['status'] == 'passed' for h in selected) if publish else None,
            'pass_pct': round(100 * sum(h['status'] == 'passed' for h in selected) / n, 2) if publish else None,
            'students_with_failures': sum(h['status'] == 'failed' for h in selected) if publish else None,
            'failed_subjects': sum(h['failed_subjects'] for h in selected) if publish else None,
            'average_sgpa': round(sum(gpas) / len(gpas), 2) if len(gpas) >= SMALL_GROUP else None,
            'sgpa_students': len(gpas) if len(gpas) >= SMALL_GROUP else None,
            'grades': dict(grades) if publish else {}, 'grade_results': sum(grades.values()) if publish else None,
            # A semester that has not ended yet cannot have final results; any shown are projections.
            'projected': bool(start_year) and semester_end(start_year, sem) > today()})
    finished = [r for r in rows if not r['projected']]
    latest = next((r for r in reversed(finished) if r['records_available']), next((r for r in reversed(rows) if r['records_available']), rows[-1] if rows else None))
    return {k: report[k] for k in ('report_id', 'generated_at', 'scope', 'filters', 'batch', 'audit', 'method', 'synthetic', 'raw_records')} | {
        'rows': rows, 'semesters': report['semesters'], 'latest': latest, 'selection': {'start': start, 'end': end, 'basis': basis},
        'common_semesters': compared, 'common_students': len(common) if len(common) >= SMALL_GROUP else None,
        'common_sgpa_students': len(common_gpa) if len(common_gpa) >= SMALL_GROUP else None,
        'minimum_group': SMALL_GROUP, 'grade_order': GRADE_ORDER, 'projected_semesters': [r['semester'] for r in rows if r['projected']]}


def students(report, sem, search='', status='all', page=1, page_size=10):
    if sem not in report['semesters'] or status not in ('all', 'passed', 'failed', 'review', 'missing'):
        raise HTTPException(400, 'Invalid semester or student status')
    if page < 1 or not 1 <= page_size <= 50:
        raise HTTPException(400, 'Invalid pagination')
    needle = norm(search)
    items = []
    for s in report['_students']:
        h = next(h for h in s['history'] if h['semester'] == sem)
        if (status == 'all' or status == h['status']) and (not needle or needle in norm(f'{s["name"]} {s["roll"]} {s["enrollment"]}')):
            items.append({k: s[k] for k in ('id', 'name', 'roll', 'enrollment')} | {'result': h})
    total = len(items)
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    return {'items': items[(page-1)*page_size:page*page_size], 'total': total, 'page': page, 'pages': pages}


def workbook(report, start=None, end=None, basis='all', named=False):
    public = view(report, start, end, basis)
    book = Workbook()
    tab = book.active
    tab.title = 'Semester comparison'
    headers = ['Semester', 'State', 'Roster', 'Results available', 'Missing', 'Needs review', 'Compared students',
               'Passed', 'Pass %', 'Average SGPA', 'SGPA students', 'Students with failures', 'Failed subjects']
    tab.append(headers)
    for r in public['rows']:
        tab.append([r[k] for k in ('semester', 'state', 'roster', 'records_available', 'missing', 'needs_review',
            'students', 'passed', 'pass_pct', 'average_sgpa', 'sgpa_students', 'students_with_failures', 'failed_subjects')])
    grades = book.create_sheet('Grade distribution')
    grades.append(['Semester', 'Grade', 'Course results'])
    for r in public['rows']:
        for grade, count in r['grades'].items():
            grades.append([r['semester'], grade, count])
    if named:
        evidence = book.create_sheet('Named student evidence')
        evidence.append(['Name', 'Enrollment', 'Roll', 'Semester', 'Status', 'SGPA', 'Failed subjects', 'Issues'])
        subjects = book.create_sheet('Subject results')
        subjects.append(['Enrollment', 'Semester', 'Course', 'Code', 'Credits', 'Grade', 'Marks', 'Enrolled credit course'])
        for s in report['_students']:
            for h in s['history']:
                if h['semester'] not in [r['semester'] for r in public['rows']]:
                    continue
                evidence.append([s['name'], s['enrollment'], s['roll'], h['semester'], h['status'], h['sgpa'], h['failed_subjects'], '; '.join(h['issues'])])
                for d in h['subjects']:
                    subjects.append([s['enrollment'], h['semester'], d['name'], d['code'], d['credits'], d['grade'], d['marks'], d['required']])
    info = book.create_sheet('Report info')
    for pair in [('Batch', report['batch']['name']), ('Snapshot', report['report_id']), ('Basis', basis),
        ('Same-student semesters', ', '.join(map(str, public['common_semesters']))), ('Synthetic demo data', report['synthetic']), ('Method', METHOD)]:
        info.append(pair)
    for sheet in book:
        sheet.freeze_panes = 'A2'
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for col in sheet.columns:
            sheet.column_dimensions[col[0].column_letter].width = 24
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
                cell.alignment = Alignment(wrap_text=True, vertical='top')
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def pdf_html(report, start=None, end=None, basis='all'):
    public = view(report, start, end, basis)
    def e(v):
        return html.escape(str(v if v is not None else 'Not available'))
    body = ''
    for r in public['rows']:
        body += '<tr>' + ''.join(f'<td>{e(v)}</td>' for v in [f'S{r["semester"]}', r['state'],
            f'{r["records_available"]}/{r["roster"]}', r['needs_review'], r['students'], r['pass_pct'],
            r['average_sgpa'], r['sgpa_students'], r['students_with_failures']]) + '</tr>'
    return ('<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}'
        'body{font:11px Arial;color:#253e50}table{width:100%;border-collapse:collapse;margin:18px 0}'
        'th,td{border:1px solid #dce5ec;padding:9px;text-align:left}thead{display:table-header-group;'
        'background:#edf4f5}tr{break-inside:avoid}p{line-height:1.6}</style></head><body>'
        f'<h1>Semester-wise Academic Performance</h1><p>{e(report["batch"]["programme"])} / '
        f'{e(report["batch"]["name"])} / {e(report["batch"]["department"])}</p>'
        f'<p>Basis: {e(basis)}. Snapshot: {e(report["report_id"])}. Synthetic demo data: {e(report["synthetic"])}</p>'
        '<table><thead><tr><th>Semester</th><th>Status</th><th>Results / roster</th><th>Review</th>'
        '<th>Compared students</th><th>Pass %</th><th>Average SGPA</th><th>SGPA students</th>'
        '<th>Students with failures</th></tr></thead><tbody>' + body + '</tbody></table>'
        f'<p>{e(METHOD)}</p></body></html>')
