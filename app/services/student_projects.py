"""Course-scoped project allocation, individual assessment and frozen reporting.

Project results are separate from exam/transcript marks: no silent double counting.
"""
import asyncio
import hashlib
import html
import io
import json
import math
from collections import Counter
from datetime import date, datetime, timezone
from typing import Literal

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, field_validator

from app.api.subject_access import require_subject_report_access
from app.models.institute import institute_type_of
from app.services import report_store, report_outbox
from app.services.result_revision import transaction
from app.services.reports_backlog import record_access

COLLECTION='studentProjects'
KIND='student-projects'
ACTIVE={'is_deleted':{'$ne':True},'deleted':{'$ne':True}}
METHOD=('Project allocation, rubric and individual marks are faculty-entered records. '
    'Each milestone percentage = obtained criterion marks / maximum criterion marks × 100. '
    'Student total % = sum(milestone percentage × saved milestone weight / 100); weights must total 100%. '
    'Student CO % uses the same weighted calculation over milestones assessing that CO, '
    'normalised only over their planned weights. Missing required marks remain unknown, never zero. '
    'Team mean includes fully evaluated members only and shows its coverage. '
    'These project results do not automatically change examination marks, transcripts or institutional PO attainment.')


class Model(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True,allow_inf_nan=False)


class Criterion(Model):
    id:str=Field(pattern=r'^[A-Za-z0-9_-]{1,40}$')
    label:str=Field(min_length=1,max_length=250)
    max_marks:StrictInt|StrictFloat=Field(gt=0,le=10000)
    co_code:str=Field(min_length=1,max_length=80)


class Milestone(Model):
    id:str=Field(pattern=r'^[A-Za-z0-9_-]{1,40}$')
    label:str=Field(min_length=1,max_length=250)
    weight:StrictInt|StrictFloat=Field(gt=0,le=100)
    criteria:list[Criterion]=Field(min_length=1,max_length=20)


class Mark(Model):
    student_id:str
    milestone_id:str
    criterion_id:str
    marks:StrictInt|StrictFloat=Field(ge=0,le=10000)


class ProjectWrite(Model):
    client_id:str=Field(pattern=r'^[a-f0-9]{32}$')
    context_token:str=Field(pattern=r'^[a-f0-9]{64}$')
    revision:int=Field(ge=0)
    title:str=Field(min_length=1,max_length=300)
    kind:Literal['project','dissertation']='project'
    team_name:str=Field(default='',max_length=150)
    guide_id:str
    member_ids:list[str]=Field(min_length=1,max_length=30)
    start_date:date|None=None
    due_date:date|None=None
    milestones:list[Milestone]=Field(default_factory=list,max_length=20)
    marks:list[Mark]=Field(default_factory=list,max_length=10000)
    note:str=Field(default='',max_length=2000)

    @field_validator('member_ids')
    @classmethod
    def unique_members(cls,value):
        if len(set(value))!=len(value):raise ValueError('Students must be unique')
        return value


def oid(value):
    if not ObjectId.is_valid(str(value)):raise HTTPException(400,'Invalid record identifier')
    return ObjectId(str(value))


def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,default=str,ensure_ascii=False).encode()).hexdigest()


async def ensure_indexes(db):
    await db[COLLECTION].create_index([('institute_id',1),('subject_id',1),('is_deleted',1)])
    await db[COLLECTION].create_index([('institute_id',1),('subject_id',1),('client_id',1)],unique=True)


async def courses(db,identity):
    from app.api.deps import get_current_user_and_faculty_details
    if identity.get('role')==2:
        institute=await db['instituteDetails'].find_one({'user_id':oid(identity['user_id']),**ACTIVE})
        if not institute:raise HTTPException(404,'Institute not found')
        query={'institute_id':institute['_id'],**ACTIVE}
    elif identity.get('role')==3:
        _,fid,error=await get_current_user_and_faculty_details(identity,db)
        if error:raise HTTPException(error[1],error[0])
        faculty=await db['facultyDetails'].find_one({'_id':fid,**ACTIVE})
        if not faculty:raise HTTPException(404,'Faculty not found')
        institute=await db['instituteDetails'].find_one({'_id':faculty.get('institute_id'),**ACTIVE})
        query={'institute_id':(institute or {}).get('_id'),'faculty_id':fid,**ACTIVE}
    else:raise HTTPException(403,'Access denied')
    if not institute or institute_type_of(institute)!='college':raise HTTPException(403,'Available for college accounts')
    rows=await db['subjectDetails'].find(query,{'subject_name':1,'subject_code':1,'semester':1,'batch_id':1,'department_id':1}).sort('subject_name',1).to_list(1001)
    if len(rows)>1000:raise HTTPException(400,'More than 1000 course offerings; narrow your faculty assignment before using this register')
    refs=[r.get('batch_id') for r in rows if r.get('batch_id')]
    named,saved=await asyncio.gather(
        db['batchDetails'].find({'_id':{'$in':refs},'institute_id':institute['_id']},{'batch_name':1}).to_list(None),
        db[COLLECTION].find({'institute_id':institute['_id'],'subject_id':{'$in':[r['_id'] for r in rows]},'is_deleted':{'$ne':True}},{'subject_id':1}).to_list(None))
    batches={str(r['_id']):r.get('batch_name','') for r in named}
    # How many projects each offering has, so the page can open on one that has some.
    counts=Counter(str(p['subject_id']) for p in saved)
    return [{'id':str(r['_id']),'name':r.get('subject_name') or 'Unnamed course','code':r.get('subject_code') or '',
        'batch':batches.get(str(r.get('batch_id')),''),'semester':r.get('semester'),'projects':counts[str(r['_id'])]} for r in rows]


async def context(db,identity,subject_id,session=None):
    subject=await require_subject_report_access(identity,db,subject_id)
    if subject.get('deleted'):raise HTTPException(404,'Course not found')
    institute=await db['instituteDetails'].find_one({'_id':oid(subject.get('institute_id')),**ACTIVE},session=session)
    if not institute or institute_type_of(institute)!='college':raise HTTPException(403,'Available for college accounts')
    if identity.get('role')==3 and not await db['facultyDetails'].find_one({'user_id':oid(identity['user_id']),'institute_id':institute['_id'],**ACTIVE},session=session):
        raise HTTPException(403,'Active faculty access is required')
    lookups=(lambda:db['programmeDetails'].find_one({'_id':oid(subject.get('programme_id')),'institute_id':institute['_id'],**ACTIVE},session=session),
        lambda:db['StudentSubjectRelationModel'].find({'subject_id':{'$in':[subject['_id'],str(subject['_id'])]},**ACTIVE},session=session).to_list(3001),
        lambda:db['facultyDetails'].find({'institute_id':institute['_id'],**ACTIVE},session=session).to_list(2001))
    if session is None:programme,relations,faculty=await asyncio.gather(*(call() for call in lookups))
    else:programme,relations,faculty=[await call() for call in lookups]   # one session cannot run queries side by side
    if not programme:raise HTTPException(404,'Programme not found')
    if len(relations)>3000:raise HTTPException(400,'Course roster exceeds the project register limit')
    refs=[oid(r['student_id']) for r in relations if ObjectId.is_valid(str(r.get('student_id')))]
    students=await db['studentDetails'].find({'_id':{'$in':refs},'institute_id':institute['_id'],'programme_id':subject['programme_id'],**ACTIVE},session=session).to_list(2001)
    students=[s for s in students if not subject.get('batch_id') or str(s.get('batch_id'))==str(subject['batch_id'])]
    if len(students)>2000:raise HTTPException(400,'Course roster exceeds the project register limit')
    if len(faculty)>2000:raise HTTPException(400,'Faculty list exceeds the project register limit')
    user_ids=[oid(r['user_id']) for r in students+faculty if ObjectId.is_valid(str(r.get('user_id')))]
    users={str(u['_id']):u for u in await db['users'].find({'_id':{'$in':user_ids},**ACTIVE},{'name':1,'fullName':1,'full_name':1},session=session).to_list(None)}
    def name(row):
        user=users.get(str(row.get('user_id')),{})
        return str(row.get('name') or row.get('fullName') or user.get('fullName') or user.get('full_name') or user.get('name') or 'Name not recorded')
    roster=[{'id':str(s['_id']),'name':name(s),'roll_no':str(s.get('roll_no') or ''),'enrollment_no':str(s.get('enrollment_no') or '')} for s in students]
    guides=[{'id':str(f['_id']),'name':name(f)} for f in faculty]
    raw_cos=subject.get('co') or []
    cos=[{'code':str(c.get('co_code') or '').strip(),'description':str(c.get('description') or '')} for c in raw_cos if isinstance(c,dict)] if isinstance(raw_cos,list) else []
    batch=await db['batchDetails'].find_one({'_id':subject.get('batch_id'),'institute_id':institute['_id']},{'batch_name':1},session=session) if subject.get('batch_id') else None
    roster.sort(key=lambda r:r['id']);guides.sort(key=lambda r:r['id'])
    token=digest({'faculty':subject.get('faculty_id'),'programme':subject.get('programme_id'),'batch':subject.get('batch_id'),'co':cos,'roster':roster,'guides':guides})
    public={'course':{'id':str(subject['_id']),'name':subject.get('subject_name') or 'Unnamed course','code':subject.get('subject_code') or '',
        'batch':(batch or {}).get('batch_name') or 'Not recorded','programme':programme.get('programme_name') or '', 'semester':subject.get('semester')},
        'students':roster,'guides':guides,'cos':cos,'context_token':token,'method':METHOD}
    return subject,public


def validate(payload,ctx):
    if payload.context_token!=ctx['context_token']:raise HTTPException(409,'Course outcomes or allocation choices changed. Reload before saving.')
    if payload.guide_id not in {f['id'] for f in ctx['guides']}:raise HTTPException(422,'Select an active guide in this institute')
    if not set(payload.member_ids).issubset({s['id'] for s in ctx['students']}):raise HTTPException(422,'Every member must be an active student enrolled in this course and batch')
    if payload.start_date and payload.due_date and payload.due_date<payload.start_date:raise HTTPException(422,'Due date precedes start date')
    codes=[c['code'] for c in ctx['cos']]
    if payload.milestones and (not codes or any(not c for c in codes) or len({c.casefold() for c in codes})!=len(codes)):
        raise HTTPException(422,'Correct course CO definitions before mapping a project rubric')
    if payload.milestones and not math.isclose(sum(m.weight for m in payload.milestones),100,abs_tol=.001):raise HTTPException(422,'Milestone weights must total 100%')
    if len({m.id for m in payload.milestones})!=len(payload.milestones):raise HTTPException(422,'Milestone IDs must be unique')
    allowed={}
    for m in payload.milestones:
        if len({c.id for c in m.criteria})!=len(m.criteria):raise HTTPException(422,'Criterion IDs must be unique within each milestone')
        for c in m.criteria:
            if c.co_code not in codes:raise HTTPException(422,'Rubric references an undefined course outcome')
            allowed[m.id,c.id]=c.max_marks
    seen=set()
    for mark in payload.marks:
        key=(mark.student_id,mark.milestone_id,mark.criterion_id)
        if key in seen or mark.student_id not in payload.member_ids or (mark.milestone_id,mark.criterion_id) not in allowed:
            raise HTTPException(422,'Marks reference a duplicate or unknown student, milestone or criterion')
        if mark.marks>allowed[mark.milestone_id,mark.criterion_id]:raise HTTPException(422,'Marks exceed the criterion maximum')
        seen.add(key)


def calculate(project):
    plan=project.get('milestones') or [];marks={(m['student_id'],m['milestone_id'],m['criterion_id']):m['marks'] for m in project.get('marks',[])}
    codes=sorted({c['co_code'] for m in plan for c in m['criteria']}|{c['code'] for c in project.get('outcome_definitions',[]) if c.get('code')})
    results=[]
    for sid in project['member_ids']:
        parts=[];cos={}
        for m in plan:
            keys=[(sid,m['id'],c['id']) for c in m['criteria']]
            complete=all(k in marks for k in keys)
            parts.append({'id':m['id'],'label':m['label'],'weight':m['weight'],
                'percent':sum(marks[k] for k in keys)/sum(c['max_marks'] for c in m['criteria'])*100 if complete else None})
        total=round(sum(p['percent']*p['weight']/100 for p in parts),2) if parts and all(p['percent'] is not None for p in parts) else None
        for part in parts:
            if part['percent'] is not None:part['percent']=round(part['percent'],4)
        for code in codes:
            assessed=[(m,[c for c in m['criteria'] if c['co_code']==code]) for m in plan if any(c['co_code']==code for c in m['criteria'])]
            complete=all((sid,m['id'],c['id']) in marks for m,criteria in assessed for c in criteria)
            cos[code]=round(sum(m['weight']*sum(marks[sid,m['id'],c['id']] for c in criteria)/sum(c['max_marks'] for c in criteria)*100 for m,criteria in assessed)/sum(m['weight'] for m,_ in assessed),2) if complete and assessed else None
        results.append({'student_id':sid,'percent':total,'milestones':parts,'cos':cos})
    complete=[r['percent'] for r in results if r['percent'] is not None]
    return {'students':results,'evaluated':len(complete),'members':len(results),
        'team_mean':round(sum(complete)/len(complete),2) if complete else None,
        'status':'allocated' if not plan else 'evaluated' if len(complete)==len(results) else 'in_progress'}


async def save(db,identity,subject_id,payload,project_id=None):
    async def operation(session):
        subject,ctx=await context(db,identity,subject_id,session)
        validate(payload,ctx)
        institute=subject['institute_id'];pid=oid(project_id) if project_id else ObjectId()
        fingerprint=digest(payload.model_dump(mode='json',exclude={'context_token','revision'}))
        if not project_id:
            replay=await db[COLLECTION].find_one({'institute_id':institute,'subject_id':subject['_id'],'client_id':payload.client_id},session=session)
            if replay:
                if replay.get('request_fingerprint')!=fingerprint:raise HTTPException(409,'This allocation was already saved. Reload the register before editing.')
                return str(replay['_id'])
        previous=await db[COLLECTION].find_one({'_id':pid,'institute_id':institute,'subject_id':subject['_id'],'is_deleted':{'$ne':True}},session=session)
        if project_id and not previous:raise HTTPException(404,'Project not found')
        if payload.revision!=(previous or {}).get('revision',0):raise HTTPException(409,'Project changed. Reload before saving.')
        if previous and payload.client_id!=previous['client_id']:raise HTTPException(409,'Project identity cannot be changed')
        if not project_id and await db[COLLECTION].count_documents({'institute_id':institute,'subject_id':subject['_id'],'is_deleted':{'$ne':True}},session=session)>=200:
            raise HTTPException(400,'Course has reached its 200-project limit')
        # Conflict with a concurrent course reassignment, deletion or CO edit.
        guard={k:subject[k] if k in subject else {'$exists':False} for k in ('faculty_id','programme_id','batch_id','co')}
        result=await db['subjectDetails'].update_one({'_id':subject['_id'],'institute_id':institute,**ACTIVE,**guard},
            {'$inc':{'project_write_revision':1}},session=session)
        if result.matched_count!=1:raise HTTPException(409,'Course changed. Reload before saving.')
        body=payload.model_dump(mode='json',exclude={'context_token','revision'})
        stamp=datetime.now(timezone.utc)
        record={**body,'_id':pid,'subject_id':subject['_id'],'institute_id':institute,'revision':payload.revision+1,
            'outcome_definitions':ctx['cos'],'updated_at':stamp,'updated_by':identity['user_id'],
            'created_at':(previous or {}).get('created_at',stamp),'created_by':(previous or {}).get('created_by',identity['user_id']),'is_deleted':False}
        record['request_fingerprint']=(previous or {}).get('request_fingerprint',fingerprint)
        if len(json.dumps(record,default=str).encode())>500000:raise HTTPException(400,'Project record is too large')
        if previous:
            result=await db[COLLECTION].replace_one({'_id':pid,'revision':payload.revision,'institute_id':institute,'subject_id':subject['_id']},record,session=session)
            if result.matched_count!=1:raise HTTPException(409,'Project changed. Reload before saving.')
        else:await db[COLLECTION].insert_one(record,session=session)
        await db['project_source_revisions'].update_one({'_id':str(subject['_id'])},{'$inc':{'revision':1}},upsert=True,session=session)
        from app.services.reports_backlog import ACCESS_LOG
        await db[ACCESS_LOG].insert_one({'institute_id':institute,'user_id':identity['user_id'],'action':'update','report':KIND,
            'scope':{'course':str(subject['_id'])},'segment':str(pid),'rows':len(payload.member_ids),'at':stamp},session=session)
        return str(pid)
    pid=await transaction(db,operation)
    return await read_project(db,identity,subject_id,pid)


async def read_project(db,identity,subject_id,project_id):
    subject,ctx=await context(db,identity,subject_id)
    row=await db[COLLECTION].find_one({'_id':oid(project_id),'subject_id':subject['_id'],'institute_id':subject['institute_id'],'is_deleted':{'$ne':True}})
    if not row:raise HTTPException(404,'Project not found')
    await record_access(db,subject['institute_id'],identity['user_id'],'view',KIND,{'course':subject_id},project_id,len(row['member_ids']))
    return {**ctx,'project':json.loads(json.dumps({**row,'id':str(row['_id'])},default=str)),'result':calculate(row)}


async def allocation_context(db,identity,subject_id):
    subject,ctx=await context(db,identity,subject_id)
    await record_access(db,subject['institute_id'],identity['user_id'],'view',KIND,{'course':subject_id},'allocation choices',len(ctx['students']))
    return ctx


async def snapshot(db,identity,subject_id,report_id=None):
    subject_id=str(oid(subject_id))
    subject=await require_subject_report_access(identity,db,subject_id)
    institute=subject['institute_id'];scope_key=digest([str(institute),subject_id])
    await record_access(db,institute,identity['user_id'],'view',KIND,{'course':subject_id,'report_id':report_id},'report',0)
    if report_id:
        await context(db,identity,subject_id)
        return await report_store.load(db,institute,report_id,scope_key,KIND)
    await db['report_source_revisions'].update_one({'_id':str(institute)},{'$setOnInsert':{'revision':0}},upsert=True)
    await db['project_source_revisions'].update_one({'_id':subject_id},{'$setOnInsert':{'revision':0}},upsert=True)
    revision=await report_outbox.revision(db,institute)
    seq=(await db['project_source_revisions'].find_one({'_id':subject_id}))['revision']
    subject,ctx=await context(db,identity,subject_id)
    old=await report_store.latest_id(db,institute,scope_key,KIND)
    if old:
        saved=await report_store.load(db,institute,old,scope_key,KIND)
        if saved.get('project_revision')==seq and saved.get('context_token')==ctx['context_token'] and saved['snapshot']['source_revision']==revision:return saved
    projects=await db[COLLECTION].find({'subject_id':subject['_id'],'institute_id':institute,'is_deleted':{'$ne':True}}).sort('title',1).to_list(201)
    if len(projects)>200 or sum(len(p.get('marks',[])) for p in projects)>30000:raise HTTPException(400,'Project report is too large; review this course allocation')
    students={s['id']:s for s in ctx['students']};guides={g['id']:g['name'] for g in ctx['guides']}
    rows=[]
    for p in projects:
        result=calculate(p)
        rows.append({**json.loads(json.dumps({**p,'id':str(p['_id'])},default=str)),**result,
            'guide':guides.get(p['guide_id'],'Guide no longer active'),
            'student_results':[{**s,**students.get(s['student_id'],{'name':'Student no longer enrolled','roll_no':'','enrollment_no':''})} for s in result['students']]})
    generated=datetime.now(timezone.utc).isoformat()
    report={'course':ctx['course'],'context_token':ctx['context_token'],'project_revision':seq,'institute':'Project and Dissertation Register',
        'generated_at':generated,'scope':{'course':subject_id},'method':METHOD,'projects':rows}
    generation=await report_store.reserve(db,institute,scope_key,report['scope'],KIND)
    async def commit(advance,doc):
        async def publish(session):
            await report_outbox.fence(db,institute,revision,session)
            guard=await db['project_source_revisions'].update_one({'_id':subject_id,'revision':seq},{'$inc':{'publication_fence':1}},session=session)
            if guard.matched_count!=1:raise report_outbox.SourceChanged()
            await advance(session)
        await transaction(db,publish)
    try:return await report_store.publish(db,institute,scope_key,generation,report,commit=commit,source_revision=revision,report_type=KIND)
    except report_outbox.SourceChanged:raise HTTPException(409,'Project data changed. Refresh the report.')


def view(report,search='',kind='all',status='all',page=1,page_size=10,export=False):
    if kind not in ('all','project','dissertation') or status not in ('all','allocated','in_progress','evaluated'):raise HTTPException(400,'Invalid project filter')
    needle=search.strip().casefold()
    rows=[p for p in report['projects'] if (kind=='all' or p['kind']==kind) and (status=='all' or p['status']==status) and
        (not needle or needle in (p['title']+' '+p['team_name']+' '+p['guide']).casefold())]
    pages=max(1,(len(rows)+page_size-1)//page_size);page=min(page,pages)
    public=lambda p:{k:p[k] for k in ('id','title','kind','team_name','guide','members','evaluated','team_mean','status','revision')}
    return {k:v for k,v in report.items() if k!='projects'} | {'selection':{'search':search,'kind':kind,'status':status},
        'summary':{'projects':len(rows),'students':len({sid for p in rows for sid in p['member_ids']}),'evaluated_projects':sum(p['status']=='evaluated' for p in rows),
            'pending_projects':sum(p['status']!='evaluated' for p in rows)},
        'chart':[public(p) for p in rows[:8]],'projects':{'items':rows if export else [public(p) for p in rows[(page-1)*page_size:page*page_size]],'total':len(rows),'page':page,'pages':pages}}


def workbook(report):
    book=Workbook();sheet=book.active;sheet.title='Project register'
    sheet.append(['Project','Kind','Team','Guide','Status','Members','Evaluated members','Mean of evaluated members %'])
    students=book.create_sheet('Individual performance');students.append(['Project','Student','Roll','Enrollment','Total %','CO','CO %'])
    rubric=book.create_sheet('Rubric and marks');rubric.append(['Project','Milestone','Weight %','Criterion','Maximum','CO','Student','Marks'])
    for p in report['projects']['items']:
        sheet.append([p['title'],p['kind'],p['team_name'],p['guide'],p['status'],p['members'],p['evaluated'],p['team_mean']])
        names={s['student_id']:s['name'] for s in p['student_results']}
        for s in p['student_results']:
            for code,value in (s['cos'].items() or [('',None)]):students.append([p['title'],s['name'],s['roll_no'],s['enrollment_no'],s['percent'],code,value])
        marks={(m['student_id'],m['milestone_id'],m['criterion_id']):m['marks'] for m in p['marks']}
        for m in p['milestones']:
            for c in m['criteria']:
                for sid in p['member_ids']:rubric.append([p['title'],m['label'],m['weight'],c['label'],c['max_marks'],c['co_code'],names[sid],marks.get((sid,m['id'],c['id']))])
    info=book.create_sheet('Report info')
    for k,v in [('Snapshot',report['report_id']),('Generated UTC',report['generated_at']),('Course',report['course']['name']),('Batch',report['course']['batch']),('Method',METHOD)]:info.append([k,v])
    for sheet in book:
        sheet.freeze_panes='A2'
        for row in sheet:
            for cell in row:
                if isinstance(cell.value,str):cell.data_type='s'
        for column in sheet.columns:sheet.column_dimensions[column[0].column_letter].width=25
    stream=io.BytesIO();book.save(stream);return stream.getvalue()


def pdf_html(report):
    e=lambda v:html.escape(str(v if v is not None and v!='' else '—'))
    body=''
    for p in report['projects']['items']:
        body+=f'<h2>{e(p["title"])}</h2><p>{e(p["kind"])} · {e(p["team_name"])} · Guide: {e(p["guide"])} · {p["evaluated"]}/{p["members"]} evaluated · Team mean {e(p["team_mean"])}%</p><table><thead><tr><th>Student</th><th>Roll / enrollment</th><th>Total %</th><th>CO results %</th></tr></thead><tbody>'
        for s in p['student_results']:body+='<tr>'+''.join(f'<td>{e(v)}</td>' for v in [s['name'],s['roll_no']+' / '+s['enrollment_no'],s['percent'],'; '.join(f'{k}: {v if v is not None else "Not assessed"}' for k,v in s['cos'].items())])+'</tr>'
        body+='</tbody></table>'
    return '<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}body{font:11px Arial;color:#253e50}h2{break-after:avoid}table{width:100%;border-collapse:collapse;margin:12px 0}th,td{padding:8px;border:1px solid #d8e2e9;text-align:left}thead{display:table-header-group;background:#eef4f7}tr{break-inside:avoid}p{line-height:1.5}</style></head><body>'+f'<h1>Student Project and Dissertation Performance</h1><p>{e(report["course"]["name"])} · {e(report["course"]["batch"])} · Snapshot {e(report["report_id"])}</p><p>{e(METHOD)}</p>'+ (body or '<p>No matching projects.</p>')+'</body></html>'
