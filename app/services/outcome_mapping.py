"""Assigned-faculty/admin CO mapping editing; no grading or model calls."""
import hashlib
import json
from datetime import datetime,timezone
from typing import Any
from bson import ObjectId
from fastapi import HTTPException
from pydantic import BaseModel,ConfigDict,Field
from app.api.subject_access import require_subject_report_access
from app.models.subject import serialize_subject
from app.services.report_po_register import definitions,normal_code
from app.services import co_register_maintenance as maintenance

class MappingUpdate(BaseModel):
    model_config=ConfigDict(extra='forbid')
    token:str=Field(pattern=r'^[a-f0-9]{64}$')
    co_list:list[dict[str,Any]]=Field(min_length=1,max_length=100)
    co_po_matrix:dict[str,dict[str,Any]]

async def context(db,identity,subject_id):
    subject=await require_subject_report_access(identity,db,subject_id)
    if subject.get('deleted') is True:raise HTTPException(404,'Subject not found')
    pid=subject.get('programme_id')
    programme=await db['programmeDetails'].find_one({'_id':ObjectId(str(pid)),
        'institute_id':ObjectId(str(subject['institute_id'])),'is_deleted':{'$ne':True},'deleted':{'$ne':True}}) if ObjectId.is_valid(str(pid)) else None
    if not programme:raise HTTPException(404,'Programme not found')
    return subject,programme

def token(subject,programme):
    values={key:subject.get(key) for key in ('co','co_po_matrix','co_register_revision','outcome_mapping_revision','faculty_id','programme_id')}
    values.update(po=programme.get('po'),pso=programme.get('pso'))
    return hashlib.sha256(json.dumps(values,sort_keys=True,default=str,ensure_ascii=False).encode()).hexdigest()

def public(subject,programme):
    families,states=definitions(programme)
    return {'subject':serialize_subject(subject),'token':token(subject,programme),
        'po':[{'po_code':normal_code(r['code']),'description':r['statement']} for r in families['PO']],
        'pso':[{'pso_code':normal_code(r['code']),'description':r['statement']} for r in families['PSO']],
        'definition_status':states}

async def read(db,identity,subject_id):
    return public(*(await context(db,identity,subject_id)))

def validate(payload,programme):
    cos=[];codes=set()
    for raw in payload.co_list:
        code=normal_code(raw.get('co_code')) if isinstance(raw.get('co_code'),str) else ''
        description=raw.get('description')
        if not code or len(code)>80 or any(c in code for c in ('.','$','\x00')) or not isinstance(description,str) or not description.strip() or len(description)>4000:
            raise HTTPException(422,'Every CO needs a valid code and description')
        if code in codes:raise HTTPException(422,'CO codes must be unique')
        codes.add(code);cos.append({**raw,'co_code':code,'description':description.strip()})
    families,states=definitions(programme)
    allowed={normal_code(r['code']):kind for kind,rows in families.items() for r in rows}
    matrix={}
    for raw_code,weights in payload.co_po_matrix.items():
        code=normal_code(raw_code)
        if code not in codes or code in matrix:raise HTTPException(422,'Mapping references an unknown or duplicate CO')
        row={}
        for raw_outcome,value in weights.items():
            outcome=normal_code(raw_outcome)
            if outcome not in allowed:raise HTTPException(422,f'{outcome} is not defined in this programme')
            if states[allowed[outcome]]!='documented':raise HTTPException(422,'Fix incomplete or duplicate programme outcome definitions before mapping')
            if outcome in row:raise HTTPException(422,'Mapping contains a duplicate outcome code')
            if type(value) is not int or value not in (0,1,2,3):raise HTTPException(422,'Mapping must be 0, 1, 2 or 3; omit blank cells')
            row[outcome]=value
        matrix[code]=row
    return cos,matrix

async def save(db,identity,subject_id,payload):
    subject,programme=await context(db,identity,subject_id)
    if payload.token!=token(subject,programme):raise HTTPException(409,'Course or programme outcomes changed. Reload before saving.')
    cos,matrix=validate(payload,programme)
    if cos==subject.get('co',[]) and matrix==subject.get('co_po_matrix',{}):return public(subject,programme)
    query={'_id':subject['_id'],'institute_id':subject['institute_id'],'is_deleted':{'$ne':True},'deleted':{'$ne':True}}
    for field in ('co','co_po_matrix','outcome_mapping_revision','co_register_revision','faculty_id','programme_id'):
        query[field]=subject[field] if field in subject else {'$exists':False}
    stamp=datetime.now(timezone.utc)
    update={'$set':{'co':cos,'co_po_matrix':matrix,'updated_at':stamp,'updated_by':identity['user_id']},'$inc':{'outcome_mapping_revision':1}}
    if cos!=subject.get('co',[]):
        after=maintenance.snapshot({**subject,'co':cos})
        update['$inc']['co_register_revision']=1
        update['$push']={'co_register_history':{'$each':[{'version':subject.get('co_register_revision',0)+1,'at':stamp.isoformat(),
            'by':await maintenance.actor_label(db,identity,subject['institute_id']),
            'before':maintenance.snapshot(subject),'after':after,'note':'COs updated in mapping editor'}],'$slice':-maintenance.HISTORY_LIMIT}}
        if len(json.dumps(update['$push'],default=str).encode())>400000:raise HTTPException(400,'CO history entry is too large to save')
    result=await db['subjectDetails'].update_one(query,update)
    if result.matched_count!=1:raise HTTPException(409,'Course changed. Reload before saving.')
    current=await db['subjectDetails'].find_one({'_id':subject['_id'],'institute_id':subject['institute_id'],
        'faculty_id':subject.get('faculty_id'),'is_deleted':{'$ne':True},'deleted':{'$ne':True}})
    if not current:raise HTTPException(409,'Course access changed. Reload before continuing.')
    return public(current,programme)
