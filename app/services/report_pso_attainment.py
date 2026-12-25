"""Programme-defined PSO attainment from direct CO evidence; PO results stay separate."""
import asyncio
from datetime import datetime,timezone
from bson import ObjectId
from app.services import report_direct_po as core, report_course_po as matrix_service
from app.services import report_jobs,report_store,report_views
from app.services.report_po_register import definitions,normal_code
from app.services.report_co_register import build as catalogue

KIND='pso-attainment'
METHOD=(core.METHOD.replace('PO','PSO')+' PSO definitions are programme-wide. Department filters select course offerings; '
    'department-specific PSO definitions are not inferred. Only the PSO-specific percentage target is used; the PO target is never copied.')


def pso_matrix(raw,known_cos):
    """Retain PSO entries, including malformed/undeclared PSO codes; ignore unrelated PO-only rows."""
    if not isinstance(raw,dict):return raw
    result={}
    for code,weights in raw.items():
        if isinstance(weights,dict):
            specific={key:value for key,value in weights.items() if normal_code(str(key)).startswith('PSO')}
            if specific:result[code]=specific
        elif normal_code(str(code)) in known_cos:result[code]=weights
    return result or None


async def mappings(db,institute,programme=None,batch=None,semester=None):
    base=await catalogue(db,institute,programme=programme,batch=batch,semester=semester,export=True)
    courses=base['courses']['items'];ids=[ObjectId(c['id']) for c in courses]
    saved,programmes=await asyncio.gather(
        db['subjectDetails'].find({'institute_id':institute,'_id':{'$in':ids},'is_deleted':{'$ne':True},'deleted':{'$ne':True}},{'co_po_matrix':1}).to_list(None),
        db['programmeDetails'].find({'institute_id':institute,'is_deleted':{'$ne':True},'deleted':{'$ne':True}},{'po':1,'pso':1}).to_list(None))
    saved={str(s['_id']):s.get('co_po_matrix') for s in saved};programmes={str(p['_id']):p for p in programmes};groups={};filtered={}
    for course in courses:
        pid=course['programme_id'] or 'unassigned'
        if pid not in groups:
            family,states=definitions(programmes.get(pid,{}))
            groups[pid]={'id':pid,'name':course['programme'],'state':states['PSO'],
                'columns':{normal_code(c['code']):{'code':normal_code(c['code']),'statement':c['statement'],'declared':True} for c in family['PSO'] if c['code']}}
        known={normal_code(co['code']) for co in course['outcomes'] if co['code']}
        raw=pso_matrix(saved.get(course['id']),known);filtered[course['id']]=raw
        if isinstance(raw,dict):
            for weights in raw.values():
                if isinstance(weights,dict):
                    for key in weights:
                        code=normal_code(str(key));groups[pid]['columns'].setdefault(code,{'code':code,'statement':'','declared':False})
    for group in groups.values():group['columns']=sorted(group['columns'].values(),key=lambda c:(len(c['code']),c['code']))
    rows=[matrix_service.course_matrix(c,filtered[c['id']],groups[c['programme_id'] or 'unassigned']['columns'],
        groups[c['programme_id'] or 'unassigned']['state'],family='PSO') for c in courses]
    return {'groups':[{k:v for k,v in g.items() if k!='state'} for g in groups.values()],'courses':{'items':rows},
        'metadata':{k:base[k] for k in ('institute','generated_at','scope','scope_labels','filters')},
        'catalogue':[{k:c.get(k) for k in ('id','name','code','programme','programme_id','department','department_id','batch','batch_id','semester')} for c in courses]}


def compose(source,matrices,target_record=None):
    return core.compose(source,matrices,target_record,family='PSO',method=METHOD)


def configuration_report(matrix,revision,target_record=None):
    rows={c['id']:c for c in matrix['courses']['items']}
    source={**matrix['metadata'],'report_id':None,'snapshot':{'source_revision':revision},'courses':[
        {**c,'status':'not_loaded','issues':[],'cos':[{'code':co['code'],'description':co['statement'],'score':None,'target':None,'status':'unassessed'}
            for co in rows[c['id']]['co_rows']]} for c in matrix['catalogue']]}
    report=compose(source,matrix,target_record)
    report['dependency']={'report_id':None,'calculated_at':None,'source_revision':revision,'state':'not_required',
        'reason':'Assessment marks were not loaded because no usable PSO definitions and mappings are configured.'}
    return report


async def calculate(db,job,revision,commit):
    institute=ObjectId(job['institute_id']);scope={k:job.get(k) for k in ('programme','batch','semester')}
    created=job['created_at'].replace(tzinfo=timezone.utc) if job['created_at'].tzinfo is None else job['created_at']
    if (datetime.now(timezone.utc)-created).total_seconds()>1800:raise RuntimeError('Consolidated CO dependency did not become available in time')
    matrix,targets=await asyncio.gather(mappings(db,institute,**scope),core.get_targets(db,institute))
    updated=await report_jobs.collection(db).update_one(report_jobs.ownership(job),{'$set':{'progress':{'state':'checking_pso_configuration'}}})
    if updated.matched_count!=1:raise report_jobs.LeaseLost()
    usable=any(c['status']=='recorded' for c in matrix['courses']['items']) and any(c['declared'] for g in matrix['groups'] for c in g['columns'])
    if usable:
        source=await report_views.dependency(db,institute,core.consolidated.KIND,**scope,revision=revision,requested_at=created,tolerate=job.get('tolerate_changes',False))
        report=compose(source,matrix,targets.get('pso_attainment'))
    else:
        # Explicitly unavailable marks, not a fabricated CO calculation or a fake dependency ID.
        report=configuration_report(matrix,revision,targets.get('pso_attainment'))
    generation=await report_store.reserve(db,institute,job['scope_key'],scope,KIND)
    updated=await report_jobs.collection(db).update_one(report_jobs.ownership(job),{'$set':{'progress':{'processed':len(report['courses']),'total':len(report['courses'])}}})
    if updated.matched_count!=1:raise report_jobs.LeaseLost()
    await report_store.publish(db,institute,job['scope_key'],generation,report,commit=commit,source_revision=revision,report_type=KIND)
    if usable:await core.save_yearly_history(db,institute,job['scope_key'],'PSO')


async def read(db,institute,programme=None,batch=None,semester=None,report_id=None,rebuild=False):
    return await core.read(db,institute,programme,batch,semester,report_id,rebuild,kind=KIND)

view=core.view
course=core.course
workbook=core.workbook
pdf_html=core.pdf_html
