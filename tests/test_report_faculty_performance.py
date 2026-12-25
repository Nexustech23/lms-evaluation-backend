import asyncio,copy,io,json
import pytest
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import load_workbook
from app.services import report_faculty_performance as r,report_jobs,report_store
from tests.test_report_faculty_load import world,F1,F2,I,B,P,OTHER,FOREIGN


def fixture():
 db=world()
 for i in range(12):
  db.database.academic_transcripts.insert_one({'institute_id':I,'batch_id':B,'semester_no':1,'student_id':f'PRIVATE-STUDENT-{i}',
   'subjects':[{'subject':'Course 000','grade':'A' if i<8 else 'F'},{'subject':'Course 006','grade':'F'}]})
 return db


def test_real_result_join_weighted_sum_privacy_and_allocation_gaps():
 data=asyncio.run(r.build(fixture(),I));teacher=next(x for x in data['faculty'] if x['id']==str(F1))
 assert teacher['allocated']==3 and teacher['available']==2
 assert teacher['passed_results']==8 and teacher['classified_results']==24
 assert teacher['pass_pct']==33.3 and teacher['partial'] is True
 assert data['allocation_gaps']=={'unassigned':1,'unresolved':2}
 assert teacher['feedback_score'] is None and teacher['feedback_state']=='not_collected'
 assert 'PRIVATE-STUDENT' not in json.dumps(data) and 'Secret teacher' not in json.dumps(data)


def test_comparison_covers_all_pages_without_disclosing_course_details():
 data=asyncio.run(r.build(fixture(),I))
 first=data['faculty'][0]
 data['faculty']=[{**copy.deepcopy(first),'id':str(ObjectId()),'name':f'Faculty {i}'} for i in range(14)]
 result=r.view(data,page=2)
 assert len(result['faculty']['items'])==6 and len(result['comparison'])==14
 assert result['comparison'][0]['page']==1 and result['comparison'][8]['page']==2
 assert result['summary']['faculty']==14
 assert all('courses' not in item and 'classified_results' not in item for item in result['comparison'])


def test_true_zero_and_missing_not_replaced_by_zero():
 db=fixture();db.database.academic_transcripts.update_many({}, {'$set':{'subjects':[{'subject':'Course 002','grade':'F'}]}})
 data=asyncio.run(r.build(db,I));teachers={t['id']:t for t in data['faculty']}
 assert teachers[str(F2)]['pass_pct']==0 and teachers[str(F2)]['passed_results']==0
 assert teachers[str(F1)]['pass_pct'] is None


def test_small_groups_are_hidden_before_faculty_aggregation_and_in_exports():
 db=fixture();db.database.academic_transcripts.delete_many({'student_id':{'$in':['PRIVATE-STUDENT-9','PRIVATE-STUDENT-10','PRIVATE-STUDENT-11']}})
 data=asyncio.run(r.build(db,I));data['report_id']='f'*32
 teacher=next(t for t in data['faculty'] if t['id']==str(F1))
 assert teacher['suppressed']==2 and teacher['pass_pct'] is None and teacher['classified_results'] is None
 assert all(c['appeared'] is None and c['passed'] is None and c['pass_pct'] is None for c in teacher['courses'])
 view=r.view(data,export=True);book=load_workbook(io.BytesIO(r.workbook(view)))
 assert book.active['F2'].value is None and book.active['H2'].value is None
 assert 'PRIVATE-STUDENT' not in r.pdf_html(view)


def test_stale_duplicate_and_unknown_results_flag_review_without_false_failures():
 db=fixture();db.database.academic_transcripts.insert_one({'institute_id':I,'batch_id':B,'semester_no':1,'student_id':'UNKNOWN','subjects':[{'subject':'Course 000','grade':'?'}]})
 data=asyncio.run(r.build(db,I));teacher=next(t for t in data['faculty'] if t['id']==str(F1))
 assert teacher['review']==1 and teacher['passed_results']==8 and teacher['classified_results']==24
 assert r.view(data)['summary']['attention']>=1


def test_scope_ownership_and_no_source_writes():
 db=fixture();before=db.database.academic_transcripts.count_documents({})
 with pytest.raises(HTTPException):asyncio.run(r.build(db,I,programme=str(FOREIGN)))
 data=asyncio.run(r.build(db,I))
 assert db.database.academic_transcripts.count_documents({})==before
 assert db.database.report_outbox.count_documents({})==0
 assert 'Secret' not in json.dumps(data)


def test_pagination_search_full_export_and_literal_labels():
 data=asyncio.run(r.build(fixture(),I));data['report_id']='f'*32
 data['faculty']*=5
 assert len(r.view(data)['faculty']['items'])==8 and len(r.view(data,page=2)['faculty']['items'])==2
 exported=r.view(data,search='EMP01',export=True)
 assert exported['faculty']['total']==5
 exported['faculty']['items'][0]['name']='=TEST()<script>'
 book=load_workbook(io.BytesIO(r.workbook(exported)))
 assert book.active.max_row==6 and book.active['A2'].data_type=='s'
 assert '<script>' not in r.pdf_html(exported) and '&lt;script&gt;' in r.pdf_html(exported)


def test_worker_own_saved_kind_no_ai_and_cross_tenant_access():
 db=fixture()
 async def run():
  await report_jobs.ensure_indexes(db);job=await report_jobs.request_build(db,I,report_type=r.KIND)
  await report_jobs.run_attainment_build({'db':db},job['_id']);done=await report_jobs.get_build(db,I,job['_id'])
  assert done['state']=='complete'
  data=(await r.read(db,I,report_id=done['report_id']))['data']
  assert r.view(data)['summary']['faculty']==2
  with pytest.raises(HTTPException):await r.read(db,OTHER,report_id=done['report_id'])
  assert db.database.report_builds.count_documents({})==1
 asyncio.run(run())


def test_http_access_and_exports():
 import httpx
 from fastapi import FastAPI
 from app.api.routers import reports_faculty_performance
 from app.api.deps import get_current_identity
 from app.db.mongodb import get_database
 db=fixture();uid=ObjectId();db.database.users.insert_one({'_id':uid});db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':uid}})
 identity={'role':2,'user_id':str(uid)};app=FastAPI();app.include_router(reports_faculty_performance.router)
 app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
 async def run():
  key=r.saved.scope_key(I,None,None,None);g=await report_store.reserve(db,I,key,report_type=r.KIND)
  snapshot=await report_store.publish(db,I,key,g,await r.build(db,I),source_revision=0,report_type=r.KIND)
  params={'report_id':snapshot['report_id']}
  async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
   assert (await c.get('/reports/faculty-performance',params=params)).status_code==200
   result=await c.get('/reports/faculty-performance/export',params=params)
   assert result.status_code==200 and load_workbook(io.BytesIO(result.content)).active.max_row==3
   identity['role']=3
   assert (await c.get('/reports/faculty-performance',params=params)).status_code==403
 asyncio.run(run())
