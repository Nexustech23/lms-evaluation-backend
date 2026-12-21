"""Aggregate-only email content prepared from revision-bound report snapshots."""
import html
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit
from bson import ObjectId
from app.core.config import settings
from app.services import report_store, report_outbox, report_jobs
from app.services.reports_attainment_runs import scope_key

# Labels, existing UI paths and the only aggregate fields allowed into emails.
REPORTS = {
 'course-outcome-register': ('Course Outcome Register', [('documented','Courses with COs'),('missing','Missing COs'),('incomplete','Needs review')]),
 'programme-outcome-register': ('Programme Outcome Register', [('po_entries','PO definitions'),('pso_entries','PSO definitions'),('needs_review','Needs review')]),
 'course-po-matrix': ('Course–PO Mapping Matrix', [('total','Courses'),('with_matrix','Saved matrices'),('missing','Missing matrices'),('partial','Incomplete matrices')]),
 'credit-distribution': ('Curriculum Credit Distribution', [('credits','Recorded credits'),('courses','Course offerings'),('needs_review','Needs review')]),
 'curriculum-structure': ('Curriculum Structure Report', [('courses','Course offerings'),('semesters','Semesters'),('needs_classification','Needs classification')]),
 'consolidated-co': ('Consolidated CO Attainment', [('assessed','Assessed COs'),('met','CO targets met'),('attention','Courses needing attention')]),
 'direct-po': ('Direct PO Attainment', [('included','Included courses'),('assessed','Assessed POs'),('met','PO targets met')]),
 'pso-attainment': ('PSO Attainment — Direct Assessment', [('included','Included courses'),('assessed','Assessed PSOs'),('met','PSO targets met')]),
 'indirect-po': ('Indirect PO Attainment', [('surveys','Surveys'),('assessed','Assessed survey POs'),('met','PO targets met')]),
 'final-po': ('Final PO Attainment', [('policies','Cohort policies'),('ready','Available PO results'),('met','PO targets met')]),
 'faculty-performance': ('Faculty Teaching Performance', [('faculty','Faculty with allocations'),('available','Publishable course results'),('attention','Faculty needing review')]),
 'faculty-teaching-load': ('Faculty Teaching Load', [('assigned','Assigned courses'),('unassigned','Unassigned courses'),('gaps','Allocation gaps')]),
 'course-pass-percentage': ('Course-wise Pass Percentage', [('courses','Course offerings'),('available','Available pass rates'),('below_target','Courses below benchmark')]),
 'result-analysis': ('Result Analysis', [('pass_pct','Pass percentage'),('appeared','Students with results'),('average_cgpa','Average CGPA')]),
}
SAVED = frozenset(('consolidated-co','direct-po','pso-attainment','indirect-po','final-po','faculty-performance'))

class WaitingForSnapshot(Exception): pass

def app_url():
    value=settings.REPORTS_APP_URL.strip().rstrip('/')
    parsed=urlsplit(value)
    return value if parsed.scheme in ('http','https') and parsed.netloc and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment else ''

def summary(kind, report):
    if kind in SAVED:
        from app.services import report_consolidated_co,report_direct_po,report_pso_attainment,report_indirect_po,report_final_po,report_faculty_performance
        module={'consolidated-co':report_consolidated_co,'direct-po':report_direct_po,'pso-attainment':report_pso_attainment,'indirect-po':report_indirect_po,'final-po':report_final_po,'faculty-performance':report_faculty_performance}[kind]
        values=module.view(report)['summary']
    else: values=report.get('summary',{})
    # Preserve missing and suppressed values; never inspect individual result rows.
    hidden=values.get('state') in ('suppressed','suppressed_neighbour')
    return [{'label':label,'value':None if hidden else values.get(key)} for key,label in REPORTS[kind][1]]

async def snapshot(db,institute,kind,scope,revision):
    await db['report_source_revisions'].update_one({'_id':str(institute)},
        {'$setOnInsert':{'revision':0}},upsert=True)
    key=scope_key(institute,**scope);stored_kind=kind if kind in SAVED else 'email-'+kind
    latest=await report_store.latest_id(db,institute,key,stored_kind)
    report=await report_store.load(db,institute,latest,key,stored_kind) if latest else None
    stamp=report.get('snapshot',{}).get('calculated_at') if report else None
    try:
        calculated=datetime.fromisoformat(stamp) if isinstance(stamp,str) else stamp
        calculated=calculated.replace(tzinfo=timezone.utc) if calculated.tzinfo is None else calculated
        recent=timedelta(0)<=datetime.now(timezone.utc)-calculated<timedelta(hours=24)
    except (TypeError,ValueError,AttributeError):recent=False
    if report and recent and report.get('snapshot',{}).get('source_revision')==revision:return report
    if kind in SAVED:
        job=await report_jobs.request_build(db,institute,**scope,report_type=kind,requested_revision=revision)
        await report_jobs.dispatch(job)
        raise WaitingForSnapshot()
    # Preparation is separate from SMTP delivery. Catalogue snapshots never
    # replace the interactive reports' normal heads or section contracts.
    from app.services import report_co_register,report_po_register,report_course_po,report_credit_distribution,report_curriculum_structure,report_faculty_load,report_course_pass,reports_result_analysis
    builders={'course-outcome-register':report_co_register.build,'programme-outcome-register':report_po_register.build,
      'course-po-matrix':report_course_po.build,'credit-distribution':report_credit_distribution.build,
      'curriculum-structure':report_curriculum_structure.build,'faculty-teaching-load':report_faculty_load.build,
      'course-pass-percentage':report_course_pass.build,'result-analysis':reports_result_analysis.build_result_analysis}
    options={} if kind=='result-analysis' else {'export':True}
    build_scope={'programme':scope.get('programme')} if kind=='programme-outcome-register' else scope
    report=await builders[kind](db,institute,**build_scope,**options)
    generation=await report_store.reserve(db,institute,key,scope,stored_kind)
    async def commit(advance,doc):
        async def publish(session):
            await report_outbox.fence(db,institute,revision,session);await advance(session)
        async with await db.client.start_session() as session:await session.with_transaction(publish)
    return await report_store.publish(db,institute,key,generation,report,commit=commit,source_revision=revision,report_type=stored_kind)

async def prepare(db,institute,config,run_id):
    revision=await report_outbox.revision(db,institute);scope={k:config.get(k) for k in ('programme','batch','semester')}
    labels=[]
    for field,collection,name in [('programme','programmeDetails','programme_name'),('batch','batchDetails','batch_name')]:
        row=await db[collection].find_one({'_id':ObjectId(scope[field]),'institute_id':institute}) if scope[field] else None
        labels.append(row.get(name,field.title()) if row else 'All '+field+'s')
    labels.append('Semester '+str(scope['semester']) if scope['semester'] else 'All semesters')
    scope_label=' · '.join(labels)
    blocks=[]
    for kind in config['reports']:
        report=await snapshot(db,institute,kind,scope,revision)
        query=urlencode({k:v for k,v in scope.items() if v is not None})
        url=f'{app_url()}/admin/reports/{kind}'+('?' +query if query else '') if app_url() else None
        blocks.append({'kind':kind,'title':REPORTS[kind][0],'metrics':summary(kind,report),
          'report_id':report['report_id'],'calculated_at':report.get('snapshot',{}).get('calculated_at'),
          'scope':report.get('scope_labels',scope),'url':url})
    if revision!=await report_outbox.revision(db,institute):raise report_outbox.SourceChanged()
    stamp=datetime.now(timezone.utc).isoformat()
    subject=f"{config['name']}: scheduled academic reports"
    intro=f'Report figures prepared at {stamp}. Live dashboard figures may change after this snapshot.'
    text=[subject,scope_label,intro,'']
    body=[f'<h2>{html.escape(subject)}</h2><p>{html.escape(scope_label)}</p><p>{html.escape(intro)}</p>']
    for block in blocks:
        text.append(block['title']);body.append('<h3>'+html.escape(block['title'])+'</h3><ul>')
        for item in block['metrics']:
            value='Not available / protected' if item['value'] is None else str(item['value'])
            text.append(f"{item['label']}: {value}");body.append(f"<li>{html.escape(item['label'])}: <b>{html.escape(value)}</b></li>")
        body.append('</ul>');text.append('Snapshot: '+block['report_id'])
        if block['kind']=='programme-outcome-register':
            note='Programme-wide definitions; batch and semester filters do not change these definitions.'
            text.append(note);body.append('<p>'+note+'</p>')
        if block['url']:
            text.append('Open current report: '+block['url']);body.append(f'<p><a href="{html.escape(block["url"],quote=True)}">Open current report</a></p>')
        text.append('')
    url=f'{app_url()}/admin/reports/automated-email-reporting?run={run_id}' if app_url() else None
    if url:text.append('View this saved email: '+url);body.append(f'<p><a href="{html.escape(url,quote=True)}">View this saved email</a></p>')
    text.append('Aggregate reporting only. No student or faculty names are included.')
    body.append('<p>Aggregate reporting only. No student or faculty names are included.</p>')
    return {'subject':subject,'text':'\n'.join(text),'html':"<div style='font:14px Arial,sans-serif;color:#233b4d'>"+''.join(body)+'</div>',
      'reports':blocks,'prepared_at':stamp,'source_revision':revision,'snapshot_url':url}
