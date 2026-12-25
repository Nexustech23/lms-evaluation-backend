import asyncio,io
from bson import ObjectId
from fastapi import HTTPException
import pytest
from openpyxl import load_workbook
from app.services import report_curriculum_structure as report
from tests.test_report_co_register import world as catalogue_world,I,P,D,B,OTHER,FOREIGN

def run(coro):return asyncio.run(coro)
def world():
 db=catalogue_world(10)
 types=['Core','Elective','Open elective','Project','Internship','Dissertation','Theory','Lab','Foundation',None]
 for i,t in enumerate(types):db.database.subjectDetails.update_one({'subject_code':f'S{i}'},{'$set':{'course_type':t,'credits':0 if i==0 else 3}})
 return db

def build(db,**kw):return run(report.build(db,I,**kw))

@pytest.mark.parametrize('raw,expected,state',[(None,'unclassified','missing'),('','unclassified','missing'),('  ','unclassified','missing'),('Lab','unclassified','delivery_only'),('Theory','unclassified','delivery_only'),('Core','core','recognised'),(' programme_core ','core','recognised'),('Open elective','open_elective','recognised'),('Internship','internship','recognised'),('Foundation','other','unrecognised'),(True,'unclassified','invalid'),({'unexpected':1},'unclassified','invalid')])
def test_categories_do_not_infer_curriculum_from_delivery_or_names(raw,expected,state):
 row=report.classification({'course_type':raw,'subject_name':'Final year project'})
 assert row['category']==expected and row['classification_state']==state
 assert row['needs_classification']==(state!='recognised')

def test_explicit_category_precedes_delivery_and_original_labels_are_preserved():
 row=report.classification({'curriculum_category':'Open elective','course_type':'Lab'})
 assert row['category']=='open_elective' and row['delivery']=='Lab' and row['category_source']=='curriculum_category'
 assert report.classification({'curriculum_category':{},'course_type':'Core'})['category']=='unclassified'
 assert report.classification({'curriculum_category':' ','course_type':'Internship'})['category']=='internship'

def test_counts_groups_graphs_and_read_only_scope():
 db=world();before=list(db.database.subjectDetails.find());data=build(db)
 assert data['summary']=={'courses':10,'semesters':2,'needs_classification':4,'missing_semester':0}
 assert sum(data['categories'].values())==10 and sum(s['total'] for s in data['semesters'])==10
 assert all(sum(s['categories'].values())==s['total'] for s in data['semesters'])
 assert data['categories']['unclassified']==3 and data['categories']['other']==1
 assert data['curricula']['total']==1 and data['curricula']['items'][0]['total']==10
 assert before==list(db.database.subjectDetails.find())
 assert 'Secret' not in str(data)

def test_search_and_category_filters_do_not_change_scope_charts_or_export_coverage():
 db=world();data=build(db,category='needs_review',search='Course')
 assert data['summary']['courses']==10 and data['courses']['total']==4
 assert sum(data['categories'].values())==10
 exported=build(db,category='needs_review',export=True)
 assert len(exported['courses']['items'])==4
 assert all(c['needs_classification'] for c in exported['courses']['items'])
 assert build(db,search='no matches')['curricula']['items']==[]
 assert build(db,semester=1)['summary']['courses']==5

def test_missing_invalid_semesters_and_legacy_deleted_records_remain_honest():
 db=world()
 for i,value in enumerate([None,True,'1',21]):db.database.subjectDetails.update_one({'subject_code':f'S{i}'},{'$set':{'semester':value}})
 db.database.subjectDetails.update_one({'subject_code':'S9'},{'$set':{'deleted':True}})
 data=build(db,issue='missing_semester')
 assert data['summary']['courses']==9 and data['summary']['missing_semester']==4
 assert data['courses']['total']==4
 assert any(s['semester'] is None and s['total']==4 for s in data['semesters'])
 assert all(s['semester'] is None for g in data['curricula']['items'] for s in g['semesters'])

def test_batches_are_distinct_even_when_labels_and_course_names_match():
 db=catalogue_world(0)
 for i in range(7):
  bid=ObjectId();db.database.batchDetails.insert_one({'_id':bid,'institute_id':I,'programme_id':P,'department_id':D,'batch_name':'Same label'})
  db.database.subjectDetails.insert_one({'institute_id':I,'programme_id':P,'department_id':D,'batch_id':bid,'semester':1,'subject_name':'Physics','course_type':'Core'})
 data=build(db,page_size=2,page=2)
 assert data['curricula']['total']==7 and data['curricula']['pages']==4 and data['courses']['total']==7
 assert len(data['curricula']['items'])==2
 assert len({g['id'] for g in build(db,export=True)['curricula']['items']})==7
 assert len(build(db,export=True)['courses']['items'])==7
 assert build(db,page=999)['curricula']['page']==2

@pytest.mark.parametrize('kw',[{'programme':str(FOREIGN)},{'department':'bad-id'},{'batch':str(FOREIGN)},{'category':'invented'},{'issue':'invented'},{'semester':True}])
def test_invalid_or_foreign_scope_is_rejected(kw):
 with pytest.raises(HTTPException):build(world(),**kw)

def test_export_strings_and_pdf_charts_are_safe_and_complete():
 db=world();db.database.subjectDetails.update_one({'subject_code':'S0'},{'$set':{'subject_name':'=SUM(A1)','curriculum_category':'<script>unsafe</script>'}})
 data=build(db,export=True);book=load_workbook(io.BytesIO(report.workbook(data)))
 assert book['Curriculum courses'].max_row==11
 row=next(row for row in book['Curriculum courses'].iter_rows() if row[5].value=='=SUM(A1)')
 assert row[5].data_type=='s' and row[7].data_type=='s'
 html=report.pdf_html(data);assert '&lt;script&gt;' not in html or '<script>' not in html
 assert '<script>' not in html and 'semester composition' in html
 assert 'width:' in html and 'NaN' not in html and 'Infinity' not in html
 assert html.count('=SUM(A1)')==1
 empty=build(catalogue_world(0));assert empty['summary']['courses']==0 and empty['semesters']==[]
 assert len(report.workbook({**empty,'courses':{'items':[],'total':0}}))>0

def test_http_role_scope_pagination_and_all_matching_export():
 import httpx
 from app.main import app
 from app.api.deps import get_current_identity
 from app.db.mongodb import get_database
 db=world();uid=ObjectId();db.database.users.insert_one({'_id':uid});db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':uid}})
 identity={'role':2,'user_id':str(uid)};previous=app.dependency_overrides.copy();app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
 async def scenario():
  async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
   r=await c.get('/reports/curriculum-structure',params={'category':'core','page_size':1});assert r.status_code==200 and r.headers['cache-control']=='no-store'
   assert r.json()['courses']['total']==1
   r=await c.get('/reports/curriculum-structure/export',params={'category':'needs_review'});assert r.status_code==200
   assert load_workbook(io.BytesIO(r.content)).active.max_row==5
   assert (await c.get('/reports/curriculum-structure',params={'batch':str(FOREIGN)})).status_code==404
   assert (await c.get('/reports/curriculum-structure/invalid')).status_code==404
   identity['role']=3
   assert (await c.get('/reports/curriculum-structure')).status_code==403
   assert (await c.get('/reports/curriculum-structure/export')).status_code==403
 try:run(scenario())
 finally:app.dependency_overrides.clear();app.dependency_overrides.update(previous)
