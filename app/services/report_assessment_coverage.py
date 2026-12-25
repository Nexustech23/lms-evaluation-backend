"""Saved assessment design coverage, independent of student answers and attainment."""
import asyncio,hashlib,html,io,json,math
from collections import Counter,defaultdict
from datetime import datetime,timezone
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from app.services import report_credit_distribution as catalogue,report_store,report_outbox
from app.services.report_co_register import outcome_rows
from app.services.report_po_register import normal_code
from app.services.paper_version import paper_key_version
from app.services.choice_groups import validate_groups,counted_max,group_for_rows

KIND='co-assessment-coverage'
RULES='co-coverage-v2'          # change it when the rules change: saved copies made under older rules are worked out again
METHOD=('Coverage uses faculty-saved question-to-CO allocations, not answer scripts, grades or exam-level Covered CO labels. '
    'A CO is covered when at least one valid saved question allocates it positive marks. Offered marks include every '
    'optional question, so they need not equal the marks a student can earn. Optional coverage is not guaranteed student coverage. '
    'Missing, stale or invalid rubrics remain visible; not-found COs are provisional while setup needs review. '
    'Rubrics saved before paper versions were recorded are used as saved evidence, and marked as such. '
    'Course-exit surveys are not assessments of students, so they are not counted here.')

def number(value):
    try:return float(value) if type(value) in (int,float) and math.isfinite(float(value)) else None
    except (OverflowError,ValueError):return None

async def options(db,institute,programme=None,department=None,batch=None,semester=None,search='',selected=None):
    base=await catalogue.build(db,institute,programme,department,batch,semester,export=True)
    rows=base['courses']['items']
    ids=[ObjectId(r['id']) for r in rows]
    active={str(r['_id']) for r in await db['subjectDetails'].find({'_id':{'$in':ids},'institute_id':institute,
        'deleted':{'$ne':True},'is_deleted':{'$ne':True}},{'_id':1}).to_list(None)}
    rows=[r for r in rows if r['id'] in active]
    needle=search.strip().casefold()
    matches=[r for r in rows if not needle or needle in ' '.join(str(r.get(k) or '') for k in ('name','code','department','batch')).casefold()]
    result=matches[:1000]
    pinned=next((r for r in rows if r['id']==selected),None)
    if pinned and all(r['id']!=selected for r in result):result=[pinned,*result[:999]]
    fields=('id','name','code','programme','department','batch','semester')
    return {k:base[k] for k in ('filters','scope','scope_labels')}|{
        'courses':[{k:r.get(k) for k in fields} for r in result],'total':len(matches),'truncated':len(matches)>1000}

async def owned_course(db,institute,course,programme=None,department=None,batch=None,semester=None):
    if not ObjectId.is_valid(course):raise HTTPException(400,'Invalid course')
    query={'_id':ObjectId(course),'institute_id':institute,'deleted':{'$ne':True},'is_deleted':{'$ne':True}}
    for key,value in (('programme',programme),('department',department),('batch',batch)):
        if value:
            if not ObjectId.is_valid(value):raise HTTPException(400,'Invalid academic scope')
            query[key+'_id']=ObjectId(value)
    if semester is not None:query['semester']=semester
    subject=await db['subjectDetails'].find_one(query)
    if not subject:raise HTTPException(404,'Course not found in this academic scope')
    institute_doc=await db['instituteDetails'].find_one({'_id':institute})
    from app.models.institute import institute_type_of
    if not institute_doc or institute_type_of(institute_doc)!='college':raise HTTPException(403,'Reports are available for colleges only')
    return subject,institute_doc

def is_survey(exam):
    """A course-exit survey: students' opinions, not an assessment of students."""
    return exam.get('is_course_exit_summary') is True or str(exam.get('exam_type') or '').strip().upper()=='CES'

def assessment(exam,rubrics,known):
    item={'id':str(exam['_id']),'name':str(exam.get('exam_title') or exam.get('folder_name') or exam.get('exam_type') or 'Unnamed assessment'),
        'type':str(exam.get('exam_type') or 'Not specified'),'weight':number(exam.get('weightage')),
        'declared_cos':exam.get('covered_cos') if isinstance(exam.get('covered_cos'),list) else [],
        'questions':[],'issues':[],'notes':[],'status':'needs_review','paper_match':'unverified','total_marks':None,'offered_marks':None}
    if len(rubrics)!=1:
        item['issues'].append('No saved question mapping' if not rubrics else 'Multiple saved rubrics require review')
        return item
    rubric=rubrics[0];paper=exam.get('question_paper') if isinstance(exam.get('question_paper'),dict) else {}
    if exam.get('faculty_id') and rubric.get('faculty_id') and str(exam['faculty_id'])!=str(rubric['faculty_id']):
        item['issues'].append('Rubric ownership does not match this assessment');return item
    stamp=rubric.get('paper_version')
    if stamp and stamp!=paper_key_version(paper):
        item['paper_match']='stale';item['issues'].append('Saved rubric belongs to a different paper version');return item
    item['paper_match']='matched' if stamp else 'unverified'
    # An older rubric without a recorded paper version is not a fault to review; it is noted, not flagged.
    if not stamp:item['notes'].append('Saved before paper versions were recorded')
    raw=rubric.get('questionEvaluationDetails')
    if not isinstance(raw,list) or not raw:
        item['issues'].append('No saved question rows');return item
    if len(raw)>1000:
        item['issues'].append('More than 1000 saved question rows; review this assessment');return item
    expected=paper.get('no_of_questions')
    if type(expected) is int and expected>0 and expected!=len(raw):item['issues'].append('Saved question count differs from the paper question count')
    duplicate_ids=Counter(q.get('question_id') for q in raw if isinstance(q,dict) and isinstance(q.get('question_id'),str) and q.get('question_id'))
    for index,q in enumerate(raw,1):
        q=q if isinstance(q,dict) else {}
        row={'row':index,'label':str(q.get('question_label') or f'Q{index}'),'section':str(q.get('section') or ''),
            'max_marks':number(q.get('maxMarks')),'allocations':{},'issues':[],'choice':None,'part_choice':bool(q.get('partGroups'))}
        if row['max_marks'] is None or row['max_marks']<=0:row['issues'].append('Invalid question maximum')
        if q.get('question_id') is not None and not isinstance(q['question_id'],str):row['issues'].append('Invalid question identity')
        elif q.get('question_id') and duplicate_ids[q['question_id']]>1:row['issues'].append('Duplicate question identity')
        if q.get('parts') or q.get('partGroups'):
            from app.services.question_parts import validate_parts
            try:validate_parts(q.get('parts'),q.get('partGroups'),row['max_marks'])
            except (ValueError,TypeError):row['issues'].append('Question part choices or maxima need review')
        cos=q.get('cos');seen=set()
        if not isinstance(cos,list) or not cos:row['issues'].append('Question has no saved CO allocations')
        else:
            for co in cos:
                co=co if isinstance(co,dict) else {}
                code=normal_code(co.get('co_code')) if isinstance(co.get('co_code'),str) else ''
                value=number(co.get('marks'))
                if code not in known:row['issues'].append('Unknown CO '+(code or '(blank)'))
                if code in seen:row['issues'].append('Duplicate CO allocation')
                seen.add(code)
                if value is None or value<0:row['issues'].append('Invalid CO marks')
                elif code in known:row['allocations'][code]=value
            if row['max_marks'] is not None and not math.isclose(sum(row['allocations'].values()),row['max_marks'],abs_tol=1e-7):row['issues'].append('CO allocations do not total the question maximum')
        if row['issues']:row['allocations']={}
        row['issues']=list(dict.fromkeys(row['issues']));item['questions'].append(row)
    clean_maxima=[{'maxMarks':q.get('maxMarks')} if isinstance(q,dict) else {} for q in raw]
    try:
        groups=validate_groups(rubric.get('choiceGroups'),clean_maxima)
        labels=group_for_rows(groups)
        for row in item['questions']:row['choice']=labels.get(row['row'])
        counted=counted_max(clean_maxima,groups)
        total=number(rubric.get('totalMarks'));item['total_marks']=total
        if total is None or total<=0 or not math.isclose(counted,total,abs_tol=1e-7):item['issues'].append('Counted question maxima do not match the saved assessment total')
    except (ValueError,TypeError,KeyError,OverflowError):
        item['issues'].append('Question choices or maxima are invalid')
        # The required/optional status cannot be trusted when choices are invalid.
        for row in item['questions']:row['allocations']={};row['issues'].append('Assessment choices need review')
    if all(r['max_marks'] is not None and r['max_marks']>0 for r in item['questions']):item['offered_marks']=round(sum(r['max_marks'] for r in item['questions']),6)
    if any(r['issues'] for r in item['questions']):item['issues'].append('Some question mappings are missing or invalid')
    declared={normal_code(str(c)) for c in item['declared_cos']}
    mapped={code for row in item['questions'] for code,value in row['allocations'].items() if value>0}
    if mapped-declared:item['issues'].append('Question mappings include COs not listed in exam Covered COs')
    item['issues']=list(dict.fromkeys(item['issues']));item['status']='complete' if not item['issues'] else 'needs_review'
    return item

async def build(db,institute,subject,institute_doc):
    rows,co_state=outcome_rows(subject.get('co'))
    code_counts=Counter(normal_code(r['code']) for r in rows)
    known={normal_code(r['code']) for r in rows if r['code'] and code_counts[normal_code(r['code'])]==1 and not r['issues']}
    exams=await db['newsavedDocs'].find({'subject_id':{'$in':[subject['_id'],str(subject['_id'])]},
        'is_deleted':{'$ne':True},'deleted':{'$ne':True},'$or':[{'institute_id':institute},{'institute_id':{'$exists':False}}]},
        {'folder_name':1,'exam_title':1,'exam_type':1,'is_course_exit_summary':1,'weightage':1,'covered_cos':1,'faculty_id':1,'question_paper.version':1,
         'question_paper.url':1,'question_paper.fileId':1,'question_paper.no_of_questions':1}).sort('_id',1).to_list(201)
    if len(exams)>200:raise HTTPException(400,'This course has more than 200 assessments; narrow its course offering before reporting')
    surveys=sum(is_survey(e) for e in exams);exams=[e for e in exams if not is_survey(e)]
    refs=[value for e in exams for value in (e['_id'],str(e['_id']))]
    projection={'exam_id':1,'faculty_id':1,'totalMarks':1,'choiceGroups':1,'paper_version':1}
    projection.update({'questionEvaluationDetails.'+field:1 for field in ('maxMarks','cos.co_code','cos.marks',
        'question_label','question_id','section','parts.label','parts.maxMarks','partGroups')})
    rubrics=await db['evaluationDetails'].find({'exam_id':{'$in':refs},'is_deleted':{'$ne':True},'deleted':{'$ne':True},
        '$or':[{'institute_id':institute},{'institute_id':{'$exists':False}}]},projection).to_list(401) if refs else []
    if len(rubrics)>400:raise HTTPException(400,'Too many duplicate rubric records; review this course setup')
    grouped=defaultdict(list)
    for row in rubrics:grouped[str(row['exam_id'])].append(row)
    legacy=[e['_id'] for e in exams if not (e.get('question_paper') or {}).get('version') and
        any(isinstance(r.get('paper_version'),str) and r['paper_version'].startswith('legacy:') for r in grouped[str(e['_id'])])]
    if legacy:
        full=await db['newsavedDocs'].find({'_id':{'$in':legacy}},{'question_paper.text':1}).to_list(200)
        texts={str(e['_id']):(e.get('question_paper') or {}).get('text') for e in full}
        for e in exams:
            if e['_id'] in legacy:e.setdefault('question_paper',{})['text']=texts.get(str(e['_id']))
    assessments=[assessment(e,grouped[str(e['_id'])],known) for e in exams]
    complete=bool(assessments) and co_state=='documented' and all(a['status']=='complete' for a in assessments)
    cos=[]
    for co in rows:
        code=normal_code(co['code']);evidence=[]
        for a in assessments:
            for q in a['questions']:
                if code in q['allocations']:
                    evidence.append({'assessment_id':a['id'],'assessment':a['name'],'question':q['label'],'section':q['section'],
                        'marks':q['allocations'][code],'choice':q['choice'],'part_choice':q['part_choice'],'row':q['row']})
        positive=[e for e in evidence if e['marks']>0]
        cos.append({'code':co['code'],'statement':co['statement'],'issues':co['issues'],'questions':len(positive),
            'assessments':len({e['assessment_id'] for e in positive}),'marks':round(sum(e['marks'] for e in evidence),6),
            'optional_questions':sum(bool(e['choice']) or e['part_choice'] for e in positive),'evidence':evidence,
            'status':'needs_review' if co['issues'] else 'covered' if positive else 'uncovered' if complete else 'not_found'})
    covered=sum(c['status']=='covered' for c in cos)
    mapped_questions=sum(bool(q['allocations']) for a in assessments for q in a['questions'])
    context={}
    async def label(field):
        ref=subject.get(field+'_id')
        row=await db[field+'Details'].find_one({'_id':ref,'institute_id':institute},{field+'_name':1}) if ref else None
        return field,(row or {}).get(field+'_name') or 'Not specified'
    context.update(await asyncio.gather(*(label(field) for field in ('programme','department','batch'))))
    from app.services.reports_overview import institute_name_of
    return {'institute':institute_name_of(institute_doc),'generated_at':datetime.now(timezone.utc).isoformat(),
        'course':{**context,'id':str(subject['_id']),'name':subject.get('subject_name') or 'Unnamed course','code':subject.get('subject_code') or '',
            'semester':subject.get('semester')},'cos':cos,'assessments':assessments,'method':METHOD,
        'summary':{'cos':len(cos),'covered':covered,'coverage_percent':round(covered/len(cos)*100,2) if cos and mapped_questions else None,
            'assessments':len(assessments),'complete_assessments':sum(a['status']=='complete' for a in assessments),
            'questions':sum(len(a['questions']) for a in assessments),'mapped_questions':mapped_questions,
            'unmapped_questions':sum(bool(q['issues']) for a in assessments for q in a['questions']),
            'not_found':sum(c['status'] in ('uncovered','not_found','needs_review') for c in cos),'provisional':not complete,
            'excluded_surveys':surveys},'rules':RULES}

def key(institute,course,scope):return hashlib.sha256(json.dumps([str(institute),course,scope],sort_keys=True).encode()).hexdigest()

async def read(db,institute,course,programme=None,department=None,batch=None,semester=None,report_id=None):
    scope={'programme':programme,'department':department,'batch':batch,'semester':semester,'course':course}
    scope_key=key(institute,course,scope)
    if report_id:
        await owned_course(db,institute,course,programme,department,batch,semester)
        return await report_store.load(db,institute,report_id,scope_key,KIND)
    await db['report_source_revisions'].update_one({'_id':str(institute)},{'$setOnInsert':{'revision':0}},upsert=True)
    revision=await report_outbox.revision(db,institute)
    subject,inst=await owned_course(db,institute,course,programme,department,batch,semester)
    latest=await report_store.latest_id(db,institute,scope_key,KIND)
    if latest:
        saved=await report_store.load(db,institute,latest,scope_key,KIND)
        if saved['snapshot'].get('source_revision')==revision and saved.get('rules')==RULES:return saved
    result=await build(db,institute,subject,inst)
    generation=await report_store.reserve(db,institute,scope_key,scope,KIND)
    async def commit(advance,doc):
        async def publish(session):await report_outbox.fence(db,institute,revision,session);await advance(session)
        async with await db.client.start_session() as session:await session.with_transaction(publish)
    try:return await report_store.publish(db,institute,scope_key,generation,result,commit=commit,source_revision=revision,report_type=KIND)
    except report_outbox.SourceChanged:raise HTTPException(409,'Assessment setup changed while preparing coverage. Refresh this report.')

def workbook(report):
    book=Workbook();sheet=book.active;sheet.title='CO coverage'
    sheet.append(['Course',report['course']['name']]);sheet.append(['Snapshot',report['report_id']]);sheet.append(['Method',METHOD])
    sheet.append(['CO','Statement','Status','Questions with positive allocation','Assessments','Offered allocated marks','Optional questions'])
    for co in report['cos']:sheet.append([co['code'],co['statement'],co['status'],co['questions'],co['assessments'],co['marks'],co['optional_questions']])
    sheet=book.create_sheet('Question mappings');sheet.append(['Assessment','Type','Setup status','Paper match','Question','Section','Maximum','CO','Allocated marks','Choice group','Choose N','Issues'])
    for a in report['assessments']:
        if not a['questions']:sheet.append([a['name'],a['type'],a['status'],a['paper_match'],'','','','','','','','; '.join(a['issues'])])
        for q in a['questions']:
            for code,marks in (q['allocations'].items() or [('',None)]):sheet.append([a['name'],a['type'],a['status'],a['paper_match'],q['label'],q['section'],q['max_marks'],code,marks,(q['choice'] or {}).get('id') or ('Internal part choices' if q['part_choice'] else None),(q['choice'] or {}).get('answer_n'),'; '.join(q['issues']+a['issues'])])
    for sheet in book:
        sheet.freeze_panes='A2'
        for row in sheet:
            for cell in row:
                if isinstance(cell.value,str):cell.data_type='s'
    stream=io.BytesIO();book.save(stream);return stream.getvalue()

def pdf_html(report):
    e=lambda value:html.escape(str(value if value is not None else '—'))
    table=lambda headers,rows:'<table><thead><tr>'+''.join('<th>'+e(h)+'</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table>'
    body=table(['CO','Status','Questions','Assessments','Offered marks'],[[c['code'],c['status'],c['questions'],c['assessments'],c['marks']] for c in report['cos']])
    for a in report['assessments']:
        body+='<h2>'+e(a['name'])+'</h2><p>'+e('; '.join(a['issues']) or 'Complete saved mapping')+'</p>'
        body+=table(['Question','Maximum','CO allocations','Choice','Issues'],[[q['label'],q['max_marks'],'; '.join(f'{k}: {v:g}' for k,v in q['allocations'].items()),f"Choose {q['choice']['answer_n']} from {q['choice']['id']}" if q['choice'] else 'Internal part choices' if q['part_choice'] else 'Required row','; '.join(q['issues'])] for q in a['questions']])
    return '<html><head><meta charset="utf-8"><style>@page{size:A4 landscape}body{font:12px Arial;color:#233b4d}table{width:100%;border-collapse:collapse;margin:14px 0}td,th{padding:7px;border:1px solid #dce3e8;text-align:left}thead{display:table-header-group}tr{break-inside:avoid}h2{break-after:avoid}</style></head><body><h1>CO Assessment Coverage</h1><p>'+e(report['course']['name'])+' · '+e(report['institute'])+'</p><p>Snapshot '+e(report['report_id'])+' · '+e(report['generated_at'])+'</p><p>'+e(METHOD)+'</p>'+body+'</body></html>'
