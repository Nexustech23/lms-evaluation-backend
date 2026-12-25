"""Internal/external CO levels, frozen evidence and tenant-bound saved reports.

Category marks and band levels deliberately use the existing Excel engine. Student
percentages use the existing student engine and are never presented as cohort levels.
"""
import asyncio
from collections import defaultdict, Counter
import html
import io
import math
import re

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment

from app.services import co_excel, report_credit_distribution as catalogue
from app.services import report_jobs, report_outbox, report_store
from app.services.answer_identity import answer_student_id
from app.services.attendance import counts_for_attainment
from app.services.obe_student_attainment import IdentityIndex, load_roster, student_co_percents
from app.services.reports_attainment_runs import scope_key

KIND = 'consolidated-co'
ANSWER_FIELDS={k:1 for k in ('exam_id','evaluation_id','newsaved_id','student_id','filename','file_name','originalName',
    'student_name','studentName','name','attendance_status','questionwise_marking','questions','questionDetails','question_details',
    'evaluation_status','review_policy','total_final_marks','requires_review','review_status','is_deleted','deleted')}
METHOD = ('Category CO marks are pooled using the existing CO Excel calculation. The share of eligible students '
    'meeting the saved comparison percentage determines each category level using saved programme bands. '
    'Consolidated level = sum(category level × saved exam weight / 100). Internal/external levels are '
    'weighted within their component; contributions use the full 100% basis. Included weights must total 100%. '
    'Course-exit surveys are excluded, not blended. Missing assessment data is not zero. Student percentages '
    'use the existing weighted-per-exam percentage engine and are distinct from cohort attainment levels. '
    'Absent/malpractice records are excluded. Results describe each course offering separately.')


def finite(value):
    if isinstance(value, bool): return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError): return None


def valid_raw_marks(answer):
    questions=answer.get('questionwise_marking') or answer.get('questions') or answer.get('questionDetails') or answer.get('question_details') or []
    if not isinstance(questions,list): return False
    for q in questions:
        if not isinstance(q,dict): return False
        if 'flags' in q and not isinstance(q['flags'],dict): return False
        qid=next((q[k] for k in ('question_no','questionNo','q_no','number') if q.get(k) is not None),0)
        if not isinstance(qid,(str,int)) or isinstance(qid,bool): return False
        cos=q.get('co_marks') or q.get('cos') or q.get('co_details') or q.get('coDetails') or q.get('course_outcomes') or []
        if not isinstance(cos,list): return False
        for co in cos:
            if not isinstance(co,dict): return False
            obtained=next((co[k] for k in ('final_co_marks','ai_marks','obtained_marks','obtainedMarks','final_marks','marks') if co.get(k) is not None),None)
            maximum=next((co[k] for k in ('max_marks','maxMarks','maximum_marks') if co.get(k) is not None),None)
            if finite(obtained) is None or finite(maximum) is None: return False
    return True


def component(exam):
    flag=exam.get('is_course_exit_summary')
    if flag is True: return 'indirect'
    if flag is not None and not isinstance(flag,bool): return 'unknown'
    explicit = exam.get('assessment_component')
    if explicit is not None:
        return explicit.strip().lower() if isinstance(explicit, str) and explicit.strip().lower() in ('internal', 'external', 'indirect') else 'unknown'
    name = re.sub(r'[^A-Z0-9]+', ' ', str(exam.get('exam_type') or '').upper()).strip()
    if re.match(r'^(CES|COURSE EXIT SURVEY)(?:\b|\d)', name): return 'indirect'
    if re.match(r'^(ESA|END TERM|END SEMESTER|END SEM|EXTERNAL)(?:\b|\d)', name): return 'external'
    if re.match(r'^(CT|CA|QUIZ|MCQ|ASS|MOOCS|MOOC|MSA|MID TERM|MID SEMESTER|MID SEM|INTERNAL|CLASS TEST|ASSIGNMENT|LABORATORY|LAB|PRACTICAL|PROJECT|PRESENTATION|SEMINAR|ACTIVITY|CASE STUDY)(?:\b|\d)', name): return 'internal'
    return 'unknown'


def configuration(subject, programme, exams):
    bands = programme.get('targets') or programme.get('po_targets') or []
    raw_target = programme.get('coAttainmentTarget')
    if raw_target is None: raw_target = subject.get('co_attainment_target', subject.get('coAttainmentTarget'))
    target = finite(raw_target)
    issues = []
    valid_bands = isinstance(bands, list) and bool(bands)
    cleaned = []
    for band in bands if isinstance(bands, list) else []:
        values = {k: finite(band.get(k)) for k in ('min_percentage', 'max_percentage', 'level', 'comparision_percentage')} if isinstance(band, dict) else {}
        if len(values) != 4 or any(v is None for v in values.values()) or not (0 <= values['min_percentage'] <= values['max_percentage'] <= 100 and 0 <= values['comparision_percentage'] <= 100 and values['level'] >= 0):
            valid_bands = False; continue
        cleaned.append(values)
    ordered = sorted(cleaned, key=lambda b: b['min_percentage'])
    if any(a['max_percentage'] >= b['min_percentage'] for a,b in zip(ordered, ordered[1:])) or len({b['comparision_percentage'] for b in cleaned}) > 1:
        valid_bands = False
    if not valid_bands: issues.append('Save valid, non-overlapping attainment bands and one comparison percentage.')
    if target is None or target < 0 or cleaned and target > max(b['level'] for b in cleaned):
        issues.append('Save an explicit CO attainment target within the configured level scale.')
    included = [e for e in exams if component(e) != 'indirect']
    if any(component(e) == 'unknown' for e in included): issues.append('Classify each included exam as internal or external; its type is not recognised.')
    weights = [finite(e.get('weightage')) for e in included]
    if any(w is None or w < 0 or w > 100 for w in weights): issues.append('Exam weights must be finite numbers between 0 and 100.')
    total = sum(w for w in weights if w is not None)
    if included and not math.isclose(total, 100, abs_tol=.001): issues.append(f'Internal/external exam weights total {total:g}%; configure a 100% basis.')
    return cleaned, target, issues


def assess(subject, programme, exams, index=None):
    """Pure calculation. No live queries or mutations; private evidence is kept off overview responses."""
    bands, target, issues = configuration(subject, programme, exams)
    definitions=subject.get('co') or []
    if not isinstance(definitions,list): definitions=[]
    declared = {str(c.get('co_code')).strip(): c.get('description') or '' for c in definitions if isinstance(c, dict) and c.get('co_code')}
    if len(declared)!=len(definitions) or len({c.casefold() for c in declared})!=len(declared) or any(not code for code in declared): issues.append('Correct missing or duplicate CO definition codes.')
    selected = [e for e in exams if component(e) != 'indirect' and finite(e.get('weightage')) != 0]
    grouped, evidence, observed, exam_codes = {}, {}, set(), {}
    exam_info = []
    for exam in exams:
        kind = component(exam); weight = finite(exam.get('weightage'))
        entry = {'id':str(exam['_id']), 'name':str(exam.get('folder_name') or exam.get('exam_type') or 'Unnamed exam'),
            'type':str(exam.get('exam_type') or ''), 'component':kind, 'weight':weight, 'eligible':0, 'excluded':0}
        exam_info.append(entry)
        if exam not in selected: continue
        students = []; seen = set()
        for answer in exam.get('answers', []):
            if answer.get('is_deleted') or answer.get('deleted'): continue
            if not counts_for_attainment(answer): entry['excluded'] += 1; continue
            if answer.get('_invalid_source'):
                issues.append('An answer links to multiple exams; correct its source links.'); continue
            if not valid_raw_marks(answer):
                issues.append('An eligible answer contains missing or non-numeric CO marks.'); continue
            try: student = co_excel._normalise_answer(answer)
            except HTTPException:
                issues.append('Faculty review is pending for an included answer.'); continue
            except (AttributeError,TypeError,ValueError):
                issues.append('An answer contains invalid identifying or question data.'); continue
            raw = answer_student_id(answer)
            record, reason = index.resolve(raw) if index else (None, 'not_resolved')
            identity = str(record['_id']) if record else raw.casefold()
            if not identity:
                issues.append('An eligible answer has no stable student identity.'); continue
            if identity in seen:
                issues.append('Duplicate answers exist for one student in the same exam.'); continue
            seen.add(identity)
            if not student['questions']:
                issues.append('An eligible answer has no assessed question/CO marks.'); continue
            invalid = any(c['max_marks'] <= 0 or c['obtained_marks'] < 0 or c['obtained_marks'] > c['max_marks'] or
                not math.isfinite(c['max_marks']) or not math.isfinite(c['obtained_marks']) for q in student['questions'] for c in q['cos'])
            if invalid:
                issues.append('An eligible answer contains invalid CO marks or denominators.'); continue
            pairs=[(q['question_no'],c['co_code']) for q in student['questions'] for c in q['cos']]
            if len(set(pairs))!=len(pairs):
                issues.append('An answer repeats a question/CO mark entry.'); continue
            # Excel groups by filename; canonical identities align renamed sheets across exams.
            student['filename'] = identity
            students.append(student); entry['eligible'] += 1
            co = {k:(v['obtained'],v['max']) for k,v in co_excel.aggregate_by_co(student).items()}
            observed.update(co)
            private = evidence.setdefault(identity, {'key':identity, 'name':str((record or {}).get('name') or student['student_name'] or 'Name not recorded'),
                'roll_no':str((record or {}).get('roll_no') or ''), 'enrollment_no':str((record or {}).get('enrollment_no') or raw),
                'matched':bool(record), 'identity_issue':reason, 'exams':[]})
            private['exams'].append({'id':entry['id'],'name':entry['name'],'component':kind,'weightage':weight,
                'is_indirect':False,'co':co,'questions':student['questions'],'answer_id':student['answer_id']})
        category = co_excel.exam_category({'exam_type':entry['type'], 'folder_name':entry['name'], 'exam_id':str(exam['_id'])})
        group = grouped.setdefault(category, {'component':kind,'members':[]})
        if group['component'] != kind: issues.append('One assessment category mixes internal and external components.')
        group['members'].append({'weightage':weight or 0, 'students':students})
        schemas=[{(q['question_no'],c['co_code']):c['max_marks'] for q in s['questions'] for c in q['cos']} for s in students]
        exam_codes[entry['id']]={code for schema in schemas for _,code in schema}
        if schemas and any(schema!=schemas[0] for schema in schemas[1:]):
            issues.append('Eligible answers in one exam have inconsistent assessed CO questions or maximum marks.')
        if not students: issues.append('A positive-weight exam has no usable eligible assessed answers.')
    if not declared: issues.append('Record this course’s CO definitions before consolidating.')
    if observed - declared.keys(): issues.append('Assessed CO codes are not defined for this course.')
    issues = list(dict.fromkeys(issues))
    reports = {}
    if not issues and selected:
        book = Workbook()
        for category, group in grouped.items():
            per_co, _ = co_excel.build_category_sheet(book, category, group['members'], bands, target, subject.get('subject_name') or '')
            reports[category] = {**group,'cos':per_co,'weight':sum(m['weightage'] for m in group['members'])}
    rows = []
    for code in sorted(declared):
        parts = [{'category':name,'component':group['component'],'weight':group['weight'],
            'level':group['cos'].get(code,{}).get('level'), 'achievement_percent':group['cos'].get(code,{}).get('achievementPct')}
            for name,group in reports.items()]
        complete = bool(parts) and not issues and all(p['level'] is not None for p in parts)
        components = {}
        for kind in ('internal','external'):
            subset = [p for p in parts if p['component'] == kind]
            weight = sum(p['weight'] for p in subset)
            available = bool(subset) and all(p['level'] is not None for p in subset)
            contribution = sum(p['level']*p['weight']/100 for p in subset) if available else None
            components[kind] = {'weight':weight, 'level':round(contribution*100/weight,3) if contribution is not None and weight else None,
                'contribution':round(contribution,3) if contribution is not None else None}
        score = round(sum(p['level']*p['weight']/100 for p in parts),3) if complete else None
        rows.append({'code':code,'description':declared[code],'score':score,'target':target,'attained':score>=target if score is not None else None,
            'components':components,'categories':parts,'status':'ready' if complete else 'needs_configuration' if issues else 'unassessed'})
    for group in grouped.values():
        rosters=[{s['filename'] for s in member['students']} for member in group['members']]
        if rosters and any(roster!=rosters[0] for roster in rosters[1:]):
            issues.append('Category exams have different eligible student rosters; resolve missing assessments before consolidating.')
    if len(issues)>len(set(issues)): issues=list(dict.fromkeys(issues))
    # A roster discrepancy must invalidate previously computed category scores too.
    if issues:
        for co in rows:
            co.update(score=None,attained=None,status='needs_configuration')
            for value in co['components'].values(): value.update(level=None,contribution=None)
    for student in evidence.values():
        parts = student['exams']
        combined = student_co_percents(parts, {'direct_weight':100,'indirect_weight':0}) if not issues else {}
        student['cos'] = {}
        for code in declared:
            # No re-normalisation over a student's missing positive-weight exam.
            required={eid for eid,codes in exam_codes.items() if code in codes}
            available={p['id'] for p in parts if code in p['co']}
            complete = bool(required) and required.issubset(available) and not issues
            by_component = {}
            for kind in ('internal','external'):
                values = student_co_percents([p for p in parts if p['component']==kind], {'direct_weight':100,'indirect_weight':0}) if not issues else {}
                value = (values.get(code) or {}).get('percent')
                by_component[kind] = round(value,2) if value is not None and complete else None
            value = (combined.get(code) or {}).get('percent')
            student['cos'][code] = {'percent':round(value,2) if value is not None and complete else None, **by_component,
                'status':'ready' if complete else 'incomplete'}
        for exam in parts: exam.pop('co',None)
    state = 'needs_configuration' if issues else 'no_data' if not selected else 'ready' if rows and all(r['score'] is not None for r in rows) else 'incomplete'
    from app.services.report_assessment_analysis import build_course as assessment_analysis
    return {'status':state,'issues':issues,'target':target,'scale':max([b['level'] for b in bands] or [3]),'comparison_percent':bands[0]['comparision_percentage'] if bands else None,
        'bands':bands,'cos':rows,'exams':exam_info,'assessed':sum(r['score'] is not None for r in rows),'met':sum(r['attained'] is True for r in rows),
        'unmatched':sum(not s['matched'] for s in evidence.values()),'_students':list(evidence.values()),
        'assessment_analysis':assessment_analysis(subject,programme,exams,index)}


async def build(db, institute, programme=None, batch=None, semester=None, progress=None):
    base = await catalogue.build(db,institute,programme=programme,batch=batch,semester=semester,export=True)
    ids = [ObjectId(r['id']) for r in base['courses']['items']]
    subjects = await db['subjectDetails'].find({'_id':{'$in':ids},'institute_id':institute,'deleted':{'$ne':True},'is_deleted':{'$ne':True}}).to_list(None)
    programmes = await db['programmeDetails'].find({'institute_id':institute}).to_list(None)
    programmes = {s['_id']:s for s in programmes}
    exams = await db['newsavedDocs'].find({'subject_id':{'$in':ids},'is_deleted':{'$ne':True},'deleted':{'$ne':True}}).to_list(None)
    exam_ids = [e['_id'] for e in exams]; refs = exam_ids + [str(i) for i in exam_ids]
    answers = await db['answerDetails'].find({'$or':[{k:{'$in':refs}} for k in ('exam_id','evaluation_id','newsaved_id')],
        'is_deleted':{'$ne':True},'deleted':{'$ne':True}},ANSWER_FIELDS).to_list(200001) if refs else []
    if len(answers)>200000: raise HTTPException(400,'Choose a smaller academic scope; too many answer records.')
    by_exam = defaultdict(list); valid_refs = {str(i) for i in exam_ids}
    for answer in answers:
        links = {str(answer[k]) for k in ('exam_id','evaluation_id','newsaved_id') if answer.get(k) is not None and str(answer[k]) in valid_refs}
        for ref in links: by_exam[ref].append({**answer,'_invalid_source':len(links)>1})
    by_subject = defaultdict(list)
    for exam in exams: by_subject[exam['subject_id']].append({**exam,'answers':by_exam[str(exam['_id'])]})
    roster = await load_roster(db,institute,None)
    user_ids = [s['user_id'] for s in roster['students'] if s.get('user_id')]
    users = {u['_id']:u for u in await db['users'].find({'_id':{'$in':user_ids}},{'name':1,'fullName':1}).to_list(None)} if user_ids else {}
    for student in roster['students']:
        user = users.get(student.get('user_id'),{})
        student['name'] = student.get('name') or user.get('name') or user.get('fullName') or ''
    labels = {r['id']:r for r in base['courses']['items']}
    semaphore=asyncio.Semaphore(4); completed=0
    async def course(subject):
        nonlocal completed
        async with semaphore:
            sections=roster['sections_by_subject'].get(subject['_id'],{})
            enrolled=[s for s in roster['students'] if str(s['_id']) in sections]
            peers=[s for s in roster['students'] if s.get('programme_id')==subject.get('programme_id') and s.get('batch_id')==subject.get('batch_id')]
            index=IdentityIndex(enrolled,peers)
            result=await asyncio.to_thread(assess,subject,programmes.get(subject.get('programme_id'),{}),by_subject[subject['_id']],index)
            completed+=1
            if progress: await progress(completed,len(subjects))
            return {**labels[str(subject['_id'])],**result}
    rows=await asyncio.gather(*(course(s) for s in subjects))
    return {**{k:base[k] for k in ('institute','generated_at','scope','scope_labels','filters')},'courses':rows,'method':METHOD,'rules':'consolidated-co-v2'}


async def calculate(db,job,revision,commit):
    institute=ObjectId(job['institute_id']); scope={k:job.get(k) for k in ('programme','batch','semester')}
    generation=await report_store.reserve(db,institute,job['scope_key'],scope,KIND)
    async def progress(done,total):
        result=await report_jobs.collection(db).update_one(report_jobs.ownership(job),{'$set':{'progress':{'processed':done,'total':total}}})
        if result.matched_count!=1: raise report_jobs.LeaseLost()
    report=await build(db,institute,**scope,progress=progress)
    saved=await report_store.publish(db,institute,job['scope_key'],generation,report,commit=commit,source_revision=revision,report_type=KIND)
    # Keep the small part the PO/PSO trend needs (student counts per CO), so it never reads this whole report.
    from app.services import outcome_trends, report_assessment_analysis
    await outcome_trends.keep_co_coverage(db,institute,saved,job['scope_key'])
    await report_assessment_analysis.keep_part(db,institute,saved,job['scope_key'])
    await keep_pieces(db,institute,saved,job['scope_key'])


async def read(db,institute,programme=None,batch=None,semester=None,report_id=None,rebuild=False,loader=None):
    """loader: how to load the saved copy (default the whole report); a view needing only part of it passes its own."""
    key=scope_key(institute,programme,batch,semester)
    selected=report_id or await report_store.latest_id(db,institute,key,KIND)
    data=await (loader or report_store.load)(db,institute,selected,key,KIND) if selected else None
    metadata=None
    if not data:
        # Validate academic relationships before queuing work and expose usable filters immediately.
        metadata=await catalogue.build(db,institute,programme=programme,batch=batch,semester=semester)
    revision=await report_outbox.revision(db,institute)
    stale=not data or data['snapshot'].get('source_revision')!=revision or data.get('rules')=='consolidated-co-v1'
    job=await report_jobs.active_build(db,institute,key,KIND) if not report_id else None
    if (stale or rebuild) and not report_id and not job:
        previous=await report_jobs.collection(db).find_one({'institute_id':str(institute),'scope_key':key,'report_type':KIND},sort=[('created_at',-1)])
        if rebuild or not previous or previous['state']!='failed' or previous.get('input_revision')!=revision:
            job=await report_jobs.request_build(db,institute,programme,batch,semester,report_type=KIND,requested_revision=revision)
            await report_jobs.dispatch(job)
        else: job=previous
    state='failed' if job and job['state']=='failed' else 'updating' if data and job else 'ready' if data else 'preparing'
    return {'state':state,'data':data,'report_id':selected,'stale':stale,'filters':metadata['filters'] if metadata else data['filters'],
        'job':report_jobs.public_status(job) if job else None}


def view(report,department=None,course=None,search='',status='all',page=1,page_size=10,export=False):
    if status not in ('all','ready','attention') or page<1 or not 1<=page_size<=100: raise HTTPException(400,'Invalid selection')
    if department and department not in {d['id'] for d in report['filters']['departments']}: raise HTTPException(404,'Department not found')
    if course and course not in {r['id'] for r in report['courses']}: raise HTTPException(404,'Course not found in this snapshot')
    rows=[r for r in report['courses'] if (not department or r['department_id']==department) and (not course or r['id']==course)]
    summary={'courses':len(rows),'usable':sum(r['status']=='ready' for r in rows),'assessed':sum(r['assessed'] for r in rows),
        'met':sum(r['met'] for r in rows),'attention':sum(r['status']!='ready' for r in rows)}
    needle=search.strip().casefold()
    matches=[r for r in rows if (status=='all' or status=='ready' and r['status']=='ready' or status=='attention' and r['status']!='ready') and
        (not needle or needle in ' '.join(str(r.get(k) or '') for k in ('name','code','batch','department')).casefold())]
    pages=max(1,(len(matches)+page_size-1)//page_size);page=min(page,pages)
    public=lambda r:{k:v for k,v in r.items() if k!='_students'}
    chart=sorted((r for r in rows if r['assessed']),key=lambda r:(r['met']/r['assessed'],r['name']))[:8]
    return {**{k:v for k,v in report.items() if k!='courses'},'summary':summary,
        'selection':{'department':department,'course':course,'search':search,'status':status},
        'coverage':dict(Counter(r['status'] for r in rows)),
        'chart':[{'id':r['id'],'name':r['name'],'batch':r['batch'],'department':r['department'],'met':r['met'],'assessed':r['assessed']} for r in chart],
        'course_options':[{'id':r['id'],'department_id':r['department_id'],'name':f"{r['name']} · {r['batch']} · {r['department']}"} for r in report['courses']],
        'courses':{'items':[public(r) for r in (matches if export else matches[(page-1)*page_size:page*page_size])], 'total':len(matches),'page':page,'pages':pages}}


def student_view(row,search='',page=1,page_size=10,co=None,band='all',component='combined',export=False):
    from app.services.report_student_co_distribution import view as distribution_view
    return distribution_view(row,search,page,page_size,co,band,component,export)


def workbook(report):
    book=Workbook();sheet=book.active;sheet.title='Consolidated CO'
    sheet.append(['Course','Code','Programme','Department','Batch','Semester','CO','Status','Internal level','Internal contribution','External level','External contribution','Consolidated level','Target','Target met'])
    exams=book.create_sheet('Assessment evidence');exams.append(['Course','Batch','Exam','Component','Weight %','Eligible answers','Excluded attendance'])
    issues=book.create_sheet('Configuration issues');issues.append(['Course','Batch','Status','Issue'])
    categories=book.create_sheet('Category calculations');categories.append(['Course','Batch','CO','Category','Component','Category weight %','Students meeting threshold %','Category level','Contribution'])
    for row in report['courses']['items']:
        for co in row['cos']:
            i,e=co['components']['internal'],co['components']['external']
            sheet.append([row['name'],row['code'],row['programme'],row['department'],row['batch'],row['semester'],co['code'],co['status'],i['level'],i['contribution'],e['level'],e['contribution'],co['score'],co['target'],co['attained']])
            for part in co['categories']:
                categories.append([row['name'],row['batch'],co['code'],part['category'],part['component'],part['weight'],part['achievement_percent'],part['level'],round(part['level']*part['weight']/100,3) if part['level'] is not None else None])
        for exam in row['exams']: exams.append([row['name'],row['batch'],exam['name'],exam['component'],exam['weight'],exam['eligible'],exam['excluded']])
        for issue in row['issues'] or ([row['status']] if row['status']!='ready' else []): issues.append([row['name'],row['batch'],row['status'],issue])
    info=book.create_sheet('Report info')
    for key,val in [('Snapshot',report.get('report_id')),('Calculated UTC',report['generated_at']),('Institute',report['institute']),('Selection',selection_label(report)),('Method',METHOD)]: info.append([key,val])
    for sheet in book:
        sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
        for cell in sheet[1]: cell.font=Font(bold=True)
        for column in sheet.columns: sheet.column_dimensions[column[0].column_letter].width=25
        for row in sheet:
            for cell in row:
                if isinstance(cell.value,str): cell.data_type='s'
                cell.alignment=Alignment(wrap_text=True,vertical='top')
    stream=io.BytesIO();book.save(stream);return stream.getvalue()


def selection_label(report):
    values={**report.get('scope_labels',{})}
    selection=report['selection']
    values['department']=next((d.get('name') or 'All' for d in report['filters']['departments'] if d['id']==selection['department']),'All')
    values['course']=next((c['name'] for c in report.get('course_options',[]) if c['id']==selection['course']),'All')
    if selection['search']:values['search']=selection['search']
    values['results']={'all':'All','ready':'Usable results','attention':'Needs attention'}[selection['status']]
    return ' · '.join(f'{k.title()}: {v}' for k,v in values.items())


def pdf_html(report):
    e=lambda v:html.escape(str(v if v is not None and v!='' else '—'))
    body=''
    for course in report['courses']['items']:
        body+=f'<section><table><thead><tr><th colspan="6" class="course"><h2>{e(course["name"])} · {e(course["code"])}</h2><p>{e(course["programme"])} / {e(course["department"])} / {e(course["batch"])} / Semester {e(course["semester"])}</p>'
        body+='<p>Assessments: '+e('; '.join(f'{exam["name"]}: {exam["component"]}, {exam["weight"] if exam["weight"] is not None else "unconfigured"}%' for exam in course['exams']))+'</p>'
        if course['issues']: body+='<p class="issue">'+e(' '.join(course['issues']))+'</p>'
        body+='</th></tr><tr>'+''.join(f'<th>{h}</th>' for h in ['CO','Internal level / contribution','External level / contribution','Combined level','Target','Result'])+'</tr></thead><tbody>'
        for co in course['cos']:
            internal,external=co['components']['internal'],co['components']['external']
            pair=lambda part: f'{part["level"]} / {part["contribution"]}' if part['level'] is not None else None
            body+='<tr>'+''.join(f'<td>{e(v)}</td>' for v in [co['code'],pair(internal),pair(external),co['score'],co['target'],'Met' if co['attained'] is True else 'Below target' if co['attained'] is False else 'Not assessed'])+'</tr>'
        body+='</tbody></table></section>'
    return ('<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}body{font:12px Arial;color:#253b4f}h1{font-size:24px}h2{font-size:16px;margin:0 0 7px}table{width:100%;border-collapse:collapse;margin:12px 0}th,td{border:1px solid #dbe4ec;padding:7px;text-align:left}th{background:#eff4f7}th.course{background:white;font-weight:normal;border:none;padding:8px 0}th.course p{margin:6px 0;font-size:11px}thead{display:table-header-group}tr{break-inside:avoid}section{break-inside:avoid}.issue{color:#9b4a42}</style></head><body>'
        f'<h1>Consolidated CO Attainment</h1><p>{e(report["institute"])} · Snapshot {e(report.get("report_id"))} · {e(report["generated_at"])}</p>'
        f'<p>{e(METHOD)}</p><p>{e(selection_label(report))}</p>'+ (body or '<p>No matching courses.</p>')+'</body></html>')


# ---- Fast reading: small saved pieces instead of the whole report -------------------------------------------------------
# A saved CO report is mostly per-student rows (about 97% of it, up to tens of MB). The overview needs none of them and the
# level-wise student view needs only one course's. So when a report is built, two kinds of compressed piece are kept:
# a summary (the report without student rows) and one piece per course (that course's full row). A saved report never
# changes, so its pieces cannot go stale. Without pieces (older reports) the whole report is read as before.

SUMMARIES='report_co_summaries'
COURSE_ROWS='report_co_course_rows'
_PIECE_CACHE={}


def summary_part(report):
    return {**{k:v for k,v in report.items() if k!='courses'},
            'courses':[{k:v for k,v in c.items() if k!='_students'} for c in report.get('courses',[])]}


def _pack(value):
    import json,zlib
    from bson import Binary
    return Binary(zlib.compress(json.dumps(value,default=str,ensure_ascii=False,allow_nan=False).encode('utf-8'),6))


def _unpack(payload):
    import json,zlib
    return json.loads(zlib.decompress(bytes(payload)).decode('utf-8'))


async def keep_pieces(db,institute,report,key):
    """Called when a CO report is published. Keeping pieces is only a speed-up: a failure never fails the build."""
    from datetime import datetime,timezone
    from pymongo import UpdateOne
    try:
        rid,now=report['report_id'],datetime.now(timezone.utc)
        summary=_pack(summary_part(report))
        if len(summary)<=12*1024*1024:
            await db[SUMMARIES].update_one({'_id':rid,'institute_id':str(institute)},{'$set':{'scope_key':key,
                'payload':summary,'created_at':now}},upsert=True)
        writes=[]
        for course in report.get('courses',[]):
            body=_pack(course)
            if len(body)>12*1024*1024: continue          # that course is then read from the whole report
            writes.append(UpdateOne({'_id':f"{rid}:{course['id']}",'institute_id':str(institute)},{'$set':{'report_id':rid,
                'scope_key':key,'course':course['id'],'payload':body,'created_at':now}},upsert=True))
        for start in range(0,len(writes),50):
            await db[COURSE_ROWS].bulk_write(writes[start:start+50],ordered=False)
    except Exception:
        pass


async def _complete(db,institute,report_id,key):
    return await db['report_manifests'].find_one({'_id':report_id,'institute_id':str(institute),'report_type':KIND,
        'scope_key':key,'state':'complete'},{'_id':1})


def _cache(name,value=None):
    if value is None: return _PIECE_CACHE.get(name)
    _PIECE_CACHE[name]=value
    while len(_PIECE_CACHE)>24: _PIECE_CACHE.pop(next(iter(_PIECE_CACHE)))
    return value


async def load_summary(db,institute,report_id,key,kind=KIND):
    """Loader for read(): the report without student rows."""
    import json
    cached=_cache(('summary',str(institute),report_id,key))
    if cached is not None: return json.loads(cached)
    kept=await db[SUMMARIES].find_one({'_id':report_id,'institute_id':str(institute),'scope_key':key})
    if not kept: return summary_part(await report_store.load(db,institute,report_id,key,kind))
    if not await _complete(db,institute,report_id,key): raise HTTPException(404,'Report snapshot not found')
    value=_unpack(kept['payload'])
    _cache(('summary',str(institute),report_id,key),json.dumps(value))
    return value


async def load_course(db,institute,report_id,key,course):
    """One course's full row, student rows included, or None when that course is not in the report."""
    import json
    cached=_cache(('course',str(institute),report_id,key,course))
    if cached is not None: return json.loads(cached)
    kept=await db[COURSE_ROWS].find_one({'_id':f'{report_id}:{course}','institute_id':str(institute),'scope_key':key})
    if kept:
        if not await _complete(db,institute,report_id,key): raise HTTPException(404,'Report snapshot not found')
        row=_unpack(kept['payload'])
    else:
        row=next((r for r in (await report_store.load(db,institute,report_id,key,KIND))['courses'] if r['id']==course),None)
    if row is not None: _cache(('course',str(institute),report_id,key,course),json.dumps(row))
    return row
