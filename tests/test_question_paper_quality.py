import asyncio
import io
from copy import deepcopy
import pytest
from bson import ObjectId
from fastapi import FastAPI,HTTPException
from httpx import ASGITransport,AsyncClient
from openpyxl import load_workbook
from app.services import question_paper_quality as q, paper_quality_metadata as m
from app.models.question_paper import build_create_document,build_update_fields,serialize_question_paper
from tests.test_report_co_register import world,I,P,D,B,OTHER

def run(c):return asyncio.run(c)

def paper():
    html='<h2>Section A</h2><p>Q1. Define inertia [2 Marks] [CO1]</p><p>Q2. Compare forces [3 Marks] [CO1, CO2]</p>'
    data={'editor_content':html,'total_marks':5,'quality_metadata':m.normalize({'sourceHtml':html,'blueprint':{'sections':[
        {'label':'Section A','attempt_count':2,'questions':[{'number':1,'text':'Define inertia','marks':2,'co_codes':['CO1'],'bloom_level':1,'difficulty':'easy','topic':'Motion','unit':'I'},
          {'number':2,'text':'Compare forces','marks':3,'co_codes':['CO1','CO2'],'bloom_level':4,'answer':'PRIVATE ANSWER'}]}]},'plannedSections':[{'label':'Section A','percent':100,'bloomLevels':[1,2]}]})}
    return data

def analyse(p):return q.analyse(*adapt(p))
def adapt(p):
    rows,issues,required,declared,planned=q.generated(p,{'CO1':'Recall','CO2':'Apply'})
    return rows,{'CO1':'Recall','CO2':'Apply'},issues,required,declared,planned

def test_available_question_metadata_is_bound_stripped_and_not_called_confirmed():
    p=paper();d=analyse(p)
    assert d['summary']['questions']==2 and d['summary']['required_marks']==5
    assert d['summary']['metadata_complete']==1 and d['summary']['metadata_percent']==50
    assert 'PRIVATE ANSWER' not in str(p['quality_metadata'])
    assert d['rows'][0]['bloom']==1 and d['rows'][1]['bloom']==4
    assert 'unconfirmed' in d['rows'][0]['provenance']

def test_multi_co_tags_never_double_count_or_split_marks_by_guess():
    d=analyse(paper());assert d['rows'][0]['allocations']=={'CO1':2}
    assert d['rows'][1]['cos']==['CO1','CO2'] and not d['rows'][1]['allocations']
    assert sum(c['allocated_marks'] for c in d['co_chart'])==2
    assert d['co_chart'][1]['unallocated_questions']==1

def test_explicit_zero_co_allocation_is_retained_but_not_counted_as_a_positive_link():
    known={'CO1':'Recall','CO2':'Apply'}
    r=q.row('1','Task',3,'A',known,['CO1','CO2'],allocations={'CO1':0,'CO2':3})
    d=q.analyse([r],known,[],3,3)
    assert r['allocations']['CO1']==0 and d['co_chart'][0]['questions']==0
    assert d['co_chart'][1]['questions']==1

def test_nullable_optional_metadata_is_unknown_not_a_save_failure():
    p=paper();raw={'sourceHtml':p['editor_content'],'blueprint':p['quality_metadata']['blueprint']}
    raw['blueprint']['sections'][0]['questions'][0]['difficulty']=None
    saved=m.normalize(raw)
    assert 'difficulty' not in saved['blueprint']['sections'][0]['questions'][0]

def test_paper_edits_including_math_structure_invalidate_old_metadata():
    p=paper();p['editor_content']=p['editor_content'].replace('Define inertia','Define acceleration')
    d=analyse(p);assert all(r['bloom'] is None for r in d['rows'])
    assert any('earlier paper' in i for i in d['issues'])
    assert m.content_hash('<p>x<sup>2</sup></p>')!=m.content_hash('<p>x<sub>2</sub></p>')

def test_legacy_explicit_tags_only_and_ambiguous_marks_remain_missing():
    p=paper();p.pop('quality_metadata');d=analyse(p)
    assert len(d['rows'])==2 and d['rows'][0]['marks']==2
    assert all(r['bloom'] is None for r in d['rows']) and d['summary']['required_marks'] is None
    p['editor_content']='<p>Q1. (a) first [2 Marks] (b) second [3 Marks]</p>'
    assert analyse(p)['rows'][0]['marks'] is None

def test_optional_marks_and_blueprint_are_not_compared_with_offered_totals():
    p=paper();p['quality_metadata']['blueprint']['sections'][0]['attempt_count']=1
    p['quality_metadata']['blueprint']['sections'][0]['questions'][1]['marks']=2
    d=analyse(p);assert d['summary']['required_marks']==2 and d['summary']['offered_marks']==4
    assert d['sections'][0]['planned_marks'] is None
    assert d['sections'][0]['bloom_outside_plan']==1

def test_duplicate_labels_within_section_block_distributions_not_repeated_section_labels():
    p=paper();p['quality_metadata']['blueprint']['sections'][0]['questions'][1]['number']=1
    d=analyse(p);assert d['summary']['offered_marks'] is None and d['summary']['required_marks'] is None
    assert all(r['bloom'] is None and not r['allocations'] for r in d['rows'])

def test_persistence_and_partial_updates_retain_source_binding_without_answers():
    p=paper();raw={'subjectId':str(ObjectId()),'editorContent':p['editor_content'],'qualityMetadata':{'contentHash':p['quality_metadata']['content_hash'],'blueprint':p['quality_metadata']['blueprint']}}
    doc=build_create_document(raw,ObjectId(),ObjectId());doc['_id']=ObjectId()
    assert serialize_question_paper(doc)['qualityMetadata']['schema']==1
    update=build_update_fields({'editorContent':'changed'},ObjectId());assert 'quality_metadata' not in update
    raw['_qualityOriginalContent']=raw['editorContent'];raw['editorContent']+='<!--server processed-->'
    assert build_create_document(raw,ObjectId(),ObjectId())['quality_metadata']['content_hash']==m.content_hash(raw['editorContent'])

@pytest.mark.parametrize('bad',[{}, {'sourceHtml':'x','blueprint':{'sections':[{'questions':[{'text':'x','marks':{}}]}]}}, {'sourceHtml':'x','blueprint':{'sections':[]},'plannedSections':'bad'}])
def test_metadata_schema_rejects_unbounded_or_invalid_inputs(bad):
    with pytest.raises(ValueError):m.normalize(bad)

def setup():
    db=world(1);subject=db.database.subjectDetails.find_one({'institute_id':I,'subject_name':'Course 000'})
    db.database.subjectDetails.update_one({'_id':subject['_id']},{'$set':{'co':[{'co_code':'CO1','description':'Recall'},{'co_code':'CO2','description':'Apply'}]}})
    fid,uid=ObjectId(),ObjectId();db.database.users.insert_one({'_id':uid,'role':2});db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':uid}})
    db.database.facultyDetails.insert_one({'_id':fid,'institute_id':I})
    doc={**paper(),'subject_id':subject['_id'],'faculty_id':fid,'exam_type':'Synthetic Midterm'}
    pid=db.database.questionPaperDetails.insert_one(doc).inserted_id
    return db,subject,fid,pid,{'user_id':str(uid),'role':2}

def test_scoped_reads_are_read_only_and_foreign_papers_are_excluded():
    db,subject,fid,pid,_=setup();foreign=ObjectId()
    db.database.questionPaperDetails.insert_one({**paper(),'subject_id':subject['_id'],'faculty_id':foreign})
    db.database.questionPaperDetails.insert_one({**paper(),'subject_id':subject['_id'],'faculty_id':fid,'institute_id':OTHER})
    before=db.database.questionPaperDetails.count_documents({})
    d=run(q.read(db,I,course=str(subject['_id'])))
    assert len(d['papers'])==1 and d['scope']['paper']=='saved:'+str(pid)
    assert db.database.questionPaperDetails.count_documents({})==before and db.database.report_builds.count_documents({})==0
    assert 'answer' not in str(d['data']['rows']).lower()
    with pytest.raises(HTTPException):run(q.read(db,OTHER,course=str(subject['_id'])))

def test_exam_rubric_reuses_allocations_and_stale_version_does_not_publish_them():
    db,subject,fid,_,_=setup();eid=db.database.newsavedDocs.insert_one({'subject_id':subject['_id'],'faculty_id':fid,'question_paper':{'version':'v1','no_of_questions':1,'text':'Q1. Explain inertia'}}).inserted_id
    db.database.evaluationDetails.insert_one({'exam_id':eid,'faculty_id':fid,'paper_version':'v1','totalMarks':3,'questionEvaluationDetails':[{'question_label':'1','maxMarks':3,'cos':[{'co_code':'CO1','marks':3}]}]})
    d=run(q.read(db,I,course=str(subject['_id']),paper='exam:'+str(eid)))['data']
    assert d['rows'][0]['allocations']=={'CO1':3} and d['rows'][0]['text']
    db.database.newsavedDocs.update_one({'_id':eid},{'$set':{'question_paper.version':'v2'}})
    d=run(q.read(db,I,course=str(subject['_id']),paper='exam:'+str(eid)))['data']
    assert not d['rows'] and any('different paper' in i for i in d['issues'])

def test_excel_pdf_keep_unknowns_and_escape_literal_user_text_with_matching_explorer():
    db,subject,_,_,_=setup();d=run(q.read(db,I,course=str(subject['_id'])))
    d['data']['rows'][1]['text']='=HYPERLINK("bad") <script>'
    d['data']['filtered_rows']=q.explorer(d['data']['rows'],missing='difficulty')
    book=load_workbook(io.BytesIO(q.workbook(d)));assert book.active.max_row==2
    assert book.active['H2'].value is None
    assert book.active['C2'].data_type=='s'
    assert '<script>' not in q.pdf_html(d)
    assert len(q.explorer(d['data']['rows'],'CO2'))==1

def test_http_scope_role_and_export_revision_are_enforced():
    from app.api.routers import question_paper_quality as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db,subject,_,pid,identity=setup();app=FastAPI();app.include_router(router.router)
    app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    async def check():
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as c:
            params={'course':str(subject['_id']),'paper':'saved:'+str(pid)}
            r=await c.get('/reports/question-paper-quality',params=params);assert r.status_code==200
            assert (await c.get('/reports/question-paper-quality/export',params=params)).status_code==409
            rev=r.json()['data']['revision'];assert (await c.get('/reports/question-paper-quality/export',params={**params,'revision':rev})).status_code==200
            db.database.questionPaperDetails.update_one({'_id':pid},{'$set':{'editor_content':'changed'}})
            assert (await c.get('/reports/question-paper-quality/export',params={**params,'revision':rev})).status_code==409
            identity['role']=1;assert (await c.get('/reports/question-paper-quality',params=params)).status_code==403
    run(check())

def test_real_save_and_edit_routes_preserve_metadata_and_invalidate_edited_content(monkeypatch):
    from app.api.routers import question_paper as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db,subject,fid,_,identity=setup()
    async def faculty(*args):return {},str(fid)
    async def kind(*args):return 'college'
    monkeypatch.setattr(router,'_require_faculty',faculty)
    monkeypatch.setattr(router,'_get_institute_type',kind)
    monkeypatch.setattr(router,'process_and_upload_base64_images',lambda text,*args:text.replace('<!--raw-->','<!--processed-->'))
    monkeypatch.setattr(router,'generate_docx_from_html',lambda *args:b'fake-docx')
    monkeypatch.setattr(router,'upload_file_to_imagekit',lambda *args:{'url':'https://fixture.invalid/paper.docx','file_id':'fixture'})
    monkeypatch.setattr(router,'delete_imagekit_file',lambda *args:None)
    app=FastAPI();app.include_router(router.router)
    app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    async def check():
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
            p=paper();original=p['editor_content']+'<!--raw-->'
            body={'subjectId':str(subject['_id']),'editorContent':original,'qualityMetadata':{'sourceHtml':original,'blueprint':p['quality_metadata']['blueprint']}}
            response=await client.post('/question-paper/save',json=body);assert response.status_code==201,response.text
            saved=response.json()['questionPaper'];assert saved['qualityMetadata']['content_hash']==m.content_hash(saved['editorContent'])
            response=await client.put('/question-paper/'+saved['_id'],json={'editorContent':saved['editorContent']+'<p>Edited task</p>',
                'qualityMetadata':{'contentHash':saved['qualityMetadata']['content_hash'],'blueprint':saved['qualityMetadata']['blueprint']}})
            assert response.status_code==200,response.text
            updated=db.database.questionPaperDetails.find_one({'_id':ObjectId(saved['_id'])})
            assert any('earlier paper' in i for i in analyse(updated)['issues'])
    run(check())


def test_opens_on_a_course_with_papers_and_flags_empty_courses():
    db=world(3);fid=ObjectId();db.database.facultyDetails.insert_one({'_id':fid,'institute_id':I})
    courses=list(db.database.subjectDetails.find({'institute_id':I,'is_deleted':{'$ne':True}}))
    target=courses[-1]
    db.database.questionPaperDetails.insert_one({**paper(),'subject_id':target['_id'],'faculty_id':fid})
    d=run(q.read(db,I))
    assert d['scope']['course']==str(target['_id']) and len(d['papers'])==1 and d['data']
    flags={c['id']:c['has_papers'] for c in d['courses']}
    assert flags[str(target['_id'])] is True and sum(flags.values())==1
    # A paper by staff of another college never marks a course as having papers.
    db.database.questionPaperDetails.insert_one({**paper(),'subject_id':courses[0]['_id'],'faculty_id':ObjectId()})
    assert sum(c['has_papers'] for c in run(q.read(db,I))['courses'])==1


def test_complete_needs_marks_co_and_bloom_but_not_optional_extras():
    rows=[q.row(1,'Define inertia',2,'A',{'CO1':'Recall'},['CO1'],bloom=1),
          q.row(2,'Explain motion',3,'A',{'CO1':'Recall'},['CO1']),
          q.row(3,'Apply laws',5,'A',{'CO1':'Recall'},[],bloom=3)]
    s=q.analyse(rows,{'CO1':'Recall'},[],10,10)['summary']
    assert s['metadata_complete']==1 and s['missing']['difficulty']==3
