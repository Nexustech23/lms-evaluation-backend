"""Validated, aggregate teaching feedback; never an overall teaching-quality appraisal."""
import math
from collections import defaultdict
from bson import ObjectId
from app.services.reports_privacy import SMALL_GROUP, LOW_NUMBER

def number(value):return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value)

def summarize(rows):
    """A stored histogram is one aggregate questionnaire item per course/period."""
    if not rows:return {'score':None,'responses':None,'state':'not_collected'}
    if len(rows)!=1:return {'score':None,'responses':None,'state':'needs_review'}
    row=rows[0];counts=row.get('rating_counts');low=row.get('minimum');high=row.get('maximum')
    if not number(low) or not number(high) or high<=low or not isinstance(counts,dict) or not counts or row.get('normalization')!='linear_range':
        return {'score':None,'responses':None,'state':'needs_review'}
    total=weighted=0;seen=set()
    for raw,count in counts.items():
        try:rating=float(raw)
        except (TypeError,ValueError):return {'score':None,'responses':None,'state':'needs_review'}
        if not math.isfinite(rating) or not low<=rating<=high or rating in seen or type(count) is not int or count<0:
            return {'score':None,'responses':None,'state':'needs_review'}
        seen.add(rating);total+=count;weighted+=count*(rating-low)/(high-low)*100
    if total<SMALL_GROUP:return {'score':None,'responses':None,'state':'suppressed' if total else 'no_data'}
    return {'score':round(weighted/total,2),'responses':total,'state':'available','low_number':total<LOW_NUMBER}


async def attach(db,institute,report):
    assigned={c['id']:(teacher['id'],c) for teacher in report['faculty'] for c in teacher['courses']}
    rows=await db['facultyTeachingFeedback'].find({'institute_id':institute,
        'subject_id':{'$in':[ObjectId(key) for key in assigned]},'is_deleted':{'$ne':True},'deleted':{'$ne':True}},
        {'subject_id':1,'faculty_id':1,'period':1,'minimum':1,'maximum':1,'normalization':1,'rating_counts':1,'demo_seed':1}).to_list(10001) if assigned else []
    if len(rows)>10000:raise ValueError('Choose a smaller faculty-feedback scope')
    grouped=defaultdict(list)
    for row in rows:
        key=str(row.get('subject_id'));teacher=assigned.get(key)
        if teacher and str(row.get('faculty_id'))==teacher[0]:grouped[key].append(row)
    for teacher in report['faculty']:
        values=[]
        for course in teacher['courses']:
            evidence=grouped[course['id']]
            # Compare only the latest explicitly named cycle; duplicate rows in it require review.
            periods=[r['period'] for r in evidence if isinstance(r.get('period'),str) and r['period'].strip()]
            period=max(periods) if periods else None
            result=summarize([r for r in evidence if r.get('period')==period]) if period else summarize([])
            course['feedback']={**result,'period':period,'synthetic':bool(evidence) and all((r.get('demo_seed') or {}).get('synthetic') is True for r in evidence)}
            if result['state']=='available':values.append(result)
        n=sum(v['responses'] for v in values)
        teacher.update(feedback_score=round(sum(v['score']*v['responses'] for v in values)/n,2) if n else None,
            feedback_responses=n if n else None,feedback_courses=len(values),
            feedback_state='available' if len(values)==len(teacher['courses']) and values else 'partial' if values else 'not_collected')
    report['feedback_state']='available' if report['faculty'] and all(t['feedback_state']=='available' for t in report['faculty']) else 'partial' if any(t['feedback_score'] is not None for t in report['faculty']) else 'not_collected'
    return report
