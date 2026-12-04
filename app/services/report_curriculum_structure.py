"""Read-only curriculum composition by academic offering; no category or degree inference."""
import html
import io
import re
from collections import Counter, defaultdict
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from fastapi import HTTPException
from bson import ObjectId
from app.services import report_credit_distribution as catalogue

CATEGORIES = ('core','elective','open_elective','project','internship','dissertation','other','unclassified')
LABELS = dict(zip(CATEGORIES, ('Programme core','Elective','Open elective','Project','Internship','Dissertation','Other recorded category','Not classified')))
COLORS = dict(zip(CATEGORIES, ('#456a94','#327e77','#7c6aa5','#c28c42','#5c8eab','#a06b8e','#8795a4','#b85e58')))
ALIASES = {'core':'core','programme core':'core','program core':'core','core course':'core','core courses':'core',
    'elective':'elective','electives':'elective','programme elective':'elective','program elective':'elective','professional elective':'elective',
    'open elective':'open_elective','open electives':'open_elective','project':'project','projects':'project','internship':'internship','internships':'internship',
    'dissertation':'dissertation','dissertations':'dissertation'}
DELIVERY = {'lab','laboratory','practical','theory','theory and lab','theory & lab','lecture','tutorial'}
NOTE = ('Counts describe saved course offerings, not approved curriculum requirements. Each offering is counted once by its ID; '
    'different batches remain separate. Only explicit recognised category labels are normalised. Theory/lab delivery labels do not '
    'establish core/elective status. Unrecognised labels remain Other recorded category and need classification review; empty or invalid '
    'labels remain Not classified. Missing semesters remain visible. Graphs and summary cover the academic scope; category, issue and '
    'search filters affect the explorer and matching course downloads. Credits are contextual; detailed credit analysis uses the existing Credit Distribution report.')

def text(value): return value.strip() if isinstance(value,str) else ''
def normal(value): return re.sub(r'\s+',' ',text(value).casefold().replace('_',' ').replace('-',' '))

def classification(subject):
    dedicated=subject.get('curriculum_category')
    source='curriculum_category' if dedicated is not None and dedicated != '' and not (isinstance(dedicated,str) and not dedicated.strip()) else 'course_type'
    raw=subject.get(source);key=normal(raw)
    delivery=text(subject.get('delivery_mode')) or (text(subject.get('course_type')) if normal(subject.get('course_type')) in DELIVERY else '')
    if not isinstance(raw,str) or not key:
        category='unclassified';state='missing' if raw is None or raw=='' or isinstance(raw,str) and not raw.strip() else 'invalid'
    elif source=='course_type' and key in DELIVERY: category,state='unclassified','delivery_only'
    elif key in ALIASES: category,state=ALIASES[key],'recognised'
    else: category,state='other','unrecognised'
    return {'category':category,'classification_state':state,'needs_classification':state!='recognised',
        'saved_category':text(raw) if isinstance(raw,str) else str(raw)[:120] if raw is not None else '',
        'category_source':source,'delivery':delivery}

def counts(rows):
    values=Counter(r['category'] for r in rows)
    return {key:values[key] for key in CATEGORIES}

async def build(db,institute_id,programme=None,department=None,batch=None,semester=None,search='',category='all',issue='all',page=1,page_size=4,export=False):
    if category not in ('all','needs_review',*CATEGORIES) or issue not in ('all','missing_semester') or page<1 or not 1<=page_size<=20:
        raise HTTPException(400,'Invalid category, issue or pagination')
    # Reuse existing academic ownership/compatibility validation and bounded catalogue reads.
    base=await catalogue.build(db,institute_id,programme,department,batch,semester,export=True)
    ids=[ObjectId(row['id']) for row in base['courses']['items']]
    saved=await db['subjectDetails'].find({'institute_id':institute_id,'_id':{'$in':ids},'is_deleted':{'$ne':True},'deleted':{'$ne':True}},
        {'curriculum_category':1,'course_type':1,'delivery_mode':1}).to_list(None)
    saved={str(row['_id']):row for row in saved}
    rows=[{**r,**classification(saved[r['id']])} for r in base['courses']['items'] if r['id'] in saved]
    rows.sort(key=lambda r:(r['programme'].casefold(),r['department'].casefold(),r['batch'].casefold(),r['semester'] or 99,r['name'].casefold(),r['id']))
    needle=search.strip().casefold()
    matches=[r for r in rows if (category=='all' or r['category']==category or category=='needs_review' and r['needs_classification'])
        and (issue=='all' or r['semester'] is None) and (not needle or needle in ' '.join(str(r[k] or '') for k in ('name','code','programme','department','batch','saved_category')).casefold())]
    by_semester=defaultdict(list)
    for row in rows: by_semester[row['semester']].append(row)
    graphs=[{'semester':key,'total':len(members),'categories':counts(members)} for key,members in sorted(by_semester.items(),key=lambda pair:pair[0] or 99)]
    batches={}
    for row in matches:
        key=':'.join(row[f'{k}_id'] or 'unassigned' for k in ('programme','department','batch'))
        group=batches.setdefault(key,{'id':key,**{k:row[k] for k in ('programme','department','batch','programme_id','department_id','batch_id')},'courses':[]})
        group['courses'].append(row)
    curricula=[]
    for group in batches.values():
        grouped=defaultdict(list)
        for row in group['courses']:grouped[row['semester']].append(row)
        curricula.append({**{k:v for k,v in group.items() if k!='courses'},'total':len(group['courses']),
            'semesters':[{'semester':key,'total':len(members),'courses':members} for key,members in sorted(grouped.items(),key=lambda pair:pair[0] or 99)]})
    pages=max(1,(len(curricula)+page_size-1)//page_size);page=min(page,pages)
    problems=[r for r in rows if r['needs_classification'] or r['semester'] is None]
    return {**{k:base[k] for k in ('institute','generated_at','scope','scope_labels','filters')},
        'selection':{'search':search.strip(),'category':category,'issue':issue},
        'summary':{'courses':len(rows),'semesters':len([s for s in by_semester if s is not None]),
            'needs_classification':sum(r['needs_classification'] for r in rows),'missing_semester':sum(r['semester'] is None for r in rows)},
        'categories':counts(rows),'semesters':graphs,'attention':{'total':len(problems),'items':problems[:5]},
        'courses':{'total':len(matches),'items':matches if export else []},
        'curricula':{'total':len(curricula),'items':curricula if export else curricula[(page-1)*page_size:page*page_size],'page':page,'pages':pages},'note':NOTE}

HEADERS=['Programme','Department','Batch','Semester','Course code','Course name','Curriculum category','Saved category','Category source','Classification status','Delivery format','Recorded credits','Credit status']
def export_rows(report):
    for row in report['courses']['items']:
        yield [row['programme'],row['department'],row['batch'],row['semester'],row['code'],row['name'],LABELS[row['category']],row['saved_category'],row['category_source'],row['classification_state'],row['delivery'],row['credits'],row['status']]

def workbook(report):
    book=Workbook();sheet=book.active;sheet.title='Curriculum courses';sheet.append(HEADERS)
    for row in export_rows(report):sheet.append(row)
    summary=book.create_sheet('Summary');summary.append(['Academic scope','Value'])
    for key,val in report['summary'].items():summary.append([key,val])
    summary.append(['Matching offerings',report['courses']['total']])
    cats=book.create_sheet('Category counts');cats.append(['Academic scope category','Courses'])
    for key,count in report['categories'].items():cats.append([LABELS[key],count])
    sem=book.create_sheet('Semester composition');sem.append(['Academic scope semester','Courses',*[LABELS[k] for k in CATEGORIES]])
    for row in report['semesters']:sem.append([row['semester'],row['total'],*[row['categories'][k] for k in CATEGORIES]])
    info=book.create_sheet('Report info')
    for key,val in [('Institute',report['institute']),('Generated UTC',report['generated_at']),*report['scope_labels'].items(),*report['selection'].items(),('Method',NOTE)]:info.append([key,val])
    for sheet in book:
        sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
        for cell in sheet[1]:cell.font=Font(bold=True)
        for column in sheet.columns:sheet.column_dimensions[column[0].column_letter].width=26
        for row in sheet:
            for cell in row:
                if isinstance(cell.value,str):cell.data_type='s'
                cell.alignment=Alignment(wrap_text=True,vertical='top')
    buf=io.BytesIO();book.save(buf);return buf.getvalue()

def pdf_html(report):
    e=lambda value:html.escape(str(value if value is not None and value!='' else '—'))
    def table(headers,rows,caption=None):
        body=''.join('<tr>'+''.join(f'<td>{e(v)}</td>' for v in row)+'</tr>' for row in rows)
        return '<table><thead>'+(f'<tr><th colspan="{len(headers)}">{e(caption)}</th></tr>' if caption else '')+'<tr>'+''.join(f'<th>{e(h)}</th>' for h in headers)+'</tr></thead><tbody>'+(body or f'<tr><td colspan="{len(headers)}">No matching courses.</td></tr>')+'</tbody></table>'
    maximum=max([row['total'] for row in report['semesters']] or [1]) or 1
    charts=''
    for row in report['semesters']:
        segments=''.join(f'<span style="display:inline-block;height:14px;background:{COLORS[k]};width:{row["categories"][k]/maximum*100:.6f}%"></span>' for k in CATEGORIES)
        charts+=f'<div class="chart"><b>{e("Semester "+str(row["semester"]) if row["semester"] else "Semester not recorded")}</b><div>{segments}</div><span>{row["total"]}</span></div>'
    legend=''.join(f'<span style="margin-right:12px;color:{COLORS[k]}">{e(LABELS[k])}: {report["categories"][k]}</span>' for k in CATEGORIES)
    structure=''
    for group in report['curricula']['items']:
        structure+=f'<h2>{e(group["programme"])} · {e(group["department"])} · {e(group["batch"])}</h2>'
        for semester in group['semesters']:
            caption=('Semester '+str(semester['semester']) if semester['semester'] else 'Semester not recorded')+' - '+' / '.join(str(group[k] or '-') for k in ('programme','department','batch'))
            structure+=table(['Course code','Course name','Category','Delivery','Credits'],[[r['code'],r['name'],LABELS[r['category']],r['delivery'],r['credits']] for r in semester['courses']],caption)
    return ('<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}body{font:11px Arial;color:#253b4f}h1{font-size:23px}h2{font-size:16px}h3{font-size:13px}table{border-collapse:collapse;width:100%;margin:10px 0 18px}th,td{border:1px solid #dce5eb;text-align:left;padding:6px;vertical-align:top;overflow-wrap:anywhere}thead{display:table-header-group}th{background:#f0f5f8}.chart{display:table;width:100%;margin:8px 0}.chart b{display:table-cell;width:140px}.chart>div{display:table-cell;width:75%;white-space:nowrap}.chart>span{display:table-cell;text-align:right}tr,.chart{break-inside:avoid}h2,h3{break-after:avoid}</style></head><body>'
        f'<h1>Curriculum Structure Report</h1><p>{e(report["institute"])} · {e(report["generated_at"])}</p>'
        +'<p>'+e(' · '.join(f'{k}: {v}' for k,v in {**report['scope_labels'],**report['selection']}.items()))+'</p>'
        +f'<p>{e(NOTE)}</p><h2>Academic scope — semester composition</h2>'+charts+'<p>'+legend+'</p>'
        +table(['Scope offerings','Semesters represented','Needs classification','Missing semester','Matching offerings'],[[report['summary']['courses'],report['summary']['semesters'],report['summary']['needs_classification'],report['summary']['missing_semester'],report['courses']['total']]])
        +(structure or '<p>No courses match these filters.</p>')+'</body></html>')
