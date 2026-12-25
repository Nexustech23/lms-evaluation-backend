"""Bounded unconfirmed question metadata, tied to the visible paper content."""
import hashlib
import re
from html.parser import HTMLParser


class Text(HTMLParser):
    def __init__(self): super().__init__(convert_charrefs=True); self.parts=[]; self.hidden=0
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style'): self.hidden+=1
    def handle_endtag(self,tag):
        if tag in ('script','style'): self.hidden=max(0,self.hidden-1)
    def handle_data(self,value):
        if not self.hidden:self.parts.append(value)


def visible_text(content):
    p=Text();p.feed(content or '');return re.sub(r'\s+',' ',' '.join(p.parts)).strip()


def content_hash(content):return hashlib.sha256((content or '').encode()).hexdigest()


def normalize(raw):
    if raw is None:return None
    if not isinstance(raw,dict):raise ValueError('Invalid question metadata')
    source_hash=raw.get('contentHash')
    if isinstance(raw.get('sourceHtml'),str) and len(raw['sourceHtml'])<=1000000:
        source_hash=content_hash(raw['sourceHtml'])
    if not re.fullmatch('[a-f0-9]{64}',str(source_hash or '')):
        raise ValueError('Question metadata requires its source content hash')
    blueprint=raw.get('blueprint')
    if not isinstance(blueprint,dict) or not isinstance(blueprint.get('sections'),list) or len(blueprint['sections'])>30:
        raise ValueError('Invalid question metadata sections')
    sections=[];count=0;chars=0
    for section in blueprint['sections']:
        if not isinstance(section,dict) or not isinstance(section.get('questions'),list):raise ValueError('Invalid metadata questions')
        questions=[]
        for q in section['questions']:
            count+=1
            if count>1000 or not isinstance(q,dict):raise ValueError('Question metadata exceeds 1000 questions')
            row={k:q[k] for k in ('number','text','marks','bloom_level','co_codes','difficulty','topic','unit') if k in q}
            if any(isinstance(row.get(k),(dict,list)) for k in ('number','marks','bloom_level')):raise ValueError('Invalid question metadata scalar')
            if not isinstance(row.get('text'),str) or len(row['text'])>20000:raise ValueError('Invalid metadata question text')
            chars+=len(row['text'])
            if chars>500000:raise ValueError('Question metadata text exceeds the report limit')
            for k in ('difficulty','topic','unit'):
                if row.get(k,'') is None:row.pop(k,None)
                if k in row and (not isinstance(row[k],str) or len(row[k])>300):raise ValueError('Invalid question '+k)
            if 'co_codes' in row and (not isinstance(row['co_codes'],list) or len(row['co_codes'])>100 or any(not isinstance(c,str) or len(c)>30 for c in row['co_codes'])):
                raise ValueError('Invalid question CO tags')
            questions.append(row)
        sections.append({'label':str(section.get('label') or '')[:200],'attempt_count':section.get('attempt_count'),'questions':questions})
    planned=[]
    plans=raw.get('plannedSections') or []
    if not isinstance(plans,list) or len(plans)>30:raise ValueError('Invalid planned sections')
    for s in plans:
        if not isinstance(s,dict):raise ValueError('Invalid planned section')
        if not isinstance(s.get('label'),str) or len(s['label'])>200:raise ValueError('Invalid planned section label')
        levels=s.get('bloomLevels',[])
        if not isinstance(levels,list) or any(type(l) is not int or not 1<=l<=6 for l in levels):raise ValueError('Invalid planned Bloom levels')
        if isinstance(s.get('percent'),(dict,list,str)):raise ValueError('Invalid planned percentage')
        planned.append({k:s[k] for k in ('label','percent','bloomLevels') if k in s})
    return {'schema':1,'content_hash':source_hash,'blueprint':{'sections':sections},
            'planned_sections':planned,'provenance':'saved_unconfirmed_question_metadata'}
