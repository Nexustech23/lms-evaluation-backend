import asyncio
from bson import ObjectId
from app.services import demo_showcase_papers as demo, question_paper_quality as q
from tests.test_question_paper_quality import setup
from tests.test_report_co_register import I

def run(c):return asyncio.run(c)
KNOWN={f'CO{i}':f'Outcome {i}' for i in range(1,6)}

def test_showcase_paper_is_a_complete_realistic_paper_for_every_course():
    for i,name in enumerate(demo.TOPICS):
        content,quality,total=demo.build(name,list(KNOWN),offset=i)
        d=q.analyse(*(lambda r:(r[0],KNOWN,r[1],r[2],r[3],r[4]))(q.generated({'editor_content':content,'total_marks':total,'quality_metadata':quality},KNOWN)))
        s=d['summary']
        assert total==60 and s['required_marks']==60 and s['offered_marks']==76 and s['questions']==16
        assert s['metadata_percent']==100 and not d['issues'] and s['cos_assessed']==5
        assert [x['name'] for x in d['charts']['bloom'] if x['questions']]==['Remember','Understand','Apply','Analyse','Evaluate','Create']
        assert len({x['questions'] for x in d['units']})>1  # units are uneven, not one each
        assert all(x['bloom_outside_plan']==0 for x in d['sections'])
        assert all('answer' not in x for s in quality['blueprint']['sections'] for x in s['questions'])

def test_seed_adds_marked_demo_papers_once_and_remove_takes_only_them():
    db,subject,fid,pid,_=setup()
    db.database.subjectDetails.update_one({'_id':subject['_id']},{'$set':{'subject_name':'Data Structures'}})
    db.database.newsavedDocs.insert_one({'subject_id':subject['_id'],'faculty_id':fid,'institute_id':I})
    before=db.database.questionPaperDetails.count_documents({})
    assert run(demo.seed(db,I))['created']==1 and db.database.questionPaperDetails.count_documents({})==before
    assert run(demo.seed(db,I,apply=True))['created']==1
    assert run(demo.seed(db,I,apply=True))['already_there']==1 and db.database.questionPaperDetails.count_documents({})==before+1
    new=db.database.questionPaperDetails.find_one({'demo_seed.seed_id':demo.SEED})
    assert new['exam_type']=='End Semester Examination' and new['is_synthetic_demo'] and new['faculty_id']==fid
    d=run(q.read(db,I,course=str(subject['_id']),paper='saved:'+str(new['_id'])))['data']
    assert d['summary']['questions']==16 and d['paper']['metadata_status']=='saved_unconfirmed'
    assert run(demo.remove(db,I))==1 and db.database.questionPaperDetails.find_one({'_id':pid})


def test_wording_reads_naturally_and_refresh_updates_in_place():
    for i,name in enumerate(demo.TOPICS):
        _,quality,_=demo.build(name,list(KNOWN),offset=i)
        texts=[x['text'] for s in quality['blueprint']['sections'] for x in s['questions']]
        assert not any(' is a better choice' in t or 'the given problem' in t or 'List the main types' in t for t in texts)
        assert all(t[0].isupper() and t.endswith(('.','?')) for t in texts) and len(set(texts))==len(texts)
    db,subject,fid,pid,_=setup()
    db.database.subjectDetails.update_one({'_id':subject['_id']},{'$set':{'subject_name':'Data Structures'}})
    db.database.newsavedDocs.insert_one({'subject_id':subject['_id'],'faculty_id':fid,'institute_id':I})
    run(demo.seed(db,I,apply=True));doc=db.database.questionPaperDetails.find_one({'demo_seed.seed_id':demo.SEED})
    db.database.questionPaperDetails.update_one({'_id':doc['_id']},{'$set':{'editor_content':'old'}})
    assert run(demo.refresh(db,I))==1
    new=db.database.questionPaperDetails.find_one({'_id':doc['_id']})
    assert new['editor_content']!='old' and db.database.questionPaperDetails.count_documents({'demo_seed.seed_id':demo.SEED})==1
    d=run(q.read(db,I,course=str(subject['_id']),paper='saved:'+str(doc['_id'])))['data']
    assert d['summary']['metadata_percent']==100 and not d['issues']
