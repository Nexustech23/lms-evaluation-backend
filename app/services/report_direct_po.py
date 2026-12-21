"""Direct PO attainment from a frozen direct CO dependency and validated mappings.

No student records are copied to this report. All inputs are fenced to the same
source revision by the existing report worker's publication transaction.
"""
import asyncio
from collections import Counter
from datetime import datetime, timezone
import html
import io
import logging
import re

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from app.services import report_consolidated_co as consolidated
from app.services import report_course_po as mapping
from app.services import report_jobs, report_outbox, report_store, report_views
from app.services.report_po_register import normal_code
from app.services.reports_attainment import po_attainment
from app.services.reports_attainment_runs import scope_key
from app.services.reports_scorecard import get_targets

KIND='direct-po'
METHOD=('Direct PO % = sum of mapping weights from COs meeting their saved CO target / sum of applicable positive '
    'CO–PO mapping weights × 100. Internal and external assessments are both direct; survey results and the final '
    'direct/indirect blending weight are excluded. Course results use the existing Excel-compatible PO formula. '
    'Programme totals sum attained and applicable weights, never average course percentages. Programmes remain separate. '
    'Explicit zero mapping is valid non-correlation; missing mapping is not zero. Missing positive-weight CO evidence '
    'blocks that course/PO result. Totals based on only some eligible courses are provisional, with no official target verdict. '
    'Course percentages are rounded to two decimals and programme percentages to one, matching the existing report.')


def course_result(co_course, matrix_course, columns, target, *, family='PO'):
    """A complete mapping is required; unrelated unassessed COs with weight zero do not become failures."""
    fields=('id','name','code','programme','programme_id','department','department_id','batch','batch_id','semester')
    row={key:co_course.get(key) for key in fields}
    issues=[]
    if not matrix_course or matrix_course['status']!='recorded':
        issues.extend(mapping.ISSUES.get(k,k).replace('PO',family) for k in (matrix_course or {}).get('issues', ['missing_matrix']))
    co_values={normal_code(c['code']):c for c in co_course.get('cos',[])}
    co_rows=(matrix_course or {}).get('co_rows',[])
    if {normal_code(c['code']) for c in co_rows}!=set(co_values):
        issues.append('CO definitions do not match the saved consolidated CO evidence.')
    if co_course.get('issues'):issues.extend(co_course['issues'])
    if not columns:issues.append(f'Programme {family} definitions are missing or invalid.')
    cells={}
    for column in columns:
        code=column['code'];evidence=[]
        for co in co_rows:
            value=co_values.get(normal_code(co['code']),{})
            weight=co['weights'].get(code)
            score=consolidated.finite(value.get('score'));co_target=consolidated.finite(value.get('target'))
            applicable=mapping.valid_weight(weight) and weight>0
            usable=score is not None and co_target is not None and value.get('status')=='ready'
            evidence.append({'code':co['code'],'statement':co['statement'],'score':score,'target':co_target,'weight':weight,
                'applicable':applicable,'attained':score>=co_target if usable and applicable else None,
                'counted_weight':0 if mapping.valid_weight(weight) and weight==0 else weight if usable and applicable and score>=co_target else 0 if usable and applicable else None,
                'reason':'Zero mapping: not applicable' if weight==0 else 'Missing or invalid mapping' if not mapping.valid_weight(weight)
                    else 'CO result unavailable' if not usable else 'CO target met' if score>=co_target else 'CO below target'})
        positive=[c for c in evidence if c['applicable']]
        state='needs_configuration' if issues else 'not_mapped' if not positive else 'incomplete' if any(c['attained'] is None for c in positive) else 'ready'
        percent=level=numerator=denominator=None
        if state=='ready':
            # Reuse the established binary CO-target/mapping-weight formula, not a new level-weighted average.
            matrix={c['code']:{code:c['weight']} for c in positive}
            values=po_attainment([c['code'] for c in positive],{c['code']:c['score'] for c in positive},
                positive[0]['target'],matrix)
            # All CO targets in a consolidated course must come from the same saved configuration.
            if len({c['target'] for c in positive})!=1:state='needs_configuration'
            else:
                calc=values.get(code,{})
                percent,level=calc.get('percent'),calc.get('level')
                numerator,denominator=calc.get('attained_weight'),calc.get('total_weight')
        elif state=='not_mapped':numerator=denominator=0
        cells[code]={'code':code,'statement':column['statement'],'status':state,'percent':percent,'level':level,'attained_weight':numerator,
            'total_weight':denominator,'target':target,'attained':percent>=target if percent is not None and target is not None else None,
            'evidence':evidence}
    states=[p['status'] for p in cells.values()]
    included=any(s=='ready' for s in states)
    state='needs_configuration' if issues else 'partial' if any(s in ('incomplete','needs_configuration') for s in states) and included else 'incomplete' if any(s in ('incomplete','needs_configuration') for s in states) else 'ready' if included else 'not_mapped'
    return {**row,'status':state,'included':included,'issues':list(dict.fromkeys(issues)), 'mapping_status':(matrix_course or {}).get('status','missing'),
        'co_status':co_course['status'],'po':cells}


def compose(co_report, matrix_report, target_record=None, *, family='PO', method=None):
    if family not in ('PO','PSO'):raise ValueError('Unsupported outcome family')
    target=consolidated.finite((target_record or {}).get('value'))
    if target is not None and not 0<=target<=100:target=None
    groups=[]
    for group in matrix_report['groups']:
        columns=[c for c in group['columns'] if c['declared'] and re.fullmatch(family+r'\d+',c['code'])]
        groups.append({'id':group['id'],'name':group['name'],'columns':columns})
    lookup={g['id']:g for g in groups};matrices={c['id']:c for c in matrix_report['courses']['items']}
    rows=[course_result(c,matrices.get(c['id']),lookup.get(c.get('programme_id') or 'unassigned',{}).get('columns',[]),target,family=family) for c in co_report['courses']]
    return {**{k:co_report[k] for k in ('institute','scope','scope_labels','filters')},'generated_at':datetime.now(timezone.utc).isoformat(),
        'dependency':{'report_id':co_report['report_id'],'calculated_at':co_report['generated_at'],'source_revision':co_report['snapshot']['source_revision']},
        'target':target,'target_record':{k:v for k,v in (target_record or {}).items() if k in ('set_at','review_by','review_due')},
        'groups':groups,'courses':rows,'method':method or METHOD,'outcome_family':family,
        'rules':'direct-po-v1' if family=='PO' else 'pso-direct-v1'}


async def calculate(db,job,revision,commit):
    institute=ObjectId(job['institute_id']);scope={k:job.get(k) for k in ('programme','batch','semester')}
    created=job['created_at'].replace(tzinfo=timezone.utc) if job['created_at'].tzinfo is None else job['created_at']
    if (datetime.now(timezone.utc)-created).total_seconds()>1800:raise RuntimeError('Consolidated CO dependency did not become available in time')
    result=await report_jobs.collection(db).update_one(report_jobs.ownership(job),{'$set':{'progress':{'state':'waiting_for_consolidated_co'}}})
    if result.matched_count!=1:raise report_jobs.LeaseLost()
    source=await report_views.dependency(db,institute,consolidated.KIND,**scope,revision=revision,requested_at=created,tolerate=job.get('tolerate_changes',False))
    matrices,targets=await asyncio.gather(mapping.build(db,institute,**scope,export=True),get_targets(db,institute))
    report=compose(source,matrices,targets.get('po_attainment'))
    generation=await report_store.reserve(db,institute,job['scope_key'],scope,KIND)
    result=await report_jobs.collection(db).update_one(report_jobs.ownership(job),{'$set':{'progress':{'processed':len(report['courses']),'total':len(report['courses'])}}})
    if result.matched_count!=1:raise report_jobs.LeaseLost()
    await report_store.publish(db,institute,job['scope_key'],generation,report,commit=commit,source_revision=revision,report_type=KIND)
    await save_yearly_history(db,institute,job['scope_key'],'PO')


async def save_yearly_history(db,institute,key,family):
    """Update the PO/PSO trend's automatic yearly records. A failure here never fails the published report."""
    try:
        from app.services import outcome_trends
        await outcome_trends.auto_save(db,institute,key,family)
    except Exception:
        logging.getLogger(__name__).exception('Automatic %s yearly record was not saved',family)


async def read(db,institute,programme=None,batch=None,semester=None,report_id=None,rebuild=False,*,kind=KIND):
    key=scope_key(institute,programme,batch,semester)
    selected=report_id or await report_store.latest_id(db,institute,key,kind)
    data=await report_store.load(db,institute,selected,key,kind) if selected else None
    metadata=await consolidated.catalogue.build(db,institute,programme=programme,batch=batch,semester=semester) if not data else None
    revision=await report_outbox.revision(db,institute)
    stale=not data or data['snapshot'].get('source_revision')!=revision
    job=await report_jobs.active_build(db,institute,key,kind) if not report_id else None
    if (stale or rebuild) and not report_id and not job:
        previous=await report_jobs.collection(db).find_one({'institute_id':str(institute),'scope_key':key,'report_type':kind},sort=[('created_at',-1)])
        if rebuild or not previous or previous['state']!='failed' or previous.get('input_revision')!=revision:
            job=await report_jobs.request_build(db,institute,programme,batch,semester,report_type=kind,requested_revision=revision)
            await report_jobs.dispatch(job)
        else:job=previous
    state='failed' if job and job['state']=='failed' else 'updating' if data and job else 'ready' if data else 'preparing'
    return {'state':state,'data':data,'report_id':selected,'stale':stale,'filters':metadata['filters'] if metadata else data['filters'],
        'job':report_jobs.public_status(job) if job else None}


def roll_up(rows,columns,target):
    result=[]
    for column in columns:
        code=column['code'];cells=[r['po'][code] for r in rows if code in r['po']]
        usable=[c for c in cells if c['status']=='ready'];not_mapped=sum(c['status']=='not_mapped' for c in cells)
        blocked=len(cells)-len(usable)-not_mapped
        numerator=sum(c['attained_weight'] for c in usable);denominator=sum(c['total_weight'] for c in usable)
        percent=round(numerator/denominator*100,1) if denominator else None
        state='partial' if blocked and usable else 'incomplete' if blocked else 'ready' if usable else 'not_mapped'
        result.append({**column,'status':state,'percent':percent,'level':round(percent/100*3,2) if percent is not None else None,
            'attained_weight':round(numerator,4),'total_weight':round(denominator,4),'included_courses':len(usable),'blocked_courses':blocked,
            'not_mapped_courses':not_mapped,'target':target,'attained':percent>=target if percent is not None and target is not None and not blocked else None})
    return result


def course(report,course_id):
    row=next((r for r in report['courses'] if r['id']==course_id),None)
    if not row:raise HTTPException(404,'Course not found in this snapshot')
    return row


def view(report,department=None,selected_course=None,search='',status='all',po=None,page=1,page_size=8,export=False):
    if status not in ('all','ready','attention','not_mapped') or page<1 or not 1<=page_size<=100:raise HTTPException(400,'Invalid report selection')
    if department and department not in {d['id'] for d in report['filters']['departments']}:raise HTTPException(404,'Department not found')
    if selected_course:course(report,selected_course)
    if po and po not in {c['code'] for g in report['groups'] for c in g['columns']}:raise HTTPException(400,f'{report.get("outcome_family","PO")} not defined in this scope')
    rows=[r for r in report['courses'] if (not department or r['department_id']==department) and (not selected_course or r['id']==selected_course)]
    groups=[]
    for group in report['groups']:
        members=[r for r in rows if (r['programme_id'] or 'unassigned')==group['id']]
        if not members:continue
        columns=[c for c in group['columns'] if not po or c['code']==po]
        cells=roll_up(members,columns,report['target'])
        groups.append({**group,'columns':columns,'po':cells,'courses':len(members),
            'heatmap':[{'id':r['id'],'name':r['name'],'code':r['code'],'batch':r['batch'],'semester':r['semester'],
                'po':{code:{k:v for k,v in cell.items() if k!='evidence'} for code,cell in r['po'].items() if not po or code==po}} for r in members[:6]],
            'heatmap_total':len(members)})
    all_cells=[p for g in groups for p in g['po']]
    attention=lambda r:r['status'] in ('partial','incomplete','needs_configuration')
    def relevant(r):return not po or po in r['po']
    needle=search.strip().casefold()
    matches=[r for r in rows if relevant(r) and (status=='all' or status=='attention' and attention(r) or status==r['status']) and
        (not needle or needle in ' '.join(str(r.get(k) or '') for k in ('name','code','programme','department','batch')).casefold())]
    pages=max(1,(len(matches)+page_size-1)//page_size);page=min(page,pages)
    def public(row):
        return {**row,'po':{code:{k:v for k,v in cell.items() if k!='evidence' or export} for code,cell in row['po'].items() if not po or code==po}}
    return {**{k:v for k,v in report.items() if k not in ('courses','groups')},'groups':groups,
        'summary':{'included':sum(r['included'] for r in rows),'assessed':sum(p['percent'] is not None for p in all_cells),
            'met':sum(p['attained'] is True for p in all_cells) if report['target'] is not None else None,
            'attention':sum(attention(r) for r in rows),'courses':len(rows),'not_mapped':sum(r['status']=='not_mapped' for r in rows),
            'provisional':sum(p['status']=='partial' for p in all_cells)},
        'selection':{'department':department,'course':selected_course,'search':search,'status':status,'po':po},
        'download_limits':{'pdf_courses':1000,'pdf_evidence':3000,'evidence_rows':sum(len(p['evidence']) for c in matches for code,p in c['po'].items() if not po or code==po)},
        'course_options':[{'id':r['id'],'department_id':r['department_id'],'name':f"{r['name']} · {r['department']} · {r['batch']}"} for r in report['courses']],
        'po_options':sorted({c['code'] for g in report['groups'] for c in g['columns']},key=lambda c:(len(c),c)),
        'courses':{'items':[public(r) for r in (matches if export else matches[(page-1)*page_size:page*page_size])],'total':len(matches),'page':page,'pages':pages}}


def workbook(report):
    family=report.get('outcome_family','PO')
    book=Workbook();sheet=book.active;sheet.title=f'Programme direct {family}'
    sheet.append(['Programme',family,f'{family} statement',f'Direct {family} %','Level (0-3)','Target %','Target met','Status','Attained weight','Applicable weight','Included courses','Blocked courses','Not mapped courses'])
    for g in report['groups']:
        for p in g['po']:sheet.append([g['name'],p['code'],p['statement'],p['percent'],p['level'],p['target'],p['attained'],p['status'],p['attained_weight'],p['total_weight'],p['included_courses'],p['blocked_courses'],p['not_mapped_courses']])
    courses=book.create_sheet('Course contributions');courses.append(['Course','Code','Programme','Department','Batch','Semester',family,f'Direct {family} %','Level','Attained weight','Applicable weight','Status'])
    evidence=book.create_sheet('CO evidence');evidence.append(['Course','Batch','Semester',family,'CO','CO level','CO target','Mapping weight','Attained weight','Reason'])
    problems=book.create_sheet('Data gaps');problems.append(['Course','Batch','Semester','Status','Issue'])
    for row in report['courses']['items']:
        for p in row['po'].values():
            courses.append([row['name'],row['code'],row['programme'],row['department'],row['batch'],row['semester'],p['code'],p['percent'],p['level'],p['attained_weight'],p['total_weight'],p['status']])
            for co in p['evidence']:evidence.append([row['name'],row['batch'],row['semester'],p['code'],co['code'],co['score'],co['target'],co['weight'],co['counted_weight'],co['reason']])
        for issue in row['issues'] or ([row['status']] if row['status'] not in ('ready','not_mapped') else []):problems.append([row['name'],row['batch'],row['semester'],row['status'],issue])
    info=book.create_sheet('Report info')
    for key,value in [('Institute',report['institute']),('Snapshot',report.get('report_id')),('CO dependency',report['dependency']['report_id']),
        ('Generated UTC',report['generated_at']),('Selection',selection_label(report)),(f'{family} filter',report['selection'].get('po') or 'All'),('Method',report.get('method',METHOD)),
        ('Summary scope','Programme summaries cover academic filters; course/evidence sheets cover all matching list rows.')]:info.append([key,value])
    for sheet in book:
        sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
        for c in sheet[1]:c.font=Font(bold=True)
        for column in sheet.columns:sheet.column_dimensions[column[0].column_letter].width=25
        for row in sheet:
            for cell in row:
                if isinstance(cell.value,str):cell.data_type='s'
                cell.alignment=Alignment(wrap_text=True,vertical='top')
    output=io.BytesIO();book.save(output);return output.getvalue()


def selection_label(report):
    safe={**report,'selection':{**report['selection'],'status':'all'}}
    return consolidated.selection_label(safe)+' · Course result filter: '+{'all':'All','ready':'Complete course results','attention':'Needs attention','not_mapped':'Not mapped'}[report['selection']['status']]


def pdf_html(report):
    family=report.get('outcome_family','PO')
    e=lambda v:html.escape(str(v if v is not None and v!='' else '—'))
    status=lambda value:{'ready':'Complete','partial':'Provisional','incomplete':'Incomplete data','needs_configuration':'Needs setup','not_mapped':'No positive weights'}.get(value,value)
    def table(headers,rows,caption,matrix=False):
        return '<table'+(' class="matrix"' if matrix else '')+'><thead><tr><th colspan="'+str(len(headers))+'">'+e(caption)+'</th></tr><tr>'+''.join('<th>'+e(h)+'</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+e(c)+'</td>' for c in row)+'</tr>' for row in rows)+'</tbody></table>'
    body=''
    for g in report['groups']:
        body+='<h2>'+e(g['name'])+'</h2>'
        body+=table([family,f'Direct {family} %','Target %','Status','Included / blocked courses'],[[p['code'],p['percent'],p['target'],status(p['status']),f'{p["included_courses"]} / {p["blocked_courses"]}'] for p in g['po']],g['name']+' — academic scope')
    for row in report['courses']['items']:
        caption=f'{row["name"]} · {row["programme"]} · {row["department"]} · {row["batch"]} · Semester {row["semester"]}'
        body+=table([family,f'Direct {family} %','Level','Attained / applicable weight','Status'],[[p['code'],p['percent'],p['level'],f'{p["attained_weight"]} / {p["total_weight"]}' if p['percent'] is not None else None,status(p['status'])] for p in row['po'].values()],caption)
        if row['issues']:body+='<p class="issue">'+e('; '.join(row['issues']))+'</p>'
        outcomes=list(row['po'].values());co_rows={co['code']:co for p in outcomes for co in p['evidence']}
        by_po={p['code']:{co['code']:co for co in p['evidence']} for p in outcomes}
        proof=[]
        for code,co in co_rows.items():
            values=[]
            for p in outcomes:
                cell=by_po[p['code']].get(code,{})
                pair=lambda value:'—' if value is None else f'{value:g}'
                values.append(pair(cell.get('weight'))+' / '+pair(cell.get('counted_weight')))
            proof.append([code,co['score'],co['target'],*values])
        body+=table(['CO','CO level','CO target',*[p['code'] for p in outcomes]],proof,
            caption+f' — CO evidence (each {family} cell: mapping weight / attained weight; dash = unavailable; zero mapping = not applicable)',matrix=True)
    return ('<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}body{font:12px Arial;color:#253e50}h1{font-size:24px}h2{font-size:18px;break-after:avoid}table{width:100%;border-collapse:collapse;margin:15px 0;break-inside:avoid}th,td{border:1px solid #dce5ed;text-align:left;padding:7px}th{background:#eff4f7}.matrix{font-size:10px;table-layout:fixed}.matrix th,.matrix td{padding:5px}thead{display:table-header-group}tr{break-inside:avoid}.issue{color:#a95346}</style></head><body>'
        f'<h1>Direct {family} Attainment</h1><p>{e(report["institute"])} · {e(report["generated_at"])} · Snapshot {e(report.get("report_id"))}</p><p>{e(report.get("method",METHOD))}</p><p>{e(selection_label(report))}</p>'+(body or '<p>No matching course offerings.</p>')+'</body></html>')
