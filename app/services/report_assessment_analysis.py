"""Frozen assessment setup and anonymous continuous-assessment performance.

Build once with the existing consolidated-CO worker. Views/exports read only that
snapshot; no marks writes, model calls, target defaults or live student queries.
"""
import html
import io
import math
import re
from statistics import mean

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

SCHEMA = 1
MIN_GROUP = 10
METHOD = ('Methodology shows saved assessment instruments, their weights on the full 100% direct basis, '
    'programme bands, comparison percentage and CO target. Category attainment uses pooled category CO marks, '
    'the share of eligible students meeting the comparison percentage, then the saved cohort bands. '
    'Consolidated CO level = sum(category level × category weight / 100). '
    'Internal/external component levels divide their contributions by component weight. '
    'Student percentages are a separate calculation. Course-exit surveys are excluded from this direct report. '
    'Missing settings and marks are never replaced by default targets or zero scores.')
PERFORMANCE_METHOD = ('Continuous assessment includes internal instruments only, including mid-semester assessments. '
    'Each instrument is reported separately; the chart is not a chronological trend. '
    'Average assessed-mark % is the arithmetic mean of each eligible student’s obtained/max CO-allocated marks '
    'on counted questions in that instrument. Each CO bar is the mean of the corresponding student CO percentages. '
    'These are descriptive assessment percentages, not final exam grades or cohort attainment levels. '
    'Uncounted optional questions, deleted, absent and malpractice answers are excluded. '
    'Pending review, duplicate identities and invalid marks block that instrument’s performance. '
    'Groups under 10 do not display student-derived percentages. Missing results remain unknown. '
    'Exam weights are shown separately and are not silently normalised or applied to these averages.')


def instrument(exam):
    name = re.sub(r'[^A-Z0-9]+', ' ', str(exam.get('exam_type') or exam.get('type') or '').upper()).strip()
    aliases = [('Mid-semester', r'MSA|MID TERM|MID SEMESTER|MID SEM'), ('Assignment', r'ASSIGNMENT|ASS'),
        ('Project', r'PROJECT'), ('Presentation', r'PRESENTATION'), ('Quiz / MCQ', r'QUIZ|MCQ'),
        ('Class test', r'CT|CLASS TEST'), ('Lab / practical', r'LAB|LABORATORY|PRACTICAL'),
        ('Seminar / activity', r'SEMINAR|ACTIVITY|CASE STUDY'), ('MOOC', r'MOOCS|MOOC'),
        ('Continuous assessment', r'CA|INTERNAL'), ('End-semester', r'ESA|END TERM|END SEMESTER|END SEM|EXTERNAL'),
        ('Course-exit survey', r'CES|COURSE EXIT SURVEY')]
    return next((label for label, pattern in aliases if re.match(r'^(?:'+pattern+r')(?:\b|\d)', name)), 'Other / unclassified')


def performance(exam, codes, comparison, index=None):
    from app.services import co_excel, report_consolidated_co as co
    from app.services.answer_identity import answer_student_id
    from app.services.attendance import counts_for_attainment
    issues=[]; seen=set(); values=[]; by_co={code:[] for code in codes}; excluded=0
    for answer in exam.get('answers') or []:
        if answer.get('is_deleted') or answer.get('deleted'):continue
        if not counts_for_attainment(answer):excluded+=1;continue
        if answer.get('_invalid_source'):
            issues.append('An answer links to multiple assessments.');continue
        questions=next((answer[k] for k in ('questionwise_marking','questions','questionDetails','question_details') if answer.get(k)),[])
        if not isinstance(questions,list) or any(not isinstance(q,dict) or not isinstance(q.get('counted',True),bool) for q in questions):
            issues.append('Invalid question or optional-selection flags.');continue
        counted=[q for q in questions if q.get('counted',True)]
        normalized={**answer,'questionwise_marking':counted,'questions':[],'questionDetails':[],'question_details':[]}
        if not counted or not co.valid_raw_marks(normalized):
            issues.append('Missing or invalid assessed marks.');continue
        try:student=co_excel._normalise_answer(normalized)
        except HTTPException:
            issues.append('Faculty review is pending.');continue
        except (TypeError,ValueError,AttributeError):
            issues.append('Invalid assessed answer.');continue
        raw=answer_student_id(answer)
        record,_=index.resolve(raw) if index else (None,None)
        identity=str(record['_id']) if record else raw.casefold()
        if not identity or identity in seen:
            issues.append('Missing or duplicate student identity.');continue
        seen.add(identity)
        pairs=[(q['question_no'],c['co_code']) for q in student['questions'] for c in q['cos']]
        cells=[c for q in student['questions'] for c in q['cos']]
        if not cells or len(set(pairs))!=len(pairs) or any(c['co_code'] not in codes or
                not math.isfinite(c['obtained_marks']) or not math.isfinite(c['max_marks']) or
                c['max_marks']<=0 or not 0<=c['obtained_marks']<=c['max_marks'] for c in cells):
            issues.append('Invalid, repeated or undefined CO mark allocations.');continue
        obtained=sum(c['obtained_marks'] for c in cells);maximum=sum(c['max_marks'] for c in cells)
        if not math.isfinite(obtained) or not math.isfinite(maximum):issues.append('Invalid mark totals.');continue
        values.append(obtained/maximum*100)
        for code,marks in co_excel.aggregate_by_co(student).items():by_co[code].append(marks['obtained']/marks['max']*100)
    issues=list(dict.fromkeys(issues))
    ready=not issues and len(values)>=MIN_GROUP
    return {'status':'needs_review' if issues else 'not_evaluated' if not values else 'small_group' if len(values)<MIN_GROUP else 'ready',
        'issues':issues,'students':len(values),'excluded':excluded,'average':round(mean(values),2) if ready else None,
        'cos':[{'code':code,'students':len(scores),'average':round(mean(scores),2) if ready and len(scores)>=MIN_GROUP else None,
            'meeting_comparison':sum(v>=comparison for v in scores) if ready and len(scores)>=MIN_GROUP and comparison is not None else None}
            for code,scores in sorted(by_co.items())]}


def build_course(subject,programme,exams,index=None):
    from app.services import report_consolidated_co as co, co_excel
    bands,target,issues=co.configuration(subject,programme,exams)
    if not any(co.component(exam)!='indirect' for exam in exams):issues.append('Record at least one internal or external assessment.')
    definitions=subject.get('co') or []
    codes=[str(c.get('co_code') or '').strip() for c in definitions if isinstance(c,dict)] if isinstance(definitions,list) else []
    if not codes or any(not code for code in codes) or len({c.casefold() for c in codes})!=len(codes):
        issues.append('Correct missing or duplicate CO definitions.')
    comparison=bands[0]['comparision_percentage'] if bands and not any('bands' in issue for issue in issues) else None
    instruments=[]
    for exam in exams:
        kind=co.component(exam);weight=co.finite(exam.get('weightage'))
        info={'id':str(exam['_id']),'name':str(exam.get('folder_name') or exam.get('exam_type') or 'Unnamed assessment'),
            'type':str(exam.get('exam_type') or ''),'instrument':instrument(exam),'component':kind,'weight':weight,
            'category':co_excel.exam_category({'exam_type':str(exam.get('exam_type') or ''),'folder_name':str(exam.get('folder_name') or ''),'exam_id':str(exam['_id'])}),
            'date':exam['exam_date'].isoformat() if hasattr(exam.get('exam_date'),'isoformat') else str(exam.get('exam_date') or '')}
        info['performance']=performance(exam,set(codes),comparison,index) if kind=='internal' else None
        instruments.append(info)
    instruments.sort(key=lambda e:(e['instrument'],e['name'].casefold(),e['id']))
    return {'schema':SCHEMA,'configuration_issues':list(dict.fromkeys(issues)),
        'bands':bands,'target':target,'comparison_percent':comparison,'instruments':instruments}


def view(saved,kind,department=None,course=None,search='',page=1,page_size=10,export=False):
    if kind not in ('methodology','continuous') or page<1 or not 1<=page_size<=100:raise HTTPException(400,'Invalid assessment report selection')
    if department and department not in {d['id'] for d in saved['filters']['departments']}:raise HTTPException(404,'Department not found')
    rows=[r for r in saved['courses'] if not department or r['department_id']==department]
    if course and course not in {r['id'] for r in rows}:raise HTTPException(404,'Course not found in this report selection')
    needle=search.strip().casefold()
    rows=[r for r in rows if not needle or needle in ' '.join(str(r.get(k) or '') for k in ('name','code','department','batch')).casefold()]
    selected=next((r for r in rows if r['id']==course),None) if course else (rows[0] if rows else None)
    def public(row):
        analysis=row.get('assessment_analysis') or {}
        available=analysis.get('schema')==SCHEMA
        instruments=analysis.get('instruments',[]) if available else []
        issues=analysis.get('configuration_issues',[]) if available else ['This saved report predates assessment analysis. Refresh the report to build its details.']
        weights={k:round(sum(e['weight'] for e in instruments if e['component']==k and e['weight'] is not None),3) if available else None for k in ('internal','external','indirect','unknown')}
        direct=round(sum(e['weight'] for e in instruments if e['component']!='indirect' and e['weight'] is not None),3) if available else None
        return {k:row.get(k) for k in ('id','name','code','programme','department','batch','semester')} | {
            'available':available,'configuration_issues':issues,'configured':available and not issues,
            'target':analysis.get('target'),'bands':analysis.get('bands',[]),'comparison_percent':analysis.get('comparison_percent'),
            'weights':weights,'direct_weight':direct,'instruments':instruments if kind=='methodology' else [e for e in instruments if e['component']=='internal'],
            'unknown_instruments':sum(e['component']=='unknown' for e in instruments),
            'excluded_instruments':sum(e['component'] in ('external','indirect') for e in instruments)}
    public_rows=[public(r) for r in rows]
    selected=next((r for r in public_rows if selected and r['id']==selected['id']),None)
    pages=max(1,(len(public_rows)+page_size-1)//page_size);page=min(page,pages)
    return {k:saved[k] for k in ('report_id','snapshot','institute','generated_at','scope','scope_labels','filters') if k in saved} | {
        'kind':kind,'selection':{'department':department,'course':course,'search':search},'method':METHOD if kind=='methodology' else PERFORMANCE_METHOD,
        'summary':{'courses':len(public_rows),'configured':sum(r['configured'] for r in public_rows),
            'instruments':sum(len(r['instruments']) for r in public_rows),'attention':sum(not r['configured'] for r in public_rows)},
        'course_options':[{k:r[k] for k in ('id','name','code','department','batch','semester')} for r in public_rows],
        'selected_course':selected,'courses':{'items':public_rows if export else public_rows[(page-1)*page_size:page*page_size],
            'total':len(public_rows),'page':page,'pages':pages},'minimum_group':MIN_GROUP}


def workbook(data):
    book=Workbook();sheet=book.active;sheet.title='Assessment instruments'
    sheet.append(['Course','Code','Department','Batch','Semester','Instrument','Assessment','Type','Component','Full-basis weight %','Average assessed-mark %','Students with valid evidence','Performance status','Issues'])
    settings=book.create_sheet('Methodology');settings.append(['Course','Batch','Setup status','Comparison %','CO target','Internal weight %','External weight %','Direct total %','Excluded survey weight %','Issues'])
    bands=book.create_sheet('Saved cohort bands');bands.append(['Course','Batch','Minimum share %','Maximum share %','Cohort level','Student comparison %'])
    cos=book.create_sheet('Assessment CO performance');cos.append(['Course','Batch','Assessment','CO','Average student CO %','Students','Meeting comparison'])
    rows=data['courses']['items']
    if data['selection']['course']:rows=[r for r in rows if r['id']==data['selection']['course']]
    for r in rows:
        settings.append([r['name'],r['batch'],'Configured' if r['configured'] else 'Needs setup',r['comparison_percent'],r['target'],r['weights']['internal'],r['weights']['external'],r['direct_weight'],r['weights']['indirect'],'; '.join(r['configuration_issues'])])
        for b in r['bands']:bands.append([r['name'],r['batch'],b['min_percentage'],b['max_percentage'],b['level'],b['comparision_percentage']])
        for e in r['instruments']:
            p=e.get('performance') or {}
            sheet.append([r['name'],r['code'],r['department'],r['batch'],r['semester'],e['instrument'],e['name'],e['type'],e['component'],e['weight'],p.get('average'),p.get('students'),p.get('status'),'; '.join(p.get('issues',[]))])
            for c in p.get('cos',[]):cos.append([r['name'],r['batch'],e['name'],c['code'],c['average'],c['students'],c['meeting_comparison']])
    info=book.create_sheet('Report info')
    for k,v in [('Snapshot',data['report_id']),('Generated UTC',data['generated_at']),('Institute',data['institute']),('Kind',data['kind']),('Method',data['method']),('Selection',str(data['selection']))]:info.append([k,v])
    for sheet in book:
        sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
        for c in sheet[1]:c.font=Font(bold=True)
        for column in sheet.columns:sheet.column_dimensions[column[0].column_letter].width=25
        for row in sheet:
            for cell in row:
                if isinstance(cell.value,str):cell.data_type='s'
                cell.alignment=Alignment(wrap_text=True,vertical='top')
    stream=io.BytesIO();book.save(stream);return stream.getvalue()


def pdf_html(data):
    e=lambda v:html.escape(str(v if v is not None and v!='' else '—'))
    title='Outcome Assessment Methodology' if data['kind']=='methodology' else 'Continuous Assessment'
    rows=data['courses']['items']
    if data['selection']['course']:rows=[r for r in rows if r['id']==data['selection']['course']]
    body=''
    for r in rows:
        body+=f'<h2>{e(r["name"])} · {e(r["batch"])}</h2><p>{e(r["programme"])} / {e(r["department"])} / Semester {e(r["semester"])}</p><p>Direct weight total: {e(r["direct_weight"])}%. Comparison: {e(r["comparison_percent"])}%. CO target: {e(r["target"])}.</p>'
        if r['configuration_issues']:body+='<p>'+e('; '.join(r['configuration_issues']))+'</p>'
        body+='<table><thead><tr>'+''.join(f'<th>{h}</th>' for h in ['Assessment / instrument','Component','Weight %','Assessed-mark mean %','Students','Result status'])+'</tr></thead><tbody>'
        for a in r['instruments']:
            p=a.get('performance') or {}
            body+='<tr>'+''.join(f'<td>{e(v)}</td>' for v in [a['name']+' / '+a['instrument'],a['component'],a['weight'],p.get('average'),p.get('students'),p.get('status')])+'</tr>'
        body+='</tbody></table>'
        if data['kind']=='methodology':
            body+='<table><thead><tr><th>Minimum share %</th><th>Maximum share %</th><th>Cohort level</th></tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td>{e(b[k])}</td>' for k in ('min_percentage','max_percentage','level'))+'</tr>' for b in r['bands'])+'</tbody></table>'
        for a in r['instruments']:
            p=a.get('performance') or {}
            if p.get('issues'):body+=f'<p>{e(a["name"])}: {e("; ".join(p["issues"]))}</p>'
            if data['kind']=='continuous' and p.get('cos'):
                body+=f'<section class="co-block"><h3>{e(a["name"])} CO performance</h3><table><thead><tr><th>CO</th><th>Mean %</th><th>Students</th><th>Meeting comparison</th></tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td>{e(c[k])}</td>' for k in ('code','average','students','meeting_comparison'))+'</tr>' for c in p['cos'])+'</tbody></table></section>'
    return '<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}body{font:11px Arial;color:#253e50}h1{font-size:24px}h2{font-size:17px;margin-top:24px}table{width:100%;border-collapse:collapse;margin:12px 0}th,td{border:1px solid #dbe3ea;padding:7px;text-align:left}th{background:#edf3f7}thead{display:table-header-group}tr{break-inside:avoid}.co-block{break-inside:avoid}h2,h3{break-after:avoid}p{line-height:1.5}</style></head><body>'+f'<h1>{title}</h1><p>{e(data["institute"])} · Snapshot {e(data["report_id"])} · {e(data["generated_at"])}</p><p>{e(data["method"])}</p>'+ (body or '<p>No matching courses.</p>')+'</body></html>'


# ---- Fast reading: only the part of the CO report these views use -----------------------------------------------------
# A saved CO report holds per-student evidence and can be tens of MB. These views use only report labels, filters and
# each course's assessment_analysis block (anonymous averages), so that part is kept on its own, compressed, when the
# CO report is built, and read instead of the whole report. A saved report never changes, so the part cannot go stale.

PARTS = 'report_assessment_parts'
REPORT_KEYS = ('report_id', 'snapshot', 'institute', 'generated_at', 'scope', 'scope_labels', 'filters', 'rules')
COURSE_KEYS = ('id', 'name', 'code', 'programme', 'programme_id', 'department', 'department_id', 'batch', 'batch_id',
               'semester', 'assessment_analysis')
_PART_CACHE = {}


def part(report):
    """The report fields and per-course fields the views read; never student rows."""
    return {k: report[k] for k in REPORT_KEYS if k in report} | {
        'courses': [{k: c.get(k) for k in COURSE_KEYS if k in c} for c in report.get('courses', [])]}


async def keep_part(db, institute, report, key):
    """Called when a CO report is published. Keeping the part is only a speed-up: a failure never fails the build."""
    import json, zlib
    from bson import Binary
    from datetime import datetime, timezone
    try:
        body = zlib.compress(json.dumps(part(report), default=str, ensure_ascii=False).encode('utf-8'), 6)
        if len(body) > 12 * 1024 * 1024:
            return                                   # too big for one document: the views read the whole report
        await db[PARTS].update_one({'_id': report['report_id'], 'institute_id': str(institute)}, {'$set': {
            'scope_key': key, 'payload': Binary(body), 'created_at': datetime.now(timezone.utc)}}, upsert=True)
    except Exception:
        pass


async def load_part(db, institute, report_id, key, kind):
    """Loader for report_consolidated_co.read: the kept part, or the whole report when no part was kept."""
    import json, zlib
    from app.services import report_store
    cached = _PART_CACHE.get((str(institute), report_id, key))
    if cached is not None:
        return json.loads(cached)
    kept = await db[PARTS].find_one({'_id': report_id, 'institute_id': str(institute), 'scope_key': key})
    if not kept:
        return part(await report_store.load(db, institute, report_id, key, kind))
    # The part was kept from a complete report; check that report is still a complete copy for this scope.
    if not await db['report_manifests'].find_one({'_id': report_id, 'institute_id': str(institute), 'report_type': kind,
                                                  'scope_key': key, 'state': 'complete'}, {'_id': 1}):
        raise HTTPException(404, 'Report snapshot not found')
    text = zlib.decompress(bytes(kept['payload'])).decode('utf-8')
    _PART_CACHE[(str(institute), report_id, key)] = text
    while len(_PART_CACHE) > 16:
        _PART_CACHE.pop(next(iter(_PART_CACHE)))
    return json.loads(text)


def narrow(data, semester):
    """A wider saved copy (no semester chosen) shown for one semester: only that semester's courses."""
    return {**data, 'scope': {**(data.get('scope') or {}), 'semester': semester},
            'courses': [c for c in data.get('courses', []) if c.get('semester') == semester]}


async def read(db, institute, programme=None, batch=None, semester=None, report_id=None):
    """The saved CO report for these views. When a semester is chosen but has no saved copy of its own, the copy for
    the same programme and batch without a semester already holds that semester's courses, so it is used, filtered,
    instead of waiting for a new build."""
    from app.services import report_consolidated_co as co, report_store
    if semester:
        exact = co.scope_key(institute, programme, batch, semester)
        wider_key = co.scope_key(institute, programme, batch, None)
        if report_id:                                 # a download: use the copy the page showed, whichever scope it had
            manifest = await db['report_manifests'].find_one({'_id': report_id, 'institute_id': str(institute)},
                                                            {'scope_key': 1})
            use_wider = bool(manifest) and manifest.get('scope_key') == wider_key
        else:
            use_wider = (not await report_store.latest_id(db, institute, exact, co.KIND)
                         and bool(await report_store.latest_id(db, institute, wider_key, co.KIND)))
        if use_wider:
            result = await co.read(db, institute, programme, batch, None, report_id, loader=load_part)
            if result['data']:
                result['data'] = narrow(result['data'], semester)
            result['semester_from_wider_copy'] = True
            return result
    return await co.read(db, institute, programme, batch, semester, report_id, loader=load_part)
