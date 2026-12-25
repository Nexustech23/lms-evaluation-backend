"""Final PO: explicit cohort policies, revision-matched direct and indirect evidence."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
from bson import ObjectId
from fastapi import HTTPException
from app.services import report_direct_po as direct, report_indirect_po as indirect
from app.services import report_jobs, report_store, report_views
from app.services.obe_settings import validate_weights
from app.services.report_po_register import definitions, normal_code

KIND='final-po'
METHOD=('Final PO % = Direct PO % × direct weight / 100 + Indirect PO % × indirect weight / 100. '
        'Weights are explicitly configured per programme/batch/period; there is no default blend. '
        'Direct PO uses applicable CO–PO mapping weights from the same batch and selected semester(s). '
        'Indirect PO uses only the explicitly selected surveys, weighted by their configured survey weights. '
        'All positive-weight inputs must be ready; missing, suppressed or provisional evidence blocks the final score. '
        'Zero-weight components are not required. No reweighting or direct-only fallback is applied. '
        'Percentages share a 0–100 scale but measure different evidence: direct CO target attainment and normalized survey feedback. '
        'The policy period identifies the chosen feedback cycle; direct evidence covers the policy batch/semester scope as of the saved snapshot.')


def policy_issues(policy):
    issues=[]
    try:validate_weights(policy.get('direct_weight'),policy.get('indirect_weight'))
    except ValueError:issues.append('Direct and indirect weights must be finite percentages summing to 100')
    if not isinstance(policy.get('period'),str) or not 0<len(policy['period'].strip())<=100:issues.append('A feedback cycle/period is required')
    semester=policy.get('semester')
    if semester is not None and (type(semester) is not int or not 1<=semester<=20):issues.append('Invalid policy semester')
    entries=policy.get('survey_weights',[])
    if not isinstance(entries,list) or len(entries)>100:return issues+['Invalid survey selection']
    seen=set();total=0
    for row in entries:
        if not isinstance(row,dict):issues.append('Invalid survey weight');continue
        key=str(row.get('survey_id') or '');weight=row.get('weight')
        if not ObjectId.is_valid(key) or key in seen or not indirect.number(weight) or not 0<weight<=100:issues.append('Survey IDs must be valid and unique, with positive weights')
        else:seen.add(key);total+=weight
    if indirect.number(policy.get('indirect_weight')) and policy['indirect_weight']>0 and (not entries or abs(total-100)>1e-6):issues.append('Selected survey weights must sum to 100')
    return list(dict.fromkeys(issues))


def compose(metadata,policies,programmes,direct_source,indirect_source,target_record=None):
    if direct_source and indirect_source and direct_source['snapshot']['source_revision']!=indirect_source['snapshot']['source_revision']:
        raise ValueError('Final PO source revisions do not match')
    target=(target_record or {}).get('value')
    if not indirect.number(target) or not 0<=target<=100:target=None
    rows=[]
    pmap={str(p['_id']):p for p in programmes}
    batches={b['id']:b for b in metadata['filters']['batches']}
    surveys={s['id']:s for s in (indirect_source or {}).get('surveys',[])}
    identities=Counter((str(p.get('programme_id')),str(p.get('batch_id')),p.get('period') if isinstance(p.get('period'),str) else '',p.get('semester') if type(p.get('semester')) is int else None) for p in policies)
    for policy in policies:
        pid=str(policy.get('programme_id') or '');bid=str(policy.get('batch_id') or '')
        if pid not in pmap or bid not in batches or batches[bid].get('programme_id')!=pid:continue
        issues=policy_issues(policy);family,states=definitions(pmap[pid])
        identity=(pid,bid,policy.get('period') if isinstance(policy.get('period'),str) else '',policy.get('semester') if type(policy.get('semester')) is int else None)
        if identities[identity]>1:issues.append('Duplicate cohort/period policies require review')
        if states['PO']!='documented':issues.append('Valid programme PO definitions are required')
        dw=policy.get('direct_weight');iw=policy.get('indirect_weight');semester=policy.get('semester')
        selected=[]
        if not issues and iw>0:
            for entry in policy.get('survey_weights',[]):
                survey=surveys.get(str(entry['survey_id']))
                if not survey or survey['programme_id']!=pid or survey['batch_id']!=bid or survey['period']!=policy['period']:
                    issues.append('A selected survey is missing or belongs to another programme, batch or period')
                else:selected.append((survey,entry['weight']))
        courses=[c for c in (direct_source or {}).get('courses',[]) if c['programme_id']==pid and c['batch_id']==bid and (semester is None or c['semester']==semester)]
        columns=[{'code':normal_code(p['code']),'statement':p['statement']} for p in family['PO'] if not p['issues']]
        dvalues={p['code']:p for p in direct.roll_up(courses,columns,None)} if not issues and dw>0 else {}
        cells=[]
        for column in columns:
            code=column['code'];d=dvalues.get(code);dvalue=d.get('percent') if d and d['status']=='ready' else None
            evidence=[]
            for survey,weight in selected:
                cell=next((p for p in survey['po'] if p['code']==code),None)
                evidence.append({'survey_id':survey['id'],'survey':survey['title'],'category':survey['category'],'weight':weight,
                    'percent':cell['percent'] if cell else None,'state':cell['state'] if cell else 'not_mapped'})
            iready=bool(evidence) and all(p['state']=='ready' and p['percent'] is not None for p in evidence)
            ivalue=sum(p['percent']*p['weight']/100 for p in evidence) if iready else None
            ready=not issues and (dw==0 or dvalue is not None) and (iw==0 or ivalue is not None)
            result=round(((dvalue or 0)*dw+(ivalue or 0)*iw)/100,2) if ready else None
            cells.append({**column,'direct':dvalue,'indirect':round(ivalue,2) if ivalue is not None else None,
                'percent':result,'state':'ready' if ready else 'needs_configuration' if issues else 'incomplete',
                'met':result>=target if ready and target is not None else None,
                'direct_courses':len(courses),'direct_state':(d or {}).get('status','not_required' if dw==0 else 'missing'),
                'surveys':evidence})
        rows.append({'id':str(policy['_id']),'title':f"{pmap[pid].get('programme_name','')} · {batches[bid]['name']} · {policy.get('period','')}",
            'programme_id':pid,'programme':pmap[pid].get('programme_name',''),'batch_id':bid,'batch':batches[bid]['name'],
            'period':policy.get('period') if isinstance(policy.get('period'),str) else '', 'semester':semester,
            'direct_weight':dw if indirect.number(dw) else None,'indirect_weight':iw if indirect.number(iw) else None,
            'survey_weights':[{'survey_id':s['id'],'survey':s['title'],'category':s['category'],'weight':w} for s,w in selected],
            'issues':list(dict.fromkeys(issues)),'po':cells,'state':'needs_configuration' if issues else 'ready' if cells and all(p['state']=='ready' for p in cells) else 'incomplete'})
    dependency=lambda data: {'report_id':data['report_id'],'source_revision':data['snapshot']['source_revision']} if data else None
    return {**{k:metadata[k] for k in ('institute','filters','scope','scope_labels')},'generated_at':datetime.now(timezone.utc).isoformat(),
        'method':METHOD,'rules':'final-po-v1','target':target,'target_record':target_record,'policies':rows,
        'dependencies':{'direct':dependency(direct_source),'indirect':dependency(indirect_source)}}


async def inputs(db,institute,programme=None,batch=None,semester=None):
    metadata=await direct.consolidated.catalogue.build(db,institute,programme=programme,batch=batch,semester=semester)
    query={'institute_id':institute,'is_deleted':{'$ne':True},'deleted':{'$ne':True}}
    if programme:query['programme_id']=ObjectId(programme)
    if batch:query['batch_id']=ObjectId(batch)
    if semester:query['semester']=semester
    policies=await db['finalPoPolicies'].find(query).limit(1001).to_list(1001)
    if len(policies)>1000:raise HTTPException(400,'Choose a smaller policy scope')
    programmes=await db['programmeDetails'].find({'institute_id':institute,'is_deleted':{'$ne':True},'deleted':{'$ne':True}},{'programme_name':1,'po':1,'pso':1}).to_list(None)
    return metadata,policies,programmes


async def calculate(db,job,revision,commit):
    institute=ObjectId(job['institute_id']);scope={k:job.get(k) for k in ('programme','batch','semester')}
    created=job['created_at'].replace(tzinfo=timezone.utc) if job['created_at'].tzinfo is None else job['created_at']
    if (datetime.now(timezone.utc)-created).total_seconds()>1800:raise RuntimeError('Final PO dependencies did not become available in time')
    metadata,policies,programmes=await inputs(db,institute,**scope)
    valid=[p for p in policies if not policy_issues(p)]
    dsource=isource=None
    if any(p['direct_weight']>0 for p in valid):dsource=await report_views.dependency(db,institute,direct.KIND,**scope,revision=revision,requested_at=created,tolerate=job.get('tolerate_changes',False))
    if any(p['indirect_weight']>0 for p in valid):isource=await report_views.dependency(db,institute,indirect.KIND,**scope,revision=revision,requested_at=created,tolerate=job.get('tolerate_changes',False))
    targets=await direct.get_targets(db,institute)
    report=compose(metadata,policies,programmes,dsource,isource,targets.get('final_po_attainment'))
    result=await report_jobs.collection(db).update_one(report_jobs.ownership(job),{'$set':{'progress':{'processed':len(policies),'total':len(policies)}}})
    if result.matched_count!=1:raise report_jobs.LeaseLost()
    generation=await report_store.reserve(db,institute,job['scope_key'],scope,KIND)
    await report_store.publish(db,institute,job['scope_key'],generation,report,commit=commit,source_revision=revision,report_type=KIND)


async def read(db,institute,programme=None,batch=None,semester=None,report_id=None,rebuild=False):
    return await direct.read(db,institute,programme,batch,semester,report_id,rebuild,kind=KIND)


def view(report,period=None,search='',page=1,export=False):
    rows=[r for r in report['policies'] if (not period or r['period']==period) and (not search.strip() or search.strip().casefold() in r['title'].casefold())]
    pages=max(1,(len(rows)+7)//8);page=min(page,pages)
    cells=[p for r in rows for p in r['po']]
    return {**{k:v for k,v in report.items() if k!='policies'},'selection':{'period':period,'search':search},
        'periods':sorted({r['period'] for r in report['policies']}),
        'summary':{'policies':len(rows),'ready':sum(p['percent'] is not None for p in cells),
                   'met':sum(p['met'] is True for p in cells) if report['target'] is not None else None,
                   'attention':sum(r['state']!='ready' for r in rows)},
        'policies':{'items':rows if export else rows[(page-1)*8:page*8],'total':len(rows),'page':page,'pages':pages}}


def workbook(data):
    import io
    from openpyxl import Workbook
    book=Workbook();sheet=book.active;sheet.title='Final PO'
    sheet.append(['Programme','Batch','Period','Semester','PO','Direct %','Indirect %','Direct weight','Indirect weight','Final %','Target %','Met','State','Direct state','Direct courses'])
    evidence=book.create_sheet('Survey contributions');evidence.append(['Policy','PO','Survey','Category','Weight','Score %','State'])
    checks=book.create_sheet('Policies');checks.append(['Policy','State','Issues'])
    for r in data['policies']['items']:
        checks.append([r['title'],r['state'],'; '.join(r['issues'])])
        for p in r['po']:
            sheet.append([r['programme'],r['batch'],r['period'],r['semester'],p['code'],p['direct'],p['indirect'],r['direct_weight'],r['indirect_weight'],p['percent'],data['target'],p['met'],p['state'],p['direct_state'],p['direct_courses']])
            for s in p['surveys']:evidence.append([r['title'],p['code'],s['survey'],s['category'],s['weight'],s['percent'],s['state']])
    meta=book.create_sheet('Method')
    for k in ('institute','report_id','generated_at','method','scope_labels','selection','target_record','dependencies'):meta.append([k,str(data.get(k))])
    for ws in book:
        ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
        for row in ws:
            for c in row:
                if isinstance(c.value,str):c.data_type='s'
        for column in ws.columns:ws.column_dimensions[column[0].column_letter].width=24
    output=io.BytesIO();book.save(output);return output.getvalue()


def pdf_html(data):
    import html
    e=lambda v:html.escape(str(v if v is not None else '—'))
    content=[]
    for r in data['policies']['items']:
        rows=''.join('<tr>'+''.join(f'<td>{e(v)}</td>' for v in (p['code'],p['direct'],p['indirect'],p['percent'],p['met'],p['state']))+'</tr>' for p in r['po'])
        evidence=''.join(f"<p>{e(p['code'])}: {e(p['surveys'])}; direct courses: {e(p['direct_courses'])}, state {e(p['direct_state'])}</p>" for p in r['po'])
        content.append(f"<h2>{e(r['title'])}</h2><p>Semester: {e(r['semester'])}; weights: {e(r['direct_weight'])}% direct / {e(r['indirect_weight'])}% indirect. Target: {e(data['target'])}%</p><p>{e(r['issues'])}</p><table><thead><tr><th>PO</th><th>Direct %</th><th>Indirect %</th><th>Final %</th><th>Met</th><th>Status</th></tr></thead><tbody>{rows}</tbody></table>{evidence}")
    return f"<html><head><meta charset='utf-8'><style>@page{{size:A4 landscape;margin:14mm}}body{{font:11px Arial;color:#253e50}}table{{border-collapse:collapse;width:100%}}td,th{{padding:8px;border:1px solid #ccd7df;text-align:left}}tr{{break-inside:avoid}}thead{{display:table-header-group}}p{{overflow-wrap:anywhere;line-height:1.6}}</style></head><body><h1>Final PO Attainment</h1><p>{e(data['institute'])} · {e(data.get('report_id'))}</p><p>{e(data['scope_labels'])} · {e(data['selection'])}</p><p>{e(data['method'])}</p><p>Sources: {e(data['dependencies'])}; target record: {e(data['target_record'])}</p>{''.join(content) or '<p>No explicit final PO policy in this scope.</p>'}</body></html>"


def pdf_rows(data):
    return sum(len(r['po'])+sum(len(p['surveys']) for p in r['po']) for r in data['policies']['items'])
