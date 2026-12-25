"""Academic Performance Index: explicit cohort basis, immutable report evidence."""
import asyncio
import html
import io
import json
import math
from collections import defaultdict
from datetime import datetime,date,timezone
from decimal import Decimal,ROUND_HALF_UP
from typing import Literal
from zoneinfo import ZoneInfo
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from pydantic import BaseModel,ConfigDict,Field,StrictBool,StrictInt
from app.services import semester_comparison as semesters,report_store,report_outbox
from app.services.graduation_success import metadata,ACTIVE,oid
from app.services.reports_privacy import SMALL_GROUP
from app.services.reports_backlog import record_access

KIND='academic-performance-index';RULES='academic-performance-index-v1.1';EVIDENCE='academicPerformanceEvidence'
ROUNDING='Full-precision successful-student mean; annual API rounded to 2 decimals, ROUND_HALF_UP; arithmetic mean of the three rounded annual APIs, rounded to 2 decimals.'
METHOD=('API = X × Y ÷ Z. X is the average final CGPA (or recorded final percentage) of the students who passed, '
        'Y is how many passed and Z is how many appeared. CGPA and percentage are never converted or mixed. '
        'Each batch uses the recorded list of who appeared and who passed, with a dated reference. Where the results of a batch were '
        'loaded in bulk with no such list, every student in the batch counts as appeared and passing means every semester passed. '
        'Past failed subjects are not assumed to be cleared. Missing results or unconfirmed outcomes hold back that year. '
        'Years that have not finished yet are shown as projected. The three-year average needs three ready years in a row '
        'from the same programme, department and grading scale; a missing year is never counted as zero. '
        'Viewing or downloading student names is logged. This report is not a graduation certificate. '+ROUNDING)


def today():return datetime.now(ZoneInfo('Asia/Kolkata')).date()
def stamp():return datetime.now(timezone.utc)
def finite(v):return float(v) if type(v) in (int,float) and math.isfinite(v) else None
def rounded(v):return float(Decimal(str(v)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP))


def calculate(values,z,scale):
    """Only successful metrics are accepted. No missing/zero-denominator substitution."""
    y=len(values)
    if type(z) is not int or z<0 or y>z:raise HTTPException(422,'Successful count cannot exceed the appeared count')
    if not z:return {'x':None,'x_raw':None,'y':y,'z':z,'api':None,'raw_api':None,'success_rate':None,'state':'zero_denominator'}
    if z<SMALL_GROUP or 0<y<SMALL_GROUP:return {'x':None,'x_raw':None,'y':None,'z':None,'api':None,'raw_api':None,'success_rate':None,'state':'suppressed'}
    if not y:return {'x':None,'x_raw':None,'y':0,'z':z,'api':None,'raw_api':None,'success_rate':0,'state':'no_successful'}
    if any(finite(v) is None or not 0<=v<=scale for v in values):
        return {'x':None,'x_raw':None,'y':y,'z':z,'api':None,'raw_api':None,'success_rate':rounded(y/z*100),'state':'invalid_metric'}
    mean=sum(Decimal(str(v)) for v in values)/Decimal(y);raw=mean*Decimal(y)/Decimal(z)
    result={'x':float(mean),'x_raw':str(mean),'y':y,'z':z,'api':rounded(raw),'raw_api':str(raw),'success_rate':rounded(Decimal(y)/Decimal(z)*100),'state':'ready'}
    if z<SMALL_GROUP or y<SMALL_GROUP:
        result.update(x=None,x_raw=None,y=None,z=None,api=None,raw_api=None,success_rate=None,state='suppressed')
    return result


def average(rows):
    if len(rows)!=3 or any(r['state']!='ready' or r['api'] is None for r in rows):return None
    if any(len({r.get(k) for r in rows})>1 for k in ('basis','scale','mode','programme_id','department_id')):return None
    years=sorted(r['year'] for r in rows)
    if years!=list(range(years[0],years[0]+3)):return None
    return rounded(sum(Decimal(str(r['api'])) for r in rows)/3)


class Member(BaseModel):
    model_config=ConfigDict(extra='forbid')
    student_id:str
    appeared:StrictBool
    outcome:Literal['pending','successful','unsuccessful']='pending'
    clearance_confirmed:StrictBool=False

class EvidenceWrite(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    context_token:str=Field(pattern='^[a-f0-9]{64}$')
    revision:StrictInt=Field(ge=0)
    basis:Literal['cgpa','percentage']='cgpa'
    verified_on:date
    reference:str=Field(min_length=3,max_length=500)
    members:list[Member]=Field(max_length=2000)


async def resolve(db,institute,programme=None,department=None,end_year=None,mode='auto',basis='cgpa',cohorts=None):
    if mode not in ('auto','demo','institution') or basis not in ('cgpa','percentage'):raise HTTPException(400,'Invalid API basis')
    programme=str(oid(programme)) if programme else None
    department=str(oid(department)) if department else None
    rows,filters=await metadata(db,institute,programme,department)
    if not programme:
        choices={b['programme_id'] for b in rows}
        if len(choices)!=1:return {'filters':filters,'needs_selection':True}
        programme=choices.pop();rows=[b for b in rows if b['programme_id']==programme]
    if department:
        d=next(d for d in filters['departments'] if d['id']==department)
        if d['programme_id']!=programme:raise HTTPException(400,'Department does not belong to this programme')
    docs=await db['batchDetails'].find({'_id':{'$in':[oid(b['id']) for b in rows]},'institute_id':institute,**ACTIVE},
          {'end_year':1}).to_list(1001)
    years={str(b['_id']):b.get('end_year') for b in docs if type(b.get('end_year')) is int and 1900<=b['end_year']<=2200}
    if mode=='auto' and not end_year:
        # A college whose results were all loaded in bulk can show its latest (projected) batch; others stop at this year.
        ids=[oid(b) for b in years];real=await db['academic_transcripts'].find_one({'institute_id':institute,'batch_id':{'$in':ids+[str(i) for i in ids]},**ACTIVE,
            '$or':[{'demo_seed':{'$exists':False}},{'demo_seed.synthetic':{'$ne':True}}]},{'_id':1}) if ids else None
        future=not real
    else:future=mode=='demo'
    end_year=end_year or max((y for y in years.values() if future or y<=today().year),default=today().year)
    if type(end_year) is not int or not 1902<=end_year<=2200:raise HTTPException(400,'Invalid three-year window')
    chosen=[str(oid(b)) for b in cohorts.split(',')] if cohorts else []
    if len(chosen)>3 or len(set(chosen))!=len(chosen):raise HTTPException(400,'Choose at most one batch per year')
    if any(b not in years or years[b] not in range(end_year-2,end_year+1) for b in chosen):raise HTTPException(404,'Batch is outside this programme, department or year window')
    options={year:[{**b,'year':year} for b in rows if years.get(b['id'])==year] for year in range(end_year-2,end_year+1)}
    selections={}
    for year,options_for_year in options.items():
        selected=[b for b in options_for_year if b['id'] in chosen]
        if len(selected)>1:raise HTTPException(400,'Select only one batch for each year')
        selections[year]=selected[0] if selected else options_for_year[0] if len(options_for_year)==1 else None
    scope={'programme':programme,'department':department,'end_year':end_year,'mode':mode,'basis':basis,
           'cohorts':','.join(sorted(b['id'] for b in selections.values() if b))}
    return {'filters':filters,'scope':scope,'options':options,'selections':selections,'needs_selection':False,
            'undated_batches':sum(b['id'] not in years for b in rows)}


async def cohort_inputs(db,institute,chosen):
    bid=oid(chosen['id'])
    # The extra metric/staleness fields and saved evidence load alongside the semester inputs (same batch filter).
    source,extra,evidence=await asyncio.gather(semesters.inputs(db,institute,chosen),
        db['academic_transcripts'].find({'institute_id':institute,'batch_id':{'$in':[bid,str(bid)]},**ACTIVE},
            {'final_percentage':1,'results_stale':1,'cgpa_stale':1}).to_list(semesters.LIMIT+1),
        db[EVIDENCE].find_one({'_id':bid,'institute_id':institute}))
    if len(source[1])>2000:raise HTTPException(400,'API supports at most 2000 students per cohort')
    lookup={str(r['_id']):r for r in extra}
    for r in source[2]:r.update({k:v for k,v in lookup.get(str(r['_id']),{}).items() if k!='_id'})
    return source,evidence


def compose_cohort(chosen,year,source,evidence,mode,basis):
    subjects,roster,records,relations,programme=source
    report=semesters.compose(chosen,*source);total=programme.get('total_semesters');issues=[]
    if mode=='auto':mode='demo' if records and all(semesters.synthetic(r) for r in records) and not evidence else 'institution'
    if type(total) is not int or not 1<=total<=20:issues.append('Programme semester count is missing or invalid')
    aliases=defaultdict(set)
    for s in roster:
        for v in (s['_id'],s.get('user_id'),s.get('enrollment_no'),s.get('roll_no')):
            if v:aliases[semesters.norm(v)].add(str(s['_id']))
    docs=defaultdict(list)
    for r in records:
        ids=aliases[semesters.norm(r.get('student_id'))]
        if len(ids)!=1:issues.append('Unresolved transcript identity');continue
        docs[(next(iter(ids)),r.get('semester_no'))].append(r)
    synthetic=bool(records) and all(semesters.synthetic(r) for r in records)
    if mode=='demo' and not synthetic:issues.append('Demo mode only works when every result for this batch is demo data')
    if mode=='institution':
        if year>today().year:issues.append('This batch has not passed out yet, so an official index cannot be published')
        if not evidence:issues.append('Not recorded yet: who appeared and who passed (record this evidence for the batch)')
        elif evidence.get('basis')!=basis:issues.append('The recorded evidence uses the other grading basis (CGPA or percentage)')
    evidence_members=[]
    if evidence:
        try:
            evidence_members=[Member.model_validate(m).model_dump() for m in evidence.get('members',[])]
            verified=date.fromisoformat(str(evidence.get('verified_on')))
            if verified>today() or verified.year<year or len(str(evidence.get('reference') or '').strip())<3 or len({m['student_id'] for m in evidence_members})!=len(evidence_members):raise ValueError()
            if any((not m['appeared'] and (m['outcome']!='pending' or m['clearance_confirmed'])) or (m['clearance_confirmed'] and m['outcome']!='successful') for m in evidence_members):raise ValueError()
        except (ValueError,TypeError):
            if mode=='institution':issues.append('The recorded evidence for this batch is incomplete or has no valid date')
            evidence_members=[]
    members={m['student_id']:m for m in evidence_members}
    if mode=='institution' and evidence and set(members)!={str(s['_id']) for s in roster}:issues.append('Students in the batch changed after the evidence was recorded; record it again')
    people=[];values=[];z=0;review=0;max_scale=10 if basis=='cgpa' else 100
    for s in report['_students']:
        reasons=[];history=s['history'];complete=bool(total) and len(history)==total and all(h['status'] in ('passed','failed') and not h['issues'] for h in history)
        failures=any(h['status']=='failed' for h in history)
        final=docs.get((s['id'],total),[]);doc=final[0] if len(final)==1 else {}
        metric=finite(doc.get('cgpa' if basis=='cgpa' else 'final_percentage'))
        entry=members.get(s['id'],{});appeared=True if mode=='demo' else entry.get('appeared')
        outcome=('successful' if complete and not failures else 'unsuccessful' if complete else 'pending') if mode=='demo' else entry.get('outcome','pending')
        if appeared is None:state='review';review+=1;reasons.append('Appeared status and final outcome have not been recorded')
        elif not appeared:state='excluded';reasons.append('Explicitly recorded as not appeared')
        else:
            z+=1
            if not complete:reasons.append('Missing, duplicate, stale or unmatched semester result/enrolment')
            if any(r.get('results_stale') or r.get('cgpa_stale') for key,rs in docs.items() if key[0]==s['id'] for r in rs):reasons.append('Result or cumulative GPA is stale')
            if outcome=='pending':reasons.append('Final outcome has not been confirmed')
            if mode=='institution' and any(semesters.synthetic(r) for key,rs in docs.items() if key[0]==s['id'] for r in rs):reasons.append('Synthetic source results cannot publish institutional API')
            if mode=='institution' and outcome=='successful' and failures and not entry.get('clearance_confirmed'):reasons.append('Historical failure clearance has not been confirmed in the outcome evidence')
            if outcome=='successful' and (metric is None or not 0<=metric<=max_scale):reasons.append('Successful student has no valid final metric on this scale')
            state='review' if reasons else outcome
            if state=='successful':values.append(metric);reasons.append('Included in X, Y and Z')
            elif state=='unsuccessful':reasons.append('Included in Z only')
            else:review+=1
        people.append({k:s[k] for k in ('id','name','roll','enrollment')}|{'year':year,'batch':chosen['name'],'batch_id':chosen['id'],
            'metric':metric,'state':state,'reason':'; '.join(reasons),'appeared':appeared,'clearance_confirmed':entry.get('clearance_confirmed',False),
            'history':[{'semester':h['semester'],'status':h['status'],'sgpa':h['sgpa'],'failed_subjects':h['failed_subjects']} for h in history]})
    if basis=='percentage' and records and not any(finite(r.get('final_percentage')) is not None for r in records):
        issues.append('Final percentage is not recorded for this batch; switch the grading basis to Final CGPA')
    elif review:issues.append(f'{review} students need their results or outcome checked (see Student evidence)')
    if not roster:issues.append('No active students in this batch')
    result=calculate(values,z,max_scale)
    if issues:result.update(x=None,x_raw=None,api=None,raw_api=None,success_rate=None,y=None,z=None,state='needs_evidence')
    return {'year':year,'academic_year':f'{year-1}-{year}','batch_id':chosen['id'],'batch':chosen['name'],'programme_id':chosen['programme_id'],'department_id':chosen['department_id'],'roster':len(roster),'basis':basis,'scale':max_scale,
            'mode':mode,'projected':year>today().year,'synthetic':synthetic,'issues':list(dict.fromkeys(issues)),
            'evidence_revision':(evidence or {}).get('revision',0),'evidence_reference':(evidence or {}).get('reference'),
            'assumption':'Every student in the batch counted as appeared; passed means every semester passed' if mode=='demo' else 'Recorded list of who appeared and who passed',**result},people


async def read(db,institute,programme=None,department=None,end_year=None,mode='auto',basis='cgpa',cohorts=None,report_id=None,refresh=False):
    revision=await report_outbox.revision(db,institute)
    context=await resolve(db,institute,programme,department,end_year,mode,basis,cohorts)
    if context['needs_selection']:
        if report_id:raise HTTPException(400,'Choose the programme for this saved snapshot')
        return context
    scope=context['scope'];key=semesters.digest([str(institute),scope,RULES])
    if report_id:
        saved=await report_store.load(db,institute,report_id,key,KIND)
        saved['stale']=saved['snapshot']['source_revision']!=await report_outbox.revision(db,institute)
        return saved
    latest=await report_store.latest_id(db,institute,key,KIND)
    if latest and not refresh:
        saved=await report_store.load(db,institute,latest,key,KIND)
        if saved.get('rules')==RULES and saved['snapshot']['source_revision']==revision and revision==await report_outbox.revision(db,institute):return saved
    chosen=[(year,b) for year,b in context['selections'].items() if b]
    sources=await asyncio.gather(*(cohort_inputs(db,institute,b) for _,b in chosen))
    rows=[];people=[];sources_by_year=dict(zip((year for year,_ in chosen),sources))
    for year,b in context['selections'].items():
        if not b:
            rows.append({'year':year,'academic_year':f'{year-1}-{year}','batch_id':None,'batch':None,'state':'missing_year' if not context['options'][year] else 'choose_batch',
                'issues':['No batch passes out in this year' if not context['options'][year] else 'Choose one batch for this year'],
                'x':None,'x_raw':None,'y':None,'z':None,'api':None,'raw_api':None,'success_rate':None,'scale':10 if basis=='cgpa' else 100,'mode':mode,'projected':year>today().year})
            continue
        source,evidence=sources_by_year[year];r,students=await asyncio.to_thread(compose_cohort,b,year,source,evidence,mode,basis);rows.append(r);people.extend(students)
    result={'scope':scope,'filters':context['filters'],'options':context['options'],'undated_batches':context['undated_batches'],
            'rows':rows,'_students':people,'average_api':average(rows),'method':METHOD,'rounding':ROUNDING,'rules':RULES,'generated_at':stamp().isoformat()}
    await db['report_source_revisions'].update_one({'_id':str(institute)},{'$setOnInsert':{'revision':0}},upsert=True)
    generation=await report_store.reserve(db,institute,key,scope,KIND)
    async def commit(advance,doc):
        async def publish(session):await report_outbox.fence(db,institute,revision,session);await advance(session)
        async with await db.client.start_session() as session:await session.with_transaction(publish)
    try:return await report_store.publish(db,institute,key,generation,result,commit=commit,source_revision=revision,report_type=KIND)
    except report_outbox.SourceChanged:raise HTTPException(409,'Source changed while calculating API; refresh and retry')


def public(saved):
    return {k:v for k,v in saved.items() if k!='_students'}


def students(saved,year=None,search='',status='all',page=1,page_size=8):
    if status not in ('all','successful','unsuccessful','review','excluded') or page<1 or not 1<=page_size<=50:raise HTTPException(400,'Invalid student explorer filters')
    if year is not None and year not in {r['year'] for r in saved['rows']}:raise HTTPException(400,'Year outside this snapshot')
    text=semesters.norm(search);rows=[s for s in saved['_students'] if (year is None or s['year']==year) and (status=='all' or s['state']==status)
          and (not text or text in semesters.norm(' '.join([s['name'],s['roll'],s['enrollment']])))]
    pages=max(1,(len(rows)+page_size-1)//page_size);page=min(page,pages)
    return {'items':rows[(page-1)*page_size:page*page_size],'total':len(rows),'page':page,'pages':pages}


def result_summary(chosen,source):
    """Per student: 'all_passed', 'has_failures' or 'incomplete', from recorded semester results. A hint for bulk entry only."""
    total=source[4].get('total_semesters');out={}
    for s in semesters.compose(chosen,*source)['_students']:
        history=s['history'];complete=type(total) is int and len(history)==total and all(h['status'] in ('passed','failed') and not h['issues'] for h in history)
        out[s['id']]='incomplete' if not complete else 'has_failures' if any(h['status']=='failed' for h in history) else 'all_passed'
    return out


async def editor(db,institute,actor,batch):
    batch=str(oid(batch))
    await db['report_source_revisions'].update_one({'_id':str(institute)},{'$setOnInsert':{'revision':0}},upsert=True)
    revision=await report_outbox.revision(db,institute)
    chosen=next((b for b in (await metadata(db,institute,batch=batch))[0] if b['id']==batch),None)
    if not chosen:raise HTTPException(404,'Batch not found')
    source,evidence=await cohort_inputs(db,institute,chosen);batch_doc=await db['batchDetails'].find_one({'_id':oid(batch),'institute_id':institute,**ACTIVE})
    roster=[{k:str(s.get(k) or '') for k in ('_id','name','roll_no','enrollment_no')} for s in source[1]]
    results=result_summary(chosen,source)
    for s in roster:s['results']=results.get(s['_id'],'incomplete')
    if revision!=await report_outbox.revision(db,institute):raise HTTPException(409,'Result context changed while loading; retry')
    token=semesters.digest([batch_doc.get('end_year'),batch_doc.get('programme_id'),batch_doc.get('department_id'),sorted(s['_id'] for s in roster),revision])
    await record_access(db,institute,actor,'view',KIND,{'batch':batch},'appeared/outcome editor',len(roster))
    return {'batch':chosen,'completion_year':batch_doc.get('end_year'),'context_token':token,'source_revision':revision,
            'evidence':{k:v for k,v in (evidence or {}).items() if k in ('revision','basis','verified_on','reference','members','updated_at')},'roster':roster}


async def save_evidence(db,institute,actor,batch,body):
    batch=str(oid(batch))
    if body.verified_on>today():raise HTTPException(422,'Evidence verification date cannot be in the future')
    raw=getattr(db,'raw',db)
    current=await editor(db,institute,actor,batch)
    if current['context_token']!=body.context_token:raise HTTPException(409,'Batch/result context changed; reload the editor')
    if type(current['completion_year']) is not int or current['completion_year']>today().year:raise HTTPException(422,'A future or undated cohort cannot be institutional evidence')
    if body.verified_on.year<current['completion_year']:raise HTTPException(422,'Final outcome verification predates the cohort completion year')
    ids=[m.student_id for m in body.members]
    if len(set(ids))!=len(ids) or set(ids)!={s['_id'] for s in current['roster']}:raise HTTPException(422,'Supply each current batch student exactly once')
    if any((not m.appeared and (m.outcome!='pending' or m.clearance_confirmed)) or (m.clearance_confirmed and m.outcome!='successful') for m in body.members):raise HTTPException(422,'Final outcomes/clearances require an appeared student; clearance requires a successful outcome')
    old_revision=(current['evidence'] or {}).get('revision',0)
    if body.revision!=old_revision:raise HTTPException(409,'Evidence changed; reload before saving')
    source_revision=current['source_revision']
    async def operation(session):
        await report_outbox.fence(raw,institute,source_revision,session)
        old=await raw[EVIDENCE].find_one({'_id':oid(batch),'institute_id':institute},session=session)
        if (old or {}).get('revision',0)!=body.revision:raise HTTPException(409,'Evidence changed during save')
        doc={**body.model_dump(mode='json',exclude={'context_token'}),'_id':oid(batch),'institute_id':institute,'programme_id':oid(current['batch']['programme_id']),
             'revision':old_revision+1,'updated_by':actor,'updated_at':stamp(),'eligibility':'confirmed_final_outcomes_with_explicit_clearance'}
        if old:
            await raw['academicPerformanceEvidenceHistory'].insert_one({**old,'_id':f'{batch}:{old_revision}'},session=session)
            result=await raw[EVIDENCE].replace_one({'_id':oid(batch),'revision':old_revision,'institute_id':institute},doc,session=session)
            if result.matched_count!=1:raise HTTPException(409,'Concurrent evidence save')
        else:await raw[EVIDENCE].insert_one(doc,session=session)
        changed=await raw['batchDetails'].update_one({'_id':oid(batch),'institute_id':institute,**ACTIVE},{'$inc':{'api_evidence_revision':1}},session=session)
        if changed.matched_count!=1:raise HTTPException(409,'Batch changed during evidence save')
        image=await raw['batchDetails'].find_one({'_id':oid(batch)},report_outbox.projection('batchDetails'),session=session)
        await raw['report_write_receipts'].update_one({'_id':report_outbox.receipt_id('batchDetails',oid(batch))},{'$set':{'collection':'batchDetails','identity':oid(batch),
              'hash':report_outbox.fingerprint(image),'deleted':False,'institutes':[str(institute)],'checked_at':stamp()}},upsert=True,session=session)
        await raw['reportAccessLog'].insert_one({'institute_id':institute,'user_id':actor,'action':'update','report':KIND,'scope':{'batch':batch,'revision':doc['revision']},'rows':len(ids),'at':stamp()},session=session)
        await report_outbox.changed(raw,[institute],'api_evidence_saved',session)
        return {'revision':doc['revision']}
    try:
        async with await raw.client.start_session() as session:return await session.with_transaction(operation)
    except report_outbox.SourceChanged:raise HTTPException(409,'Result context changed during save; reload the editor')


def workbook(saved,named=False,year=None,search='',status='all'):
    book=Workbook();sheet=book.active;sheet.title='Academic performance'
    sheet.append(['Completion year','Batch','State','X: mean final metric','Y: successful','Z: appeared','API','Success %','Evidence / assumption','Issues'])
    for r in saved['rows']:sheet.append([str(r['year'])+(' (projected)' if r.get('projected') else ''),r.get('batch'),r['state'],r.get('x'),r.get('y'),r.get('z'),r.get('api'),r.get('success_rate'),r.get('assumption'),'; '.join(r['issues'])])
    sheet.append(['Three-year average',saved['average_api']])
    method=book.create_sheet('Method and source')
    for k,v in [('Basis',saved['scope']['basis']),('Method',METHOD),('Rounding',ROUNDING),('Snapshot',saved['report_id']),('Source revision',saved['snapshot']['source_revision'])]:method.append([k,v])
    if named:
        matches=students(saved,year,search,status,page_size=50)
        if matches['total']>5000:raise HTTPException(400,'Named Excel is limited to 5000 students')
        names=book.create_sheet('Student evidence');names.append(['Name','Roll','Enrollment','Year','Batch','Final metric','Inclusion status','Reason'])
        for page in range(1,matches['pages']+1):
            for r in students(saved,year,search,status,page,page_size=50)['items']:names.append([r['name'],r['roll'],r['enrollment'],r['year'],r['batch'],r['metric'],r['state'],r['reason']])
        method.append(['Named explorer filter',json.dumps({'year':year,'search':search,'status':status})])
    for ws in book:
        for row in ws:
            for c in row:
                if isinstance(c.value,str):c.data_type='s'
        ws.freeze_panes='C2'
    for row in sheet.iter_rows(min_row=2,max_row=4):
        for col in (3,6,7):row[col].number_format='0.00'
    output=io.BytesIO();book.save(output);return output.getvalue()


def pdf_html(saved):
    esc=lambda v:html.escape(str(v) if v is not None else 'Unavailable')
    headers=['Year','Batch','X','Y','Z','API','State'];rows=''.join('<tr>'+''.join('<td>'+esc(v)+'</td>' for v in [r['academic_year']+(' (projected)' if r.get('projected') else ''),r.get('batch'),f"{r['x']:.2f}" if r.get('x') is not None else None,r.get('y'),r.get('z'),r.get('api'),r['state']])+'</tr>' for r in reversed(saved['rows']))
    return '<html><head><style>@page{size:A4 landscape;margin:15mm}body{font:12px Arial;color:#253e50}h2,h3{break-after:avoid}table{width:100%;border-collapse:collapse}th,td{padding:12px;border:1px solid #ddd}thead{display:table-header-group}p{line-height:1.7}</style></head><body><h1>Academic Performance Index</h1><h2>'+esc('Final CGPA' if saved['scope']['basis']=='cgpa' else 'Final percentage')+'</h2><p>API = X × Y ÷ Z. Years marked projected have not finished yet.</p><p>Snapshot '+esc(saved['report_id'])+' · source revision '+esc(saved['snapshot']['source_revision'])+'</p><table><thead><tr>'+''.join('<th>'+h+'</th>' for h in headers)+'</tr></thead><tbody>'+rows+'</tbody></table><h2>Three-year average: '+esc(saved['average_api'])+'</h2>'+''.join('<p>'+esc(r['academic_year'])+': '+esc(r.get('assumption'))+' · '+esc('; '.join(r['issues']) or r['state'])+'</p>' for r in saved['rows'])+'<h3>Calculation and source rules</h3><p>'+esc(METHOD)+'</p></body></html>'
