import asyncio
from bson import ObjectId
from app.services import demo_question_tags as demo, question_paper_quality as q
from tests.test_question_paper_quality import setup
from tests.test_report_co_register import I

def run(c):return asyncio.run(c)

def test_demo_markers_are_skipped_and_the_real_verb_sets_the_level():
    assert demo.clean('Q1. [SYNTHETIC DEMO] Demonstrate [DEMO] Define a project problem')=='Define a project problem'
    assert demo.bloom_for('[SYNTHETIC DEMO] Demonstrate [DEMO] Define a project problem',34)==1
    assert demo.bloom_for('Design and explain a pipeline',10)==6
    assert demo.bloom_for('Compare two sorting methods',5)==4
    assert demo.bloom_for('Solve the circuit',5)==3
    assert [demo.bloom_for('',2,i) for i in range(5)]==[1,2,1,2,3]
    assert [demo.bloom_for('',20,i) for i in range(5)]==[2,3,4,5,6]

def exam(db,subject,fid,demo_flag=True):
    eid=db.database.newsavedDocs.insert_one({'subject_id':subject['_id'],'faculty_id':fid,'institute_id':I,'is_synthetic_demo':demo_flag,
        'exam_title':'[DEMO] CT1','question_paper':{'version':'v1','no_of_questions':1,'text':'Q1. [SYNTHETIC DEMO] Demonstrate [DEMO] Explain inertia'}}).inserted_id
    db.database.evaluationDetails.insert_one({'exam_id':eid,'faculty_id':fid,'paper_version':'v1','totalMarks':3,
        'questionEvaluationDetails':[{'question_label':'1','maxMarks':3,'cos':[{'co_code':'CO1','marks':3}]}]})
    return eid

def test_fill_tags_demo_exams_only_shows_them_as_demo_and_removes_cleanly():
    db,subject,fid,_,_=setup();eid=exam(db,subject,fid);real=exam(db,subject,fid,demo_flag=False)
    before={n:list(db.database[n].find({})) for n in ('newsavedDocs','evaluationDetails')}
    assert run(demo.fill(db,I))['filled']==1 and db.database[q.METADATA].count_documents({})==0  # dry run writes nothing
    stats=run(demo.fill(db,I,apply=True))
    assert stats['filled']==1 and stats['questions']==1 and db.database[q.METADATA].count_documents({})==1
    assert {n:list(db.database[n].find({})) for n in before}==before  # exams and rubrics untouched
    d=run(q.read(db,I,course=str(subject['_id']),paper='exam:'+str(eid)))['data']
    r=d['rows'][0]
    assert (r['bloom'],r['difficulty'],r['unit'])==(2,'easy','Unit 1') and r['topic']=='Recall'
    assert r['provenance']=='Tagged automatically from the question wording' and d['paper']['metadata_status']=='auto_tagged' and d['summary']['metadata_complete']==1
    d=run(q.read(db,I,course=str(subject['_id']),paper='exam:'+str(real)))['data']
    assert d['rows'][0]['bloom'] is None and d['paper']['metadata_status']=='needs_review'
    run(demo.fill(db,I,apply=True));assert db.database[q.METADATA].count_documents({})==1  # re-run does not duplicate
    assert run(demo.remove(db,I))==1 and db.database[q.METADATA].count_documents({})==0

def test_tags_for_an_older_paper_version_are_ignored():
    db,subject,fid,_,_=setup();eid=exam(db,subject,fid);run(demo.fill(db,I,apply=True))
    db.database.newsavedDocs.update_one({'_id':eid},{'$set':{'question_paper.version':'v2'}})
    db.database.evaluationDetails.update_one({'exam_id':eid},{'$set':{'paper_version':'v2'}})
    d=run(q.read(db,I,course=str(subject['_id']),paper='exam:'+str(eid)))['data']
    assert d['rows'][0]['bloom'] is None and d['paper']['metadata_status']=='needs_review'


def test_older_demo_exams_without_a_college_id_count_only_for_own_faculty():
    db,subject,fid,_,_=setup();own=exam(db,subject,fid);foreign=exam(db,subject,ObjectId())
    for eid in (own,foreign):db.database.newsavedDocs.update_one({'_id':eid},{'$unset':{'institute_id':''}})
    assert run(demo.fill(db,I,apply=True))['filled']==1
    assert [d['exam_id'] for d in db.database[q.METADATA].find({})]==[own]
