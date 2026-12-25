"""Question-paper design evidence. No grading, AI, or student data reads."""
import asyncio
import hashlib
import html
import io
import json
import math
import re
from collections import Counter,defaultdict
from datetime import datetime,timezone
from html.parser import HTMLParser

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from app.services import report_assessment_coverage as coverage
from app.services import paper_quality_metadata as meta
from app.services import question_mapping
from app.services.graduation_success import ACTIVE
from app.services.paper_blueprint import allocate_sections

METHOD=('This report shows how a question paper is designed: marks, course outcomes (COs), Bloom levels and difficulty. '
        'It is not a quality score or an academic approval, and it reads no student marks. '
        'Charts count every question offered, including optional ones; marks students must attempt are shown separately. '
        'A CO tag on a question shows the question tests that CO; it is not CO attainment. '
        'CO marks come from a saved marks split, or from the question when it has exactly one CO. A question with several COs and no saved split is never divided equally. '
        'Bloom level and difficulty come only from what was saved for each question; nothing is guessed. '
        'A question counts as complete when it has marks, a CO and a Bloom level; difficulty, topic and unit are optional extras. '
        'Details saved with a generated paper are unconfirmed, and editing the paper afterwards makes them out of date. '
        'Syllabus coverage needs a complete syllabus and is not calculated here.')
BLOOM={1:'Remember',2:'Understand',3:'Apply',4:'Analyse',5:'Evaluate',6:'Create'}


def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,default=str,ensure_ascii=False).encode()).hexdigest()
def num(value):return coverage.number(value)
def label(value):return value.strip() if isinstance(value,str) else ''


class Lines(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.parts=[];self.hidden=0
    def handle_starttag(self,t,a):
        if t in ('script','style'):self.hidden+=1
        if t=='br':self.parts.append('\n')
    def handle_endtag(self,t):
        if t in ('script','style'):self.hidden=max(0,self.hidden-1)
        if t in ('p','div','h1','h2','h3','tr','li'):self.parts.append('\n')
    def handle_data(self,v):
        if not self.hidden:self.parts.append(v)


def row(number,text,marks,section,known,cos=None,bloom=None,difficulty=None,topic=None,unit=None,allocations=None,issues=None,provenance='recorded'):
    marks=num(marks);marks=marks if marks is not None and marks>0 else None
    codes=[coverage.normal_code(c) for c in cos or [] if isinstance(c,str)]
    problems=list(issues or [])
    if not ((type(number) is int and number>0) or (isinstance(number,str) and number.strip() and len(number)<=120)):
        problems.append('Question number is missing or invalid')
    if len(set(codes))!=len(codes):problems.append('The same CO is tagged twice')
    if any(c not in known for c in codes):problems.append('Tagged CO is not defined for this course')
    codes=sorted(set(c for c in codes if c in known))
    if marks is None:problems.append('Marks are missing or unclear')
    bloom=bloom if type(bloom) is int and bloom in BLOOM else None
    difficulty=label(difficulty).lower();difficulty=difficulty if difficulty in ('easy','medium','hard') else None
    allocated={}
    if allocations is not None:
        if (isinstance(allocations,dict) and marks is not None and all(c in known and num(v) is not None and v>=0 for c,v in allocations.items())
                and math.isclose(sum(allocations.values()),marks,abs_tol=1e-7)):
            allocated=allocations
            codes=[c for c in codes if allocations.get(c,0)>0]
        else:problems.append('CO marks split is missing or does not add up')
    elif len(codes)==1 and marks is not None and not any('CO tag' in i for i in problems):allocated={codes[0]:marks}
    elif len(codes)>1:problems.append('Tagged with several COs but the marks split between them is not saved')
    return {'id':(label(section) or 'Unspecified section')+':'+str(number),'label':str(number),'text':str(text or '')[:20000],'section':label(section) or 'Unspecified section',
            'marks':marks,'cos':codes,'allocations':allocated,'bloom':bloom,'difficulty':difficulty,
            'topic':label(topic) or None,'unit':label(unit) or None,'issues':list(dict.fromkeys(problems)),'provenance':provenance}


def generated(paper,known):
    content=paper.get('editor_content') or ''
    if len(content)>1000000:raise HTTPException(400,'Paper content exceeds the 1 MB analysis limit')
    saved=paper.get('quality_metadata') or {};bound=saved.get('schema')==1 and saved.get('content_hash')==meta.content_hash(content)
    issues=[];rows=[];required=0;required_valid=True;planned=[]
    if saved and not bound:issues.append('The paper was edited after its question details were saved, so those details belong to an earlier paper version')
    if bound:
        sections=saved.get('blueprint',{}).get('sections',[])
        for section in sections:
            questions=section.get('questions') or [];marks=[]
            for q in questions:
                r=row(q.get('number','?'),q.get('text'),q.get('marks'),section.get('label'),known,q.get('co_codes'),q.get('bloom_level'),q.get('difficulty'),q.get('topic'),q.get('unit'),provenance='Saved with the generated paper (unconfirmed)')
                rows.append(r);marks.append(r['marks'])
            attempt=section.get('attempt_count')
            if (type(attempt) is not int or not 1<=attempt<=len(marks) or any(m is None for m in marks)
                    or attempt<len(marks) and len(set(marks))!=1):required_valid=False
            else:required+=sum(marks) if attempt==len(marks) else attempt*marks[0]
        planned=saved.get('planned_sections') or []
    else:
        # Conservative recovery of printed Q labels and explicit [n Marks] tags only.
        parsed=Lines();parsed.feed(content);text=''.join(parsed.parts)
        candidates=[c for c in question_mapping.candidates(text) if c['explicit']]
        if candidates:
            try:
                blocks=question_mapping.resolve_questions(text,len(candidates))
                for b in blocks:
                    tags=re.findall(r'\[\s*(\d+(?:\.\d+)?)\s*marks?\s*\]',b['text'],re.I)
                    codes=re.findall(r'\bCO\s*\d+\b',b['text'],re.I)
                    rows.append(row(b['question_label'],b['text'],float(tags[0]) if len(tags)==1 else None,b['section'],known,codes,provenance='Read from marks printed in the paper (unconfirmed)'))
            except HTTPException:issues.append('Questions could not be separated cleanly from the paper text')
        required_valid=False
        issues.append('This paper was saved without question details (CO, Bloom level). Only marks and COs printed in the paper are shown')
    if len(rows)>1000:raise HTTPException(400,'Select a paper with at most 1000 question rows')
    if not rows:issues.append('No questions could be read from this paper')
    required=round(required,6) if required_valid and rows else None
    declared=num(paper.get('total_marks'))
    if declared is not None and required is not None and not math.isclose(declared,required,abs_tol=1e-7):issues.append('Marks students must attempt do not match the total printed on the paper')
    return rows,issues,required,declared,planned


def analyse(rows,known,issues,required,declared,planned=None):
    counts=Counter(r['id'] for r in rows)
    for r in rows:
        if counts[r['id']]>1:r['issues'].append('Duplicate question label')
    invalid_structure=any(count>1 for count in counts.values())
    if invalid_structure:
        issues.append('Some question numbers repeat, so totals and charts are hidden until fixed')
        required=None
        for r in rows:r.update(marks=None,allocations={},bloom=None,difficulty=None,topic=None,unit=None)
    groups=defaultdict(list)
    for r in rows:groups[r['section']].append(r)
    offered=sum(r['marks'] for r in rows if r['marks'] is not None) if rows and all(r['marks'] is not None for r in rows) else None
    charts={}
    for field,values in [('bloom',list(BLOOM)),('difficulty',['easy','medium','hard'])]:
        charts[field]=[{'name':BLOOM.get(v,v) if field=='bloom' else v.title(),'questions':sum(r[field]==v for r in rows),
                        'marks':sum(r['marks'] for r in rows if r[field]==v and r['marks'] is not None)} for v in values]
        charts[field].append({'name':'Unknown','questions':sum(not r[field] for r in rows),
                              'marks':sum(r['marks'] for r in rows if not r[field] and r['marks'] is not None)})
    co_chart=[{'code':code,'statement':statement,'questions':sum(code in r['cos'] for r in rows),
                'allocated_marks':sum(r['allocations'].get(code,0) for r in rows),
                'unallocated_questions':sum(code in r['cos'] and code not in r['allocations'] for r in rows)} for code,statement in known.items()]
    # Core design evidence is marks, a CO and a Bloom level; difficulty, topic and unit are optional extras.
    complete=sum(all([r['marks'] is not None,r['cos'],r['bloom']]) and not r['issues'] for r in rows)
    missing={field:sum(not r[field] for r in rows) for field in ('bloom','difficulty','topic','unit','cos')}
    section_chart=[{'name':name,'questions':len(qs),'marks':sum(r['marks'] for r in qs if r['marks'] is not None),
                    'missing_marks':sum(r['marks'] is None for r in qs),'planned_marks':None,'allowed_bloom':[]} for name,qs in groups.items()]
    if planned and declared is not None and float(declared).is_integer():
        try:
            if any(not isinstance(s.get('label'),str) or num(s.get('percent')) is None or s['percent']<0 for s in planned) or not math.isclose(sum(s['percent'] for s in planned),100):raise ValueError()
            allocations=allocate_sections(planned,int(declared))
            lookup={s['label']:(m,s.get('bloomLevels') or []) for s,m in zip(planned,allocations)}
            for s in section_chart:
                if s['name'] in lookup:s['planned_marks'],s['allowed_bloom']=lookup[s['name']]
        except (ValueError,TypeError,KeyError):issues.append('The saved paper plan is incomplete, so planned marks are not shown')
    for s in section_chart:
        s['bloom_outside_plan']=sum(r['bloom'] is not None and r['bloom'] not in s['allowed_bloom'] for r in groups[s['name']]) if s['allowed_bloom'] else None
        # Offered section marks cannot be compared with required blueprint marks under choices.
        if required is None or offered is None or not math.isclose(required,offered):s['planned_marks']=None
    topic_counts=Counter(r['unit'] for r in rows if r['unit'])
    return {'rows':rows,'issues':list(dict.fromkeys(issues)),'summary':{'questions':len(rows),'required_marks':required,'declared_marks':declared,'offered_marks':offered,
            'cos_assessed':sum(c['questions']>0 for c in co_chart),'defined_cos':len(known),'metadata_complete':complete,
            'metadata_percent':round(complete/len(rows)*100,1) if rows else None,'missing':missing,'missing_marks':sum(r['marks'] is None for r in rows)},
            'sections':section_chart,'co_chart':co_chart,'charts':charts,'units':[{'name':k,'questions':v} for k,v in sorted(topic_counts.items())],
            'syllabus_coverage_percent':None,'method':METHOD}


METADATA='questionPaperMetadata'
PROVENANCE={'demo_fill':'Tagged automatically from the question wording',
            'faculty':'Tagged by faculty'}
TAG_FIELDS=('bloom','difficulty','topic','unit')


async def exam_rows(db,institute,doc,known):
    """Question rows of an uploaded exam from its saved marking scheme."""
    refs=[doc['_id'],str(doc['_id'])];p=doc.get('question_paper') or {}
    rubrics=await db['evaluationDetails'].find({'exam_id':{'$in':refs},**ACTIVE,
         '$or':[{'institute_id':{'$in':[institute,str(institute)]}},{'institute_id':{'$exists':False}}]},
         {'exam_id':1,'faculty_id':1,'totalMarks':1,'choiceGroups':1,'paper_version':1,'questionEvaluationDetails':1}).limit(3).to_list(3)
    a=coverage.assessment(doc,rubrics,set(known));issues=a['issues'];required=a['total_marks'] if a['status']=='complete' else None;declared=a['total_marks'];rows=[]
    blocks={};text=p.get('text') or ''
    if isinstance(text,str) and len(text)<=1000000 and a['questions']:
        mapping=p.get('question_mapping') or {};confirmed=mapping.get('questions') if mapping.get('source_id')==question_mapping.source_key(p) else None
        try:blocks={b['question_no']:b['text'] for b in question_mapping.resolve_questions(text,len(a['questions']),confirmed)}
        except HTTPException:issues.append('Question text could not be matched to the marking scheme; marks and COs are still shown')
    for q in a['questions']:
        rows.append(row(q['label'],blocks.get(q['row'],''),q['max_marks'],q['section'],known,list(q['allocations']),allocations=q['allocations'],issues=q['issues'],provenance='Faculty marking scheme; paper '+a['paper_match']))
    return rows,issues,required,declared


def paper_version(kind,doc):
    """Tags are tied to this: editing the paper makes earlier tags out of date."""
    return meta.content_hash(doc.get('editor_content') or '') if kind=='saved' else (doc.get('question_paper') or {}).get('version')


def tag_key(kind,doc,institute):
    return {'paper_id':doc['_id'],'kind':'saved','institute_id':institute} if kind=='saved' else {'exam_id':doc['_id'],'institute_id':institute}


def apply_tags(rows,saved,version):
    """Overlay per-question tags saved separately (automatic or faculty); returns their source when used."""
    if not saved or saved.get('paper_version')!=version or not isinstance(saved.get('questions'),list):return None
    tags={str(t.get('id')):t for t in saved['questions'][:1000] if isinstance(t,dict)};used=False
    for r in rows:
        t=tags.get(r['id'])
        if not t:continue
        clean=row(r['label'],'',r['marks'],r['section'],{},[],t.get('bloom_level'),t.get('difficulty'),t.get('topic'),t.get('unit'))
        r.update({k:clean[k] for k in TAG_FIELDS});used=True
        r['provenance']=PROVENANCE.get(saved.get('source'),r['provenance'])
    return saved.get('source') if used else None


async def paper_rows(db,institute,kind,doc,known):
    saved=await db[METADATA].find_one(tag_key(kind,doc,institute))
    if kind=='saved':rows,issues,required,declared,planned=generated(doc,known)
    else:rows,issues,required,declared=await exam_rows(db,institute,doc,known);planned=[]
    return rows,issues,required,declared,planned,apply_tags(rows,saved,paper_version(kind,doc))


async def courses_with_papers(db,institute,aliases):
    """Course ids that hold at least one readable paper, so the list can say which courses are empty."""
    owner={'faculty_id':{'$in':aliases},**ACTIVE,'$or':[{'institute_id':{'$in':[institute,str(institute)]}},{'institute_id':{'$exists':False}}]}
    found=await asyncio.gather(*(db[name].find(owner,{'subject_id':1}).to_list(20000) for name in ('questionPaperDetails','newsavedDocs')))
    return {str(d.get('subject_id')) for docs in found for d in docs if d.get('subject_id')}


async def read(db,institute,programme=None,department=None,batch=None,semester=None,course=None,paper=None):
    # Independent lookups run together; the database is a network round trip away.
    async def staff_list():
        staff=await db['facultyDetails'].find({'institute_id':institute,**ACTIVE},{'user_id':1}).to_list(2001)
        if len(staff)>2000:raise HTTPException(400,'Faculty catalogue exceeds the 2000-record analysis limit')
        return [v for s in staff for ref in (s['_id'],s.get('user_id')) if ref for v in (ref,str(ref))]
    async def staff_and_filled():
        aliases=await staff_list();return aliases,await courses_with_papers(db,institute,aliases)
    async def chosen():
        return await coverage.owned_course(db,institute,course,programme,department,batch,semester) if course else None
    options,(aliases,filled),owned=await asyncio.gather(
        coverage.options(db,institute,programme,department,batch,semester,selected=course),staff_and_filled(),chosen())
    for c in options['courses']:c['has_papers']=c['id'] in filled
    if not course:
        # Open on the first course that has a paper instead of an empty one.
        course=next((c['id'] for c in options['courses'] if c['has_papers']),options['courses'][0]['id'] if options['courses'] else None)
        if course:owned=await coverage.owned_course(db,institute,course,programme,department,batch,semester)
    if not course:return {'state':'no_courses','filters':options['filters'],'courses':[],'papers':[],'data':None}
    subject,inst=owned
    raw_cos,state=coverage.outcome_rows(subject.get('co'));known={coverage.normal_code(c['code']):c['statement'] for c in raw_cos if not c['issues']}
    # Both a local subject and a local faculty are required, including legacy papers without institute_id.
    ownership={'subject_id':{'$in':[subject['_id'],str(subject['_id'])]},'faculty_id':{'$in':aliases},**ACTIVE,
               '$or':[{'institute_id':{'$in':[institute,str(institute)]}},{'institute_id':{'$exists':False}}]}
    saved,exams=await asyncio.gather(db['questionPaperDetails'].find(ownership,{'subject_name':1,'exam_type':1,'academic_year':1,'updated_at':1}).sort('_id',-1).limit(201).to_list(201),
                                    db['newsavedDocs'].find(ownership,{'exam_title':1,'folder_name':1,'exam_type':1,'updated_at':1}).sort('_id',-1).limit(201).to_list(201))
    if len(saved)>200 or len(exams)>200:raise HTTPException(400,'This course exceeds 200 papers per source; archive or narrow the course offering')
    papers=[{'id':kind+':'+str(p['_id']),'name':str(p.get('exam_title') or p.get('folder_name') or p.get('exam_type') or p.get('subject_name') or 'Unnamed paper'),
             'source':kind,'year':p.get('academic_year')} for kind,docs in [('saved',saved),('exam',exams)] for p in docs]
    paper=paper or (papers[0]['id'] if papers else None)
    envelope={'state':'ready','filters':options['filters'],'courses':options['courses'],'papers':papers,
              'scope':{k:v for k,v in {'programme':programme,'department':department,'batch':batch,'semester':semester,'course':course,'paper':paper}.items()},
              'course':{'id':course,'name':subject.get('subject_name') or 'Unnamed course','code':subject.get('subject_code')},'data':None}
    if not paper:return envelope
    if paper not in {p['id'] for p in papers}:raise HTTPException(404,'Paper not found in this course and institute')
    kind,pid=paper.split(':',1)
    doc=await db['questionPaperDetails' if kind=='saved' else 'newsavedDocs'].find_one({**ownership,'_id':ObjectId(pid)})
    if not doc:raise HTTPException(409,'Paper changed; refresh the selection')
    rows,issues,required,declared,planned,tagged=await paper_rows(db,institute,kind,doc,known)
    if state!='documented':issues.append('Some course outcomes are incomplete; only complete COs are counted')
    result=analyse(rows,known,list(issues),required,declared,planned)
    result['paper']={**next(p for p in papers if p['id']==paper),'content_version':digest(doc),'metadata_status':'auto_tagged' if tagged=='demo_fill' else 'faculty_tagged' if tagged=='faculty' else 'saved_unconfirmed' if kind=='saved' and not any('earlier paper' in i for i in issues) and doc.get('quality_metadata') else 'needs_review'}
    result['revision']=digest([result,raw_cos]);result['generated_at']=datetime.now(timezone.utc).isoformat();envelope['data']=result
    return envelope


def workbook(payload):
    d=payload['data'];book=Workbook();sheet=book.active;sheet.title='Question design'
    sheet.append(['Question','Section','Text','Offered marks','CO links','Allocated CO marks','Bloom','Difficulty label','Topic','Unit','Provenance','Issues'])
    for r in d.get('filtered_rows',d['rows']):sheet.append([r['label'],r['section'],r['text'],r['marks'],', '.join(r['cos']),json.dumps(r['allocations']),BLOOM.get(r['bloom']),r['difficulty'],r['topic'],r['unit'],r['provenance'],'; '.join(r['issues'])])
    for line in sheet:
        for c in line:
            if isinstance(c.value,str):c.data_type='s'
    sheet.freeze_panes='C2';sheet.auto_filter.ref=sheet.dimensions
    summary=book.create_sheet('Summary and method')
    for key,value in [('Course',payload['course']['name']),('Paper',d['paper']['name']),('Revision',d['revision']),('Method',METHOD),*d['summary'].items()]:
        summary.append([key,json.dumps(value) if isinstance(value,dict) else value])
        for c in summary[summary.max_row]:
            if isinstance(c.value,str):c.data_type='s'
    charts=book.create_sheet('Distributions');charts.append(['Section','Offered marks','Questions','Missing marks','Planned required marks'])
    for s in d['sections']:charts.append([s['name'],s['marks'],s['questions'],s['missing_marks'],s['planned_marks']])
    for line in charts:
        for c in line:
            if isinstance(c.value,str):c.data_type='s'
    outcomes=book.create_sheet('CO and metadata');outcomes.append(['CO','Statement','Question links','Allocated offered marks','Links without allocations'])
    for c in d['co_chart']:outcomes.append([c['code'],c['statement'],c['questions'],c['allocated_marks'],c['unallocated_questions']])
    for field in ('bloom','difficulty'):
        outcomes.append([]);outcomes.append([field,'Question count','Known offered marks'])
        for r in d['charts'][field]:outcomes.append([r['name'],r['questions'],r['marks']])
    outcomes.append([]);outcomes.append(['Recorded unit','Question count'])
    for r in d['units']:outcomes.append([r['name'],r['questions']])
    for line in outcomes:
        for c in line:
            if isinstance(c.value,str):c.data_type='s'
    summary.append(['Question explorer filter',json.dumps(d.get('explorer_filters',{}))])
    output=io.BytesIO();book.save(output);return output.getvalue()


def pdf_html(payload):
    d=payload['data'];esc=lambda v:html.escape(str(v) if v is not None else 'Unknown')
    rows=''.join('<tr>'+''.join('<td>'+esc(v)+'</td>' for v in [r['label'],r['section'],r['marks'],', '.join(r['cos']),BLOOM.get(r['bloom']),r['difficulty'],'; '.join(r['issues'])])+'</tr>' for r in d.get('filtered_rows',d['rows']))
    def table(headers,items):
        return '<table><thead><tr>'+''.join('<th>'+esc(v)+'</th>' for v in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(v)+'</td>' for v in item)+'</tr>' for item in items)+'</tbody></table>'
    distributions='<h2>Complete-paper design summary</h2><p>Metadata complete: '+esc(d['summary']['metadata_percent'])+'%. This is data completeness, not approval. Syllabus coverage is unavailable.</p>'
    distributions+=table(['Section','Questions','Known offered marks','Unknown question marks','Planned required marks'],[[r['name'],r['questions'],r['marks'],r['missing_marks'],r['planned_marks']] for r in d['sections']])
    distributions+='<h3>CO links and saved allocations</h3>'+table(['CO','Question links','Allocated offered marks','Links without allocation'],[[r['code'],r['questions'],r['allocated_marks'],r['unallocated_questions']] for r in d['co_chart']])
    for field in ('bloom','difficulty'):
        distributions+='<h3>'+field.title()+'</h3>'+table(['Recorded label','Questions','Known offered marks'],[[r['name'],r['questions'],r['marks']] for r in d['charts'][field]])
    distributions+='<p>Source issues: '+esc('; '.join(d['issues']) or 'No additional source flags')+'</p><h2>Matching question explorer rows</h2>'
    return '<html><head><style>@page{size:A4 landscape;margin:15mm}body{font:11px Arial;color:#253e50}table{width:100%;border-collapse:collapse}th,td{border:1px solid #ddd;padding:8px}thead{display:table-header-group}tr{break-inside:avoid}p{line-height:1.6}</style></head><body><h1>Question Paper Quality</h1><h2>'+esc(payload['course']['name'])+' — '+esc(d['paper']['name'])+'</h2><p>'+esc(METHOD)+'</p><p>Revision '+d['revision']+' · Metadata '+esc(d['paper']['metadata_status'])+'</p><p>Question explorer filter: '+esc(json.dumps(d.get('explorer_filters',{})))+'</p><p>Required attempt marks: '+esc(d['summary']['required_marks'])+' · Header declared: '+esc(d['summary']['declared_marks'])+' · Offered: '+esc(d['summary']['offered_marks'])+'</p>'+distributions+'<table><thead><tr>'+''.join('<th>'+t+'</th>' for t in ['Question','Section','Marks','CO links','Bloom','Difficulty label','Issues'])+'</tr></thead><tbody>'+rows+'</tbody></table></body></html>'


def explorer(rows,search='',missing='all'):
    if missing not in ('all','issues','bloom','difficulty','topic','unit','cos','marks'):raise HTTPException(400,'Invalid metadata filter')
    needle=search.strip().casefold()
    return [r for r in rows if (not needle or (needle.upper() in r['cos'] if re.fullmatch(r'co\d+',needle) else needle in ' '.join([r['label'],r['text'],r['section'],*r['cos']]).casefold()))
            and (missing=='all' or (bool(r['issues']) if missing=='issues' else not r[missing]))]
