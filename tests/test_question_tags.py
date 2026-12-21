import asyncio
import pytest
from bson import ObjectId
from fastapi import HTTPException
from app.services import question_tags as tags, question_paper_quality as q
from tests.test_question_paper_quality import setup, paper
from tests.test_report_co_register import I

def run(c):return asyncio.run(c)

def world():
    db,subject,_,pid,_=setup();uid=ObjectId()
    fid=db.database.facultyDetails.insert_one({'user_id':uid,'institute_id':I}).inserted_id
    sid=db.database.questionPaperDetails.insert_one({**paper(),'subject_id':subject['_id'],'faculty_id':fid,'exam_type':'Mid Term'}).inserted_id
    eid=db.database.newsavedDocs.insert_one({'subject_id':subject['_id'],'faculty_id':fid,'institute_id':I,'exam_title':'Unit Test',
        'question_paper':{'version':'v1','no_of_questions':2,'text':'Q1. Explain inertia\nQ2. Solve for force'}}).inserted_id
    db.database.evaluationDetails.insert_one({'exam_id':eid,'faculty_id':fid,'paper_version':'v1','totalMarks':5,'questionEvaluationDetails':[
        {'question_label':'1','maxMarks':2,'cos':[{'co_code':'CO1','marks':2}]},{'question_label':'2','maxMarks':3,'cos':[{'co_code':'CO2','marks':3}]}]})
    return db,subject,{'user_id':str(uid),'role':3},sid,eid

def test_faculty_lists_only_own_papers_and_cannot_open_others():
    db,subject,me,sid,eid=world()
    listed=run(tags.papers(db,me))['papers']
    assert {p['id'] for p in listed}=={f'saved:{sid}',f'exam:{eid}'} and all(p['tagged_by'] is None for p in listed)
    other=ObjectId();db.database.facultyDetails.insert_one({'user_id':other,'institute_id':I})
    with pytest.raises(HTTPException) as e:run(tags.read(db,{'user_id':str(other),'role':3},f'exam:{eid}'))
    assert e.value.status_code==404
    with pytest.raises(HTTPException) as e:run(tags.papers(db,{'user_id':str(ObjectId()),'role':2}))
    assert e.value.status_code==403

def test_saved_exam_tags_show_in_report_as_faculty_tagged_without_touching_the_exam():
    db,subject,me,sid,eid=world();before=list(db.database.newsavedDocs.find({}))+list(db.database.evaluationDetails.find({}))
    v=run(tags.read(db,me,f'exam:{eid}'));ids=[x['id'] for x in v['questions']]
    assert v['paper']['version']=='v1' and all(x['bloom'] is None for x in v['questions'])
    out=run(tags.save(db,me,f'exam:{eid}','v1',[{'id':ids[0],'bloom_level':2,'difficulty':'easy','topic':' Inertia ','unit':'Unit 1'},
                                               {'id':ids[1],'bloom_level':3,'difficulty':None,'topic':'','unit':None}]))
    assert out['paper']['tagged_by']=='faculty' and out['questions'][0]['topic']=='Inertia' and out['questions'][1]['topic'] is None
    assert list(db.database.newsavedDocs.find({}))+list(db.database.evaluationDetails.find({}))==before
    d=run(q.read(db,I,course=str(subject['_id']),paper=f'exam:{eid}'))['data']
    assert [r['bloom'] for r in d['rows']]==[2,3] and d['paper']['metadata_status']=='faculty_tagged'
    assert d['rows'][0]['provenance']=='Tagged by faculty' and d['summary']['metadata_complete']==2
    assert {p['id']:p['tagged_by'] for p in run(tags.papers(db,me))['papers']}[f'exam:{eid}']=='faculty'

def test_faculty_tags_override_generated_paper_details_until_the_paper_is_edited():
    db,subject,me,sid,eid=world();v=run(tags.read(db,me,f'saved:{sid}'))
    first=v['questions'][0];assert first['bloom']==1  # generated details are prefilled
    run(tags.save(db,me,f'saved:{sid}',v['paper']['version'],[{'id':first['id'],'bloom_level':4,'difficulty':'hard'}]))
    d=run(q.read(db,I,course=str(subject['_id']),paper=f'saved:{sid}'))['data']
    assert d['rows'][0]['bloom']==4 and d['rows'][0]['difficulty']=='hard' and d['paper']['metadata_status']=='faculty_tagged'
    db.database.questionPaperDetails.update_one({'_id':sid},{'$set':{'editor_content':'<p>Q1. Changed [2 Marks]</p>'}})
    d=run(q.read(db,I,course=str(subject['_id']),paper=f'saved:{sid}'))['data']
    assert d['paper']['metadata_status']!='faculty_tagged'

@pytest.mark.parametrize('bad,code',[({'bloom_level':7},400),({'difficulty':'tough'},400),({'unit':'x'*121},400),({'id':'Section Z:9'},400)])
def test_invalid_tags_are_rejected(bad,code):
    db,subject,me,sid,eid=world();v=run(tags.read(db,me,f'exam:{eid}'))
    item={'id':v['questions'][0]['id'],**bad}
    with pytest.raises(HTTPException) as e:run(tags.save(db,me,f'exam:{eid}','v1',[item]))
    assert e.value.status_code==code

def test_saving_against_an_old_version_is_refused():
    db,subject,me,sid,eid=world();v=run(tags.read(db,me,f'exam:{eid}'))
    with pytest.raises(HTTPException) as e:run(tags.save(db,me,f'exam:{eid}','v0',[]))
    assert e.value.status_code==409


def test_http_routes_list_read_and_save_tags():
    from fastapi import FastAPI
    from httpx import ASGITransport,AsyncClient
    from app.api.routers import question_paper_quality as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db,subject,me,sid,eid=world();app=FastAPI();app.include_router(router.router)
    app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:me
    async def check():
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as c:
            assert len((await c.get('/question-tags')).json()['papers'])==2
            v=(await c.get(f'/question-tags/exam:{eid}')).json();qid=v['questions'][0]['id']
            r=await c.put(f'/question-tags/exam:{eid}',json={'version':'v1','questions':[{'id':qid,'bloom_level':5,'difficulty':'hard'}]})
            assert r.status_code==200 and r.json()['questions'][0]['bloom']==5
            assert (await c.put(f'/question-tags/exam:{eid}',json={'version':'v1','questions':[{'id':qid,'bloom_level':'x'}]})).status_code==422
            assert (await c.get('/question-tags/junk')).status_code==400
    run(check())
