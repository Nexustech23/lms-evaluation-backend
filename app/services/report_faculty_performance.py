"""Result-based teaching evidence; no invented faculty rating or causal league table."""
import asyncio
import html
import io
from datetime import datetime, timezone
from bson import ObjectId
from openpyxl import Workbook
from app.services import report_faculty_load as allocations, report_course_pass as results
from app.services import report_direct_po as saved, report_jobs, report_store

KIND='faculty-performance'
METHOD=('Teaching evidence joins current saved faculty allocations to course-offering final transcript results. '
        'Pass % = passed / classified course results × 100; faculty summaries sum publishable passed and classified '
        'course-result counts, never average course percentages. The same student in different courses contributes '
        'different course results; these counts are not unique students. Only exact offering IDs are joined. '
        'The existing result service resolves legacy transcript references, excludes stale/conflicting/unclassified grades '
        'and hides counts/rates below 10 classified students per offering. Suppressed offerings are excluded from faculty '
        'result totals, never treated as zero. Partial totals are labelled. Current allocation does not establish historical '
        'teaching responsibility. Results depend on cohort, assessment and subject context; no causal faculty ranking, '
        'overall teaching-quality score, delivered-hours metric or invented appraisal is produced. '
        'Teaching feedback, when explicitly recorded, uses normalized 0–100 rating histograms, weighted by response count. '
        'The latest named feedback cycle is used per offering; duplicates require review. Under 10 responses are hidden. '
        'Feedback response totals are course responses, not unique students. Synthetic inputs are labelled in course evidence.')


def compose(load,passed):
    courses={r['id']:r for r in passed['courses']['items']} if passed else {}
    rows=[]
    for teacher in load['faculty_load']:
        assigned=[c for c in load['courses']['items'] if c['allocation']=='assigned' and c['faculty_id']==teacher['id']]
        evidence=[]
        for c in assigned:
            r=courses.get(c['id']) or {}
            evidence.append({**{k:c[k] for k in ('id','name','code','programme','programme_id','department','department_id','batch','batch_id','semester')},
                'credits':c['credits'],'recorded_periods':c['periods'],
                **{k:r.get(k) for k in ('appeared','passed','failed','pass_pct','low_n','needs_review','unclassified','stale','conflicts')},
                'status':r.get('status','no_results')})
        visible=[c for c in evidence if c['status']=='available']
        n=sum(c['appeared'] for c in visible);p=sum(c['passed'] for c in visible)
        rows.append({'id':teacher['id'],'name':teacher['name'],'employee_code':teacher['employee_code'],
            'designation':teacher['designation'],'inactive':teacher['inactive'],'courses':evidence,
            'allocated':len(evidence),'available':len(visible),'suppressed':sum(c['status']=='suppressed' for c in evidence),
            'no_results':sum(c['status']=='no_results' for c in evidence),'review':sum(bool(c['needs_review']) for c in evidence),
            'classified_results':n if visible else None,'passed_results':p if visible else None,
            'pass_pct':round(p/n*100,1) if n else None,'partial':len(visible)!=len(evidence),
            'feedback_score':None,'feedback_state':'not_collected'})
    return {**{k:load[k] for k in ('institute','filters','scope','scope_labels')},
        'generated_at':datetime.now(timezone.utc).isoformat(),'rules':'faculty-performance-v2','method':METHOD,
        'faculty':rows,'allocation_gaps':{'unassigned':load['summary']['unassigned'],'unresolved':load['summary']['unresolved']},
        'unresolved_transcript_entries':passed['unresolved_entries'] if passed else 0,
        'result_method':results.NOTE,'feedback_state':'not_collected'}


async def build(db,institute,programme=None,batch=None,semester=None):
    load=await allocations.build(db,institute,programme=programme,batch=batch,semester=semester,export=True,session='all')
    passed=await results.build(db,institute,programme=programme,batch=batch,semester=semester,export=True) if load['faculty_load'] else None
    from app.services.faculty_feedback_evidence import attach
    return await attach(db,institute,compose(load,passed))


async def calculate(db,job,revision,commit):
    institute=ObjectId(job['institute_id']);scope={k:job.get(k) for k in ('programme','batch','semester')}
    report=await build(db,institute,**scope)
    updated=await report_jobs.collection(db).update_one(report_jobs.ownership(job),{'$set':{'progress':{'processed':len(report['faculty']),'total':len(report['faculty'])}}})
    if updated.matched_count!=1:raise report_jobs.LeaseLost()
    generation=await report_store.reserve(db,institute,job['scope_key'],scope,KIND)
    await report_store.publish(db,institute,job['scope_key'],generation,report,commit=commit,source_revision=revision,report_type=KIND)


async def read(db,institute,programme=None,batch=None,semester=None,report_id=None,rebuild=False):
    result=await saved.read(db,institute,programme,batch,semester,report_id,rebuild,kind=KIND)
    if not report_id and result.get('data') and result['data'].get('rules')!='faculty-performance-v2':
        from app.services import report_outbox
        job=await report_jobs.ensure_refresh(db,institute,programme,batch,semester,report_type=KIND,
                                             revision=await report_outbox.revision(db,institute))
        result.update(stale=True,state='failed' if job['state']=='failed' else 'updating',job=report_jobs.public_status(job))
    return result


def view(report,period=None,search='',page=1,export=False):
    # There is no invented year/period field: academic scope is programme/batch/semester.
    rows=[r for r in report['faculty'] if not search.strip() or search.strip().casefold() in ' '.join([r['name'],r['employee_code'],*[c['name'] for c in r['courses']]]).casefold()]
    pages=max(1,(len(rows)+7)//8);page=min(page,pages)
    return {**{k:v for k,v in report.items() if k!='faculty'},'selection':{'search':search},
        'comparison':[{**{k:r.get(k) for k in ('id','name','employee_code','allocated','available','pass_pct','feedback_score','feedback_courses','partial','review')},
                       'page':i//8+1} for i,r in enumerate(rows)],
        'summary':{'faculty':len(rows),'allocated':sum(r['allocated'] for r in rows),'available':sum(r['available'] for r in rows),
                   'attention':sum(r['partial'] or r['review']>0 for r in rows)},
        'faculty':{'items':rows if export else rows[(page-1)*8:page*8],'total':len(rows),'page':page,'pages':pages}}


def workbook(data):
    book=Workbook();sheet=book.active;sheet.title='Faculty result evidence'
    sheet.append(['Faculty','Employee code','Designation','Allocated offerings','Publishable offerings','Classified course results','Passed course results','Pass % (publishable only)','Partial','Review offerings','Feedback state','Feedback score %','Course feedback responses'])
    courses=book.create_sheet('Course evidence')
    courses.append(['Faculty','Employee code','Course','Course code','Programme','Batch','Semester','Result status','Classified results','Passed','Failed','Pass %','Needs review','Unclassified','Stale','Conflicts'])
    for r in data['faculty']['items']:
        sheet.append([r['name'],r['employee_code'],r['designation'],r['allocated'],r['available'],r['classified_results'],r['passed_results'],r['pass_pct'],r['partial'],r['review'],r['feedback_state'],r.get('feedback_score'),r.get('feedback_responses')])
        for c in r['courses']:courses.append([r['name'],r['employee_code'],c['name'],c['code'],c['programme'],c['batch'],c['semester'],c['status'],c['appeared'],c['passed'],c['failed'],c['pass_pct'],c['needs_review'],c['unclassified'],c['stale'],c['conflicts']])
    feedback=book.create_sheet('Teaching feedback')
    feedback.append(['Faculty','Employee code','Course','Batch','Semester','Period','Score %','Responses','State','Synthetic'])
    for r in data['faculty']['items']:
        for course in r['courses']:
            f=course.get('feedback',{})
            feedback.append([r['name'],r['employee_code'],course['name'],course['batch'],course['semester'],f.get('period'),f.get('score'),f.get('responses'),f.get('state','not_collected'),f.get('synthetic')])
    info=book.create_sheet('Method')
    for k in ('institute','report_id','generated_at','scope_labels','selection','method','result_method','allocation_gaps','unresolved_transcript_entries','feedback_state'):info.append([k,str(data.get(k))])
    for ws in book:
        ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
        for row in ws:
            for c in row:
                if isinstance(c.value,str):c.data_type='s'
        for col in ws.columns:ws.column_dimensions[col[0].column_letter].width=24
    out=io.BytesIO();book.save(out);return out.getvalue()


def pdf_rows(data):return sum(len(r['courses'])+1 for r in data['faculty']['items'])


def pdf_html(data):
    e=lambda v:html.escape(str(v if v is not None else '—'));sections=[]
    for r in data['faculty']['items']:
        rows=''.join('<tr>'+''.join(f'<td>{e(v)}</td>' for v in (
            f"{c['name']} ({c['code']})\n{c['programme']} · {c['department']}\n{c['batch']} / Semester {c['semester']}",
            c['status']+(' / review source results' if c['needs_review'] else '')+
                (f"\nTeaching feedback: {e(c['feedback'].get('score'))}%; n={e(c['feedback'].get('responses'))}; {c['feedback'].get('period') or '—'}"+
                    ('; DEMO ONLY' if c['feedback'].get('synthetic') else '') if c.get('feedback') else ''),
            f"{e(c['passed'])} / {e(c['appeared'])}",c['failed'],c['pass_pct'],
            f"Unclassified: {e(c['unclassified'])}; stale: {e(c['stale'])}; conflicting: {e(c['conflicts'])}"))+'</tr>' for c in r['courses'])
        sections.append(f"<section><h2>{e(r['name'] or 'Name not recorded')} · {e(r['employee_code'])}</h2><p>Allocated: {r['allocated']}; publishable: {r['available']}; classified course results: {e(r['classified_results'])}; passed: {e(r['passed_results'])}; pass %: {e(r['pass_pct'])}; partial: {e(r['partial'])}; teaching feedback: {e(r.get('feedback_score'))}% ({e(r.get('feedback_state'))})</p><table><thead><tr><th>Course and academic scope</th><th>Result status</th><th>Passed / classified</th><th>Failed</th><th>Pass %</th><th>Excluded entries</th></tr></thead><tbody>{rows}</tbody></table></section>")
    return f"<html><head><meta charset='utf-8'><style>@page{{size:A4 landscape;margin:14mm}}body{{font:10px Arial;color:#253e50}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccd7df;padding:7px;text-align:left;white-space:pre-line;overflow-wrap:anywhere}}th:first-child{{width:30%}}th:last-child{{width:28%}}thead{{display:table-header-group}}tr,section{{break-inside:avoid}}h2{{break-after:avoid}}p{{line-height:1.6;overflow-wrap:anywhere}}</style></head><body><h1>Faculty Teaching Performance — Result evidence</h1><p>{e(data['institute'])} · {e(data.get('report_id'))} · {e(data['generated_at'])}</p><p>{e(data['scope_labels'])} · {e(data['selection'])}</p><p>{e(data['method'])}</p><p>Allocation gaps: {e(data['allocation_gaps'])}; unmatched transcript entries: {e(data['unresolved_transcript_entries'])}</p>{''.join(sections) or '<p>No resolved faculty allocations in this scope.</p>'}</body></html>"
