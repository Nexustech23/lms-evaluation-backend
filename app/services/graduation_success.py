"""Graduation success rate per batch, from saved graduation records (or, for bulk-loaded batches, from complete semester results)."""
import hashlib
import html
import asyncio
import io
import json
from datetime import date,datetime,timedelta,timezone
from typing import Literal
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from pydantic import BaseModel,ConfigDict,Field,StrictInt
from app.services import report_store,report_outbox
from app.services.result_revision import transaction
from app.services.reports_backlog import record_access,ACCESS_LOG

KIND='graduation-success'
RULES='graduation-success-v3'
COLLECTION='graduationCohorts'
ACTIVE={'is_deleted':{'$ne':True},'deleted':{'$ne':True}}
REFERENCE='https://www.nbaind.org/files/2-SAR-UG-EG-T1_1%20August%202024_revised_Format_20240801144723.pdf'
METHOD=('Graduation rate = students who graduated by the course completion deadline ÷ students counted × 100. '
    'Students counted are everyone admitted (first year, lateral entry, multiple entry and separate division) minus students who left '
    'with an exit certificate under multiple-exit rules. Ordinary dropouts still count. '
    'The list of students must match the number admitted, and every student needs an admission type and a recorded result. '
    'The deadline date is included; a final rate appears only after that date has passed (India time). '
    '"Did not graduate" must be checked after the deadline. Batches still studying, or with missing records, have no rate yet. '
    'For a batch whose results were loaded in bulk and that has no saved records, the rate is calculated from semester results: '
    'every student in the batch is counted, the deadline is 30 June of the final year, and a student who passed every semester '
    'counts as graduated on time. Saved graduation records always replace this. '
    'This describes the recorded batch; it is not an accreditation score.')

def today():return datetime.now(timezone(timedelta(hours=5,minutes=30))).date()
def stamp():return datetime.now(timezone.utc)
def oid(value):
    if not ObjectId.is_valid(str(value)):raise HTTPException(400,'Invalid identifier')
    return ObjectId(str(value))
def digest(value):return hashlib.sha256(json.dumps(value,default=str,sort_keys=True).encode()).hexdigest()

class Model(BaseModel):model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
class Entry(Model):
    id:str=Field(pattern=r'^[a-f0-9]{32}$')
    student_id:str|None=None
    name:str=Field(min_length=1,max_length=200)
    enrollment_no:str=Field(min_length=1,max_length=100)
    roll_no:str=Field(default='',max_length=100)
    admission_route:Literal['unknown','first_year','lateral_entry','multiple_entry','separate_division']='unknown'
    admitted_on:date|None=None
    outcome:Literal['unknown','graduated','not_graduated']='unknown'
    completed_on:date|None=None
    verified_on:date|None=None
    multiple_exit:bool=False
    exit_on:date|None=None
    reference:str=Field(default='',max_length=500)
class CohortWrite(Model):
    context_token:str=Field(pattern=r'^[a-f0-9]{64}$')
    revision:StrictInt=Field(ge=0)
    expected_admissions:StrictInt|None=Field(default=None,ge=0,le=2000)
    deadline:date|None=None
    evidence_note:str=Field(default='',max_length=2000)
    members:list[Entry]=Field(default_factory=list,max_length=2000)

async def admin(db,identity):
    from app.api.routers.reports_overview import _attainment_institute
    return await _attainment_institute(identity,db)

async def metadata(db,institute,programme=None,department=None,batch=None):
    programmes,departments,batches=await asyncio.gather(
        db['programmeDetails'].find({'institute_id':institute,**ACTIVE},{'programme_name':1}).to_list(None),
        db['departmentDetails'].find({'institute_id':institute,**ACTIVE},{'department_name':1,'programme_id':1}).to_list(None),
        db['batchDetails'].find({'institute_id':institute,**ACTIVE},{'batch_name':1,'programme_id':1,'department_id':1,'start_year':1,'end_year':1}).to_list(1001))
    if len(batches)>1000:raise HTTPException(400,'Too many batch records for this report')
    for value,rows in [(programme,programmes),(department,departments),(batch,batches)]:
        if value and str(oid(value)) not in {str(r['_id']) for r in rows}:raise HTTPException(404,'Academic scope not found')
    rows=[b for b in batches if (not programme or str(b.get('programme_id'))==programme) and (not department or str(b.get('department_id'))==department) and (not batch or str(b['_id'])==batch)]
    if batch and not rows:raise HTTPException(409,'Batch does not match the selected programme/department')
    p={str(r['_id']):r.get('programme_name') or 'Programme' for r in programmes};d={str(r['_id']):r.get('department_name') or 'Department' for r in departments}
    rows=[{'id':str(r['_id']),'name':r.get('batch_name') or 'Unnamed batch','programme_id':str(r.get('programme_id')),'programme':p.get(str(r.get('programme_id')),'Not recorded'),
        'department_id':str(r.get('department_id')),'department':d.get(str(r.get('department_id')),'Not recorded')} for r in rows if str(r.get('programme_id')) in p]
    rows.sort(key=lambda r:(r['programme'],r['name'],r['id']))
    filters={'programmes':[{'id':str(r['_id']),'name':p[str(r['_id'])]} for r in programmes],
        'departments':[{'id':str(r['_id']),'name':d[str(r['_id'])],'programme_id':str(r.get('programme_id'))} for r in departments],
        'batches':[{'id':str(r['_id']),'name':r.get('batch_name') or 'Unnamed batch','programme_id':str(r.get('programme_id')),'department_id':str(r.get('department_id'))} for r in batches]}
    return rows,filters

async def context(db,identity,batch_id,session=None):
    institute=await admin(db,identity);bid=oid(batch_id)
    batch=await db['batchDetails'].find_one({'_id':bid,'institute_id':institute,**ACTIVE},session=session)
    if not batch:raise HTTPException(404,'Batch not found')
    programme=await db['programmeDetails'].find_one({'_id':batch.get('programme_id'),'institute_id':institute,**ACTIVE},session=session)
    if not programme:raise HTTPException(404,'Programme not found')
    token=digest({k:batch.get(k) for k in ('programme_id','department_id','start_year','end_year','batch_name')}|{'programme':programme.get('programme_name')})
    ledger=await db[COLLECTION].find_one({'_id':bid,'institute_id':institute},session=session)
    return institute,batch,programme,token,ledger

async def editor(db,identity,batch_id):
    institute,batch,programme,token,ledger=await context(db,identity,batch_id)
    # Convenience roster only. It is never silently treated as the admission denominator.
    subjects=await db['subjectDetails'].find({'institute_id':institute,'programme_id':programme['_id'],**ACTIVE},{'batch_id':1}).to_list(5001)
    if len(subjects)>5000:raise HTTPException(400,'Programme course catalogue exceeds the cohort roster limit')
    subject_batches={str(r['_id']):str(r.get('batch_id')) for r in subjects}
    target=[r['_id'] for r in subjects if str(r.get('batch_id'))==str(batch['_id'])]
    relations=await db['StudentSubjectRelationModel'].find({'subject_id':{'$in':target+[str(i) for i in target]},**ACTIVE}, {'student_id':1}).to_list(100001)
    if len(relations)>100000:raise HTTPException(400,'Course enrolment roster exceeds the cohort editor limit')
    refs=list({oid(r['student_id']) for r in relations if ObjectId.is_valid(str(r.get('student_id')))})
    students=await db['studentDetails'].find({'institute_id':institute,'programme_id':programme['_id'],**ACTIVE,
        '$or':[{'batch_id':{'$in':[batch['_id'],str(batch['_id'])]}},{'_id':{'$in':refs}}]},
        {'name':1,'roll_no':1,'enrollment_no':1,'user_id':1,'batch_id':1}).to_list(2001)
    if len(students)>2000:raise HTTPException(400,'Batch roster exceeds the cohort editor limit')
    missing=[r['_id'] for r in students if not r.get('batch_id')]
    memberships={str(i):set() for i in missing}
    if missing:
        all_relations=await db['StudentSubjectRelationModel'].find({'student_id':{'$in':missing+[str(i) for i in missing]},**ACTIVE}, {'subject_id':1,'student_id':1}).to_list(100001)
        if len(all_relations)>100000:raise HTTPException(400,'Course enrolment roster exceeds the cohort editor limit')
        for relation in all_relations:
            sid=str(relation.get('student_id'));bid=subject_batches.get(str(relation.get('subject_id')))
            if sid in memberships and bid and bid!='None':memberships[sid].add(bid)
    students=[r for r in students if str(r.get('batch_id'))==str(batch['_id']) or not r.get('batch_id') and memberships.get(str(r['_id']))=={str(batch['_id'])}]
    users={str(u['_id']):u for u in await db['users'].find({'_id':{'$in':[s['user_id'] for s in students if isinstance(s.get('user_id'),ObjectId)]}}, {'name':1,'fullName':1}).to_list(None)}
    candidates=[{'student_id':str(s['_id']),'name':s.get('name') or users.get(str(s.get('user_id')),{}).get('fullName') or users.get(str(s.get('user_id')),{}).get('name') or 'Name not recorded',
        'enrollment_no':str(s.get('enrollment_no') or ''),'roll_no':str(s.get('roll_no') or '')} for s in students]
    from app.services import semester_comparison as semesters
    chosen={'id':str(batch['_id']),'programme_id':str(programme['_id']),'department_id':str(batch.get('department_id')),'name':batch.get('batch_name') or 'Batch'}
    source=await semesters.inputs(db,institute,chosen);total=source[4].get('total_semesters');hints={}
    for st in semesters.compose(chosen,*source)['_students']:
        h=st['history'];complete=type(total) is int and len(h)==total and all(x['status'] in ('passed','failed') and not x['issues'] for x in h)
        hints[st['id']]='incomplete' if not complete else 'has_failures' if any(x['status']=='failed' for x in h) else 'all_passed'
    for c in candidates:c['results']=hints.get(c['student_id'],'incomplete')
    suggested=deadline_for(batch.get('end_year'))
    await record_access(db,institute,identity['user_id'],'view',KIND,{'batch':str(batch['_id'])},'cohort editor',len((ledger or {}).get('members',[])))
    return {'context_token':token,'batch':{'id':str(batch['_id']),'name':batch.get('batch_name') or 'Batch','programme':programme.get('programme_name') or 'Programme'},
        'candidates':candidates,'cohort':json.loads(json.dumps(ledger,default=str)) if ledger else None,'as_of':today().isoformat(),'method':METHOD,'reference':REFERENCE,
        'suggested_deadline':suggested.isoformat() if suggested else None}

def validate(payload):
    ids=[m.id for m in payload.members];enroll=[m.enrollment_no.casefold() for m in payload.members]
    if len(set(ids))!=len(ids) or len(set(enroll))!=len(enroll):raise HTTPException(422,'Duplicate cohort record or enrollment number')
    linked=[m.student_id for m in payload.members if m.student_id]
    if len(set(linked))!=len(linked):raise HTTPException(422,'A linked student appears more than once')
    for m in payload.members:
        if m.student_id:oid(m.student_id)
        for value in (m.admitted_on,m.completed_on,m.verified_on,m.exit_on):
            if value and value>today():raise HTTPException(422,'Admission, completion, verification and exit dates cannot be in the future')
        if m.admitted_on and m.completed_on and m.completed_on<m.admitted_on:raise HTTPException(422,'Completion precedes admission')
        if m.outcome!='graduated' and m.completed_on:raise HTTPException(422,'Completion date requires a graduated outcome')
        if m.exit_on and not m.multiple_exit:raise HTTPException(422,'Exit date requires a documented multiple-entry exit')
        if m.admitted_on and m.exit_on and m.exit_on<m.admitted_on:raise HTTPException(422,'Exit precedes admission')

async def save(db,identity,batch_id,payload):
    validate(payload)
    async def operation(session):
        institute,batch,programme,token,old=await context(db,identity,batch_id,session)
        if token!=payload.context_token:raise HTTPException(409,'Batch context changed. Reload the editor.')
        if payload.revision!=(old or {}).get('revision',0):raise HTTPException(409,'Cohort changed. Reload before saving.')
        refs=[oid(m.student_id) for m in payload.members if m.student_id]
        owned=await db['studentDetails'].find({'_id':{'$in':refs},'institute_id':institute,'programme_id':programme['_id']},{'_id':1},session=session).to_list(None)
        if len(owned)!=len(refs):raise HTTPException(422,'Linked students must belong to this institute and programme')
        guard=await db['batchDetails'].update_one({'_id':batch['_id'],'institute_id':institute,**ACTIVE,
            **{k:batch[k] if k in batch else {'$exists':False} for k in ('programme_id','department_id','batch_name','start_year','end_year')}},
            {'$inc':{'graduation_write_revision':1}},session=session)
        if guard.matched_count!=1:raise HTTPException(409,'Batch changed while saving')
        doc={**payload.model_dump(mode='json',exclude={'context_token'}),'_id':batch['_id'],'institute_id':institute,'programme_id':programme['_id'],
            'revision':payload.revision+1,'updated_at':stamp(),'updated_by':identity['user_id']}
        if len(json.dumps(doc,default=str).encode())>2000000:raise HTTPException(400,'Cohort record exceeds the size limit')
        if old:
            result=await db[COLLECTION].replace_one({'_id':batch['_id'],'institute_id':institute,'revision':payload.revision},doc,session=session)
            if result.matched_count!=1:raise HTTPException(409,'Cohort changed while saving')
        else:await db[COLLECTION].insert_one(doc,session=session)
        await db['graduation_source_revisions'].update_one({'_id':str(institute)},{'$inc':{'revision':1}},upsert=True,session=session)
        await db[ACCESS_LOG].insert_one({'institute_id':institute,'user_id':oid(identity['user_id']),'action':'update','report':KIND,
            'scope':{'batch':str(batch['_id']),'revision':doc['revision']},'segment':'cohort ledger','rows':len(payload.members),'at':stamp()},session=session)
        return {'revision':doc['revision']}
    return await transaction(db,operation)

def deadline_for(end_year):
    return date(end_year,6,30) if type(end_year) is int and 1900<=end_year<=2200 else None


async def automatic(db,institute,row,end_year):
    """Records built from complete semester results, only for a batch whose results were all loaded in bulk. Never saved."""
    from app.services import semester_comparison as semesters
    deadline=deadline_for(end_year);bid=oid(row['id']);ids=[bid,str(bid)]
    if not deadline:return None
    real,any_result=await asyncio.gather(
        db['academic_transcripts'].find_one({'institute_id':institute,'batch_id':{'$in':ids},**ACTIVE,
            '$or':[{'demo_seed':{'$exists':False}},{'demo_seed.synthetic':{'$ne':True}}]},{'_id':1}),
        db['academic_transcripts'].find_one({'institute_id':institute,'batch_id':{'$in':ids},**ACTIVE},{'_id':1}))
    if real or not any_result:return None
    chosen={'id':row['id'],'programme_id':row['programme_id'],'department_id':row['department_id'],'name':row['name']}
    source=await semesters.inputs(db,institute,chosen);total=source[4].get('total_semesters')
    members=[]
    for st in semesters.compose(chosen,*source)['_students']:
        history=st['history']
        passed=type(total) is int and len(history)==total and all(h['status']=='passed' and not h['issues'] for h in history)
        members.append({'id':hashlib.md5(f"{row['id']}:{st['id']}".encode()).hexdigest(),'student_id':st['id'],'name':st['name'],
            'enrollment_no':st['enrollment'] or st['roll'] or st['id'],'roll_no':st['roll'] or '','admission_route':'first_year','admitted_on':None,
            'outcome':'graduated' if passed else 'not_graduated','completed_on':deadline.isoformat() if passed else None,
            'verified_on':None if passed else (deadline+timedelta(days=1)).isoformat(),'multiple_exit':False,'exit_on':None,'reference':'Semester results'})
    return {'members':members,'expected_admissions':len(members),'deadline':deadline.isoformat(),'evidence_note':'Semester results','revision':0,'automatic':True}


def calculate(ledger,as_of):
    counts={k:0 for k in ('on_time','late','not_graduated','unknown','excluded')};routes={k:0 for k in ('first_year','lateral_entry','multiple_entry','separate_division','unknown')}
    issues=[];details=[];members=(ledger or {}).get('members',[]);deadline=date.fromisoformat(ledger['deadline']) if ledger and ledger.get('deadline') else None
    expected=(ledger or {}).get('expected_admissions')
    if not ledger:issues.append('No graduation records saved for this batch.')
    if expected is None:issues.append('Enter how many students were admitted (from the admission register).')
    elif expected!=len(members):issues.append(f'{expected} students admitted, but {len(members)} are listed; the two must match.')
    if deadline is None:issues.append('Enter the course completion deadline.')
    if not (ledger or {}).get('evidence_note','').strip() and not all(m.get('reference','').strip() for m in members):issues.append('Add a reference, for example the result notification number.')
    for m in members:
        route=m.get('admission_route','unknown');routes[route]+=1;reference=m.get('reference') or (ledger or {}).get('evidence_note')
        state='unknown';reason='Outcome or evidence is incomplete.'
        if route=='unknown':issues.append('Some students have no admission type (first year, lateral entry and so on).')
        if m.get('multiple_exit'):
            exit_on=date.fromisoformat(m['exit_on']) if m.get('exit_on') else None
            if exit_on and deadline and exit_on<=deadline and exit_on<=as_of and reference:
                state='excluded';reason='Documented multiple-entry exit; excluded from numerator and denominator.'
            else:issues.append('A student who left with an exit certificate needs an exit date and a reference.');reason='Exit exclusion is not yet supported by evidence.'
        elif deadline and reference and m.get('outcome')=='graduated' and m.get('completed_on'):
            completed=date.fromisoformat(m['completed_on'])
            if completed<=as_of:state='on_time' if completed<=deadline else 'late';reason='Completion date compared with the saved deadline.'
        elif deadline and reference and m.get('outcome')=='not_graduated' and m.get('verified_on'):
            verified=date.fromisoformat(m['verified_on'])
            if deadline<verified<=as_of:state='not_graduated';reason='Not graduated, verified after the deadline.'
            else:reason='Non-completion must be re-verified after the deadline.'
        counts[state]+=1;details.append({**m,'classification':state,'reason':reason})
    denominator=len(members)-counts['excluded']
    if counts['unknown']:issues.append('Some students have no graduation result recorded.')
    if deadline and deadline>=as_of:
        state='ongoing'
        # A calculated batch that is still studying has nothing to record yet.
        if (ledger or {}).get('automatic'):issues=[]
    elif issues:state='needs_data'
    elif denominator==0:state='empty'
    else:state='ready'
    return {'status':state,'rate':round(counts['on_time']/denominator*100,2) if state=='ready' else None,
        'admissions':len(members),'expected_admissions':expected,'denominator':denominator,'counts':counts,'routes':routes,
        'deadline':deadline.isoformat() if deadline else None,'issues':list(dict.fromkeys(issues)),'_members':details,'revision':(ledger or {}).get('revision',0),
        'automatic':bool((ledger or {}).get('automatic'))}

async def read(db,identity,programme=None,department=None,batch=None,report_id=None):
    institute=await admin(db,identity);scope={k:str(oid(v)) if v else None for k,v in [('programme',programme),('department',department),('batch',batch)]}
    key=digest([str(institute),scope,RULES])
    if report_id:
        await metadata(db,institute,**scope)
        return await report_store.load(db,institute,report_id,key,KIND)
    await db['report_source_revisions'].update_one({'_id':str(institute)},{'$setOnInsert':{'revision':0}},upsert=True)
    await db['graduation_source_revisions'].update_one({'_id':str(institute)},{'$setOnInsert':{'revision':0}},upsert=True)
    global_revision=await report_outbox.revision(db,institute)
    seq=(await db['graduation_source_revisions'].find_one({'_id':str(institute)}))['revision'];as_of=today()
    rows,filters=await metadata(db,institute,**scope);fingerprint=digest([rows,filters])
    old=await report_store.latest_id(db,institute,key,KIND)
    if old:
        saved=await report_store.load(db,institute,old,key,KIND)
        if saved['snapshot']['source_revision']==global_revision and saved.get('cohort_revision')==seq and saved.get('metadata_token')==fingerprint and saved['as_of']==as_of.isoformat():return saved
    ledgers={str(r['_id']):r for r in await db[COLLECTION].find({'_id':{'$in':[oid(r['id']) for r in rows]},'institute_id':institute}).to_list(None)}
    missing=[r for r in rows if r['id'] not in ledgers]
    if missing:
        years={str(b['_id']):b.get('end_year') for b in await db['batchDetails'].find({'_id':{'$in':[oid(r['id']) for r in missing]},'institute_id':institute},{'end_year':1}).to_list(None)}
        built=await asyncio.gather(*(automatic(db,institute,r,years.get(r['id'])) for r in missing))
        ledgers.update({r['id']:l for r,l in zip(missing,built) if l})
    if sum(len(r.get('members',[])) for r in ledgers.values())>20000:raise HTTPException(400,'Choose a smaller programme or batch scope')
    report={'institute':'Graduation cohort register','generated_at':stamp().isoformat(),'scope':scope,'as_of':as_of.isoformat(),'filters':filters,
        'cohort_revision':seq,'metadata_token':fingerprint,'method':METHOD,'reference':REFERENCE,
        'batches':[{**r,**calculate(ledgers.get(r['id']),as_of)} for r in rows]}
    generation=await report_store.reserve(db,institute,key,scope,KIND)
    async def commit(advance,doc):
        async def publish(session):
            await report_outbox.fence(db,institute,global_revision,session)
            result=await db['graduation_source_revisions'].update_one({'_id':str(institute),'revision':seq},{'$inc':{'publication_fence':1}},session=session)
            if result.matched_count!=1:raise report_outbox.SourceChanged()
            await advance(session)
        await transaction(db,publish)
    try:return await report_store.publish(db,institute,key,generation,report,commit=commit,source_revision=global_revision,report_type=KIND)
    except report_outbox.SourceChanged:raise HTTPException(409,'Cohort data changed. Refresh this report.')

def view(report):
    rows=[{k:v for k,v in r.items() if k!='_members'} for r in report['batches']];ready=[r for r in rows if r['status']=='ready']
    total=sum(r['denominator'] for r in ready);success=sum(r['counts']['on_time'] for r in ready)
    return {k:v for k,v in report.items() if k!='batches'}|{'batches':rows,'summary':{'cohorts':len(rows),'ready':len(ready),
        'needs_data':sum(r['status']=='needs_data' for r in rows),'ongoing':sum(r['status']=='ongoing' for r in rows),
        'on_time':success,'denominator':total,'weighted_rate':round(success/total*100,2) if total else None}}

def workbook(report):
    book=Workbook();sheet=book.active;sheet.title='Cohort success'
    sheet.append(['Programme','Batch','Status','Deadline','Students listed','Students admitted','Students counted','On time','Late','Did not graduate on time','Not recorded','Left with exit certificate','Graduation rate %','What is missing'])
    detail=book.create_sheet('Student evidence');detail.append(['Batch','Name','Enrollment','Roll','Admission route','Admitted on','Outcome','Completion date','Verified on','Multiple-entry exit','Exit date','Reference','Classification','Reason'])
    for r in report['batches']:
        c=r['counts'];sheet.append([r['programme'],r['name'],r['status'],r['deadline'],r['admissions'],r['expected_admissions'],r['denominator'],c['on_time'],c['late'],c['not_graduated'],c['unknown'],c['excluded'],r['rate'],'; '.join(r['issues'])])
        for m in r['_members']:detail.append([r['name'],m['name'],m['enrollment_no'],m.get('roll_no'),m['admission_route'],m.get('admitted_on'),m['outcome'],m.get('completed_on'),m.get('verified_on'),m.get('multiple_exit'),m.get('exit_on'),m.get('reference'),m['classification'],m['reason']])
    info=book.create_sheet('Report info')
    for k,v in [('Snapshot',report['report_id']),('As of (India)',report['as_of']),('Method',METHOD),('Reference template',REFERENCE)]:info.append([k,v])
    for sheet in book:
        sheet.freeze_panes='A2'
        for row in sheet:
            for cell in row:
                if isinstance(cell.value,str):cell.data_type='s'
        for col in sheet.columns:sheet.column_dimensions[col[0].column_letter].width=25
    stream=io.BytesIO();book.save(stream);return stream.getvalue()

def pdf_html(report):
    e=lambda v:html.escape(str(v if v is not None and v!='' else '—'));body=''
    labels={'ready':'Ready','needs_data':'Needs records','ongoing':'Still studying','empty':'No students counted',
        'on_time':'Graduated on time','late':'Graduated late','not_graduated':'Did not graduate on time',
        'unknown':'Not recorded','excluded':'Left with an exit certificate'}
    for r in report['batches']:
        rate=f'{r["rate"]}%' if r['rate'] is not None else 'Not available'
        body+=f'<h2>{e(r["name"])} · {e(r["programme"])}</h2><p>Deadline: {e(r["deadline"])}. Status: {e(labels.get(r["status"],r["status"]))}. Graduation rate: {e(rate)}. Graduated on time: {r["counts"]["on_time"]} of {r["denominator"]} students counted.</p>'
        if r['issues']:body+='<p>'+e('; '.join(r['issues']))+'</p>'
        body+='<table><thead><tr><th>Student / enrollment / roll</th><th>Entry</th><th>Completion / verification</th><th>Classification</th></tr></thead><tbody>'
        for m in r['_members']:body+='<tr>'+''.join(f'<td>{e(v)}</td>' for v in [m['name']+' / '+m['enrollment_no']+' / '+m.get('roll_no',''),m['admission_route'].replace('_',' ').title(),m.get('completed_on') or m.get('verified_on'),labels.get(m['classification'],m['classification'])])+'</tr>'
        body+='</tbody></table>'
    return '<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}body{font:11px Arial;color:#253e50}h2{break-after:avoid}table{width:100%;border-collapse:collapse;margin:12px 0}th,td{padding:7px;border:1px solid #d7e2e9;text-align:left}thead{display:table-header-group;background:#eff4f7}tr{break-inside:avoid}p{line-height:1.6}</style></head><body>'+f'<h1>Graduation Success Rate</h1><p>As of {e(report["as_of"])} (India) · Snapshot {e(report["report_id"])}</p><p>{e(METHOD)}</p>'+ (body or '<p>No cohorts in this scope.</p>')+'</body></html>'
