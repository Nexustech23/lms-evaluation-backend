"""CO register maintenance. No grading/AI calls; all changes are institute-owned and atomic."""
import asyncio
import copy
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from bson import ObjectId
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from app.models.user import FACULTY

HISTORY_LIMIT = 20
BLOOM = ('Remember', 'Understand', 'Apply', 'Analyse', 'Evaluate', 'Create')
IST = timezone(timedelta(hours=5, minutes=30))

class CoMetadata(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: str = Field(min_length=1, max_length=80)
    bloom: str = Field(default='', max_length=20)
    topic: str = Field(default='', max_length=300)
    unit: str = Field(default='', max_length=100)

class MaintenanceUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field(min_length=64, max_length=64)
    owner_id: str | None = None
    reviewed_on: date | None = None
    review_due: date | None = None
    metadata: list[CoMetadata] = Field(default_factory=list, max_length=100)
    note: str = Field(default='', max_length=500)

def today():
    return datetime.now(IST).date()

def review_state(settings, on=None):
    due = settings.get('review_due')
    try: deadline = date.fromisoformat(due) if isinstance(due, str) else None
    except ValueError: deadline = None
    if not deadline: return 'unscheduled'
    days = (deadline - (on or today())).days
    return 'overdue' if days < 0 else 'due_soon' if days <= 30 else 'up_to_date'

def snapshot(subject):
    return {'co': copy.deepcopy(subject.get('co') or []), 'settings': copy.deepcopy(subject.get('co_register') or {})}

def token(subject):
    raw = {'snapshot': snapshot(subject), 'revision': subject.get('co_register_revision', 0)}
    return hashlib.sha256(json.dumps(raw, default=str, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

async def owned_subject(db, institute, subject_id):
    if not ObjectId.is_valid(str(subject_id)): raise HTTPException(400, 'Invalid course')
    subject = await db['subjectDetails'].find_one({'_id': ObjectId(subject_id), 'institute_id': institute,
        'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}})
    if not subject: raise HTTPException(404, 'Course not found')
    return subject

async def staff_roster(db, institute):
    rows = await db['facultyDetails'].find({'institute_id': institute, 'is_deleted': {'$ne': True},
        'deleted': {'$ne': True}}, {'user_id':1, 'employee_code':1, 'is_active':1}).to_list(None)
    ids = []
    for row in rows:
        uid = row.get('user_id')
        if uid is not None:
            ids.append(uid)
            if ObjectId.is_valid(str(uid)): ids.extend([str(uid), ObjectId(str(uid))])
    users = await db['users'].find({'_id':{'$in':ids}}, {'fullName':1,'full_name':1,'name':1,
        'institute_id':1,'role':1,'is_active':1}).to_list(None) if ids else []
    users = {str(u['_id']):u for u in users}
    staff=[]
    for row in rows:
        user=users.get(str(row.get('user_id')), {})
        if user.get('institute_id') is not None and str(user['institute_id']) != str(institute): continue
        if user.get('role') is not None and user['role'] != FACULTY: continue
        name = str(user.get('fullName') or user.get('full_name') or user.get('name') or '').strip()
        staff.append({'id':str(row['_id']), 'user_id':str(row.get('user_id') or ''),
            'name':name or str(row.get('employee_code') or 'Faculty name unavailable'),
            'inactive':row.get('is_active') is False or user.get('is_active') is False})
    return sorted(staff, key=lambda f:(f['name'].casefold(),f['id']))

async def describe_many(db, institute, subjects):
    from app.services.report_co_register import outcome_rows, label
    kinds = ('programme', 'department', 'batch')
    async def names(kind):
        ids = list({s.get(f'{kind}_id') for s in subjects if s.get(f'{kind}_id')})
        docs = await db[f'{kind}Details'].find({'_id':{'$in':ids},'institute_id':institute}, {f'{kind}_name':1}).to_list(None) if ids else []
        return {d['_id']:label(d.get(f'{kind}_name')) for d in docs}
    maps = dict(zip(kinds, await asyncio.gather(*(names(kind) for kind in kinds))))
    rows=[]
    for subject in subjects:
        row={'id':str(subject['_id']),'name':label(subject.get('subject_name')),'code':label(subject.get('subject_code')),'semester':subject.get('semester')}
        for kind in kinds:
            ref=subject.get(f'{kind}_id');row[f'{kind}_id']=str(ref) if ref else None;row[kind]=maps[kind].get(ref,'')
        row['outcomes'],row['status']=outcome_rows(subject.get('co'));row['co_count']=len(row['outcomes']);rows.append(row)
    return rows

async def describe(db, institute, subject):
    return (await describe_many(db,institute,[subject]))[0]

async def detail(db, institute, subject_id):
    subject=await owned_subject(db,institute,subject_id); staff=await staff_roster(db,institute)
    settings=subject.get('co_register') or {}; owner_ref=settings.get('owner_id',str(subject.get('faculty_id') or ''))
    owner=next((f for f in staff if owner_ref and str(owner_ref) in (f['id'],f['user_id'])),None)
    row=await describe(db,institute,subject)
    candidates=await db['subjectDetails'].find({'institute_id':institute,'programme_id':subject.get('programme_id'),
        'subject_name':{'$regex':'^'+re.escape(str(subject.get('subject_name') or '').strip())+'$','$options':'i'},
        'is_deleted':{'$ne':True},'deleted':{'$ne':True}}, {'subject_name':1,'subject_code':1,'batch_id':1,
        'department_id':1,'programme_id':1,'semester':1}).sort('_id',1).limit(101).to_list(None) if subject.get('subject_name') else []
    comparisons=await describe_many(db,institute,[s for s in candidates[:100] if s['_id'] != subject['_id']])
    return {'course':row, 'token':token(subject), 'settings':{**settings,'owner_id':owner['id'] if owner else None},
        'owner':owner, 'owner_unresolved':bool(owner_ref) and not owner, 'faculty':staff,
        'review_state':review_state(settings), 'history':list(reversed(subject.get('co_register_history') or [])),
        'history_total':subject.get('co_register_revision',0), 'history_limit':HISTORY_LIMIT,
        'comparisons':comparisons,'comparisons_limited':len(candidates)>100}

async def actor_label(db, identity, institute):
    uid=identity.get('user_id')
    if not ObjectId.is_valid(str(uid)): return 'Institute administrator'
    user=await db['users'].find_one({'_id':ObjectId(uid)}, {'fullName':1,'full_name':1,'name':1,'institute_id':1})
    if not user or (user.get('institute_id') is not None and str(user['institute_id']) != str(institute)):
        return 'Institute administrator'
    return str(user.get('fullName') or user.get('full_name') or user.get('name') or 'Institute administrator')[:200]

async def versioned_update(db, institute, subject_id, changes, identity, expected=None, note=''):
    """Single Mongo update commits both new data and bounded history; CAS prevents lost updates."""
    subject=await owned_subject(db,institute,subject_id)
    if expected is not None and expected != token(subject): raise HTTPException(409,'Course changed. Reload before saving.')
    before=snapshot(subject); after=snapshot({**subject,**changes})
    query={'_id':subject['_id'],'institute_id':institute,'is_deleted':{'$ne':True}}
    query['co'] = subject['co'] if 'co' in subject else {'$exists':False}
    query['co_register_revision']=subject.get('co_register_revision',{'$exists':False})
    now=datetime.now(timezone.utc)
    update={'$set':{**changes,'updated_at':now,'updated_by':identity.get('user_id')}}
    if before != after:
        entry={'version':subject.get('co_register_revision',0)+1,'at':now.isoformat(),
               'by':await actor_label(db,identity,institute),'note':note,'before':before,'after':after}
        if len(json.dumps(entry,default=str).encode())>400000: raise HTTPException(400,'CO history entry is too large to save')
        update['$inc']={'co_register_revision':1}
        update['$push']={'co_register_history':{'$each':[entry],'$slice':-HISTORY_LIMIT}}
    result=await db['subjectDetails'].update_one(query,update)
    if not result.matched_count: raise HTTPException(409,'Course changed. Reload before saving.')
    return result

async def save(db,institute,subject_id,payload,identity):
    subject=await owned_subject(db,institute,subject_id)
    owner=payload.owner_id
    if owner:
        staff=await staff_roster(db,institute)
        if not any(f['id']==owner and not f['inactive'] for f in staff):
            current=(subject.get('co_register') or {}).get('owner_id',str(subject.get('faculty_id') or ''))
            if owner != current: raise HTTPException(400,'Choose an active faculty member from this institute')
            if not any(f['id']==owner for f in staff): raise HTTPException(400,'Faculty not found')
    if payload.reviewed_on and payload.reviewed_on>today(): raise HTTPException(400,'Last review cannot be in the future')
    if payload.reviewed_on and payload.review_due and payload.review_due<payload.reviewed_on:
        raise HTTPException(400,'Review due date cannot precede the last review')
    from app.services.report_co_register import outcome_rows
    rows,_=outcome_rows(subject.get('co'));codes=[r['code'].casefold() for r in rows if r['code']]
    seen=set();metadata=[]
    for item in payload.metadata:
        code=item.code.strip();normal=code.casefold()
        if codes.count(normal)!=1 or normal in seen: raise HTTPException(400,'Metadata requires a unique existing CO code')
        if item.bloom and item.bloom not in BLOOM: raise HTTPException(400,'Invalid Bloom level')
        seen.add(normal);metadata.append({'code':code,'bloom':item.bloom,'topic':item.topic.strip(),'unit':item.unit.strip()})
    settings={'owner_id':owner,'reviewed_on':payload.reviewed_on.isoformat() if payload.reviewed_on else None,
              'review_due':payload.review_due.isoformat() if payload.review_due else None,'metadata':metadata}
    await versioned_update(db,institute,subject_id,{'co_register':settings},identity,payload.token,payload.note.strip())
    return await detail(db,institute,subject_id)
