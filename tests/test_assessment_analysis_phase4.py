import asyncio
from copy import deepcopy
import io
import json
from unittest.mock import AsyncMock

from bson import ObjectId
from fastapi import FastAPI, HTTPException
import httpx
from openpyxl import load_workbook
import pytest

from app.services import report_assessment_analysis as a, report_consolidated_co as co
from tests.test_report_consolidated_co import fixture, saved
from tests.test_report_co_register import world, I, FOREIGN


def data():
    subject,programme,exams=fixture()
    for exam in exams:
        template=deepcopy(exam['answers'][0]);exam['answers']=[]
        for i in range(10):
            answer=deepcopy(template);answer.update(_id=ObjectId(),student_id=f'S{i}',student_name=f'Private student {i}',filename=f'S{i}.pdf')
            for cell in answer['questionwise_marking'][0]['co_marks']:cell['obtained_marks']=i+1
            exam['answers'].append(answer)
    return subject,programme,exams


def report():
    s,p,e=data();result=saved();row=result['courses'][0]
    row.update(co.assess(s,p,e));row['name']='Physics <script>';row['code']='=SUM(1,2)'
    result['rules']='consolidated-co-v2'
    return result


def test_per_instrument_means_and_co_counts_use_actual_saved_marks_not_cohort_levels():
    s,p,e=data();before=deepcopy(e);result=a.build_course(s,p,e)
    internal=next(x for x in result['instruments'] if x['component']=='internal')
    assert internal['instrument']=='Class test' and internal['weight']==40
    assert internal['performance']['average']==55 and internal['performance']['students']==10
    assert internal['performance']['cos'][0]=={'code':'CO1','students':10,'average':55,'meeting_comparison':6}
    assert next(x for x in result['instruments'] if x['component']=='external')['performance'] is None
    assert e==before


def test_internal_performance_is_available_before_external_results_and_with_bad_weights():
    s,p,e=data();e[1]['answers']=[];e[0]['weightage']=20
    result=co.assess(s,p,e)
    assert result['status']=='needs_configuration'
    analysis=result['assessment_analysis'];assert analysis['configuration_issues']
    assert next(x for x in analysis['instruments'] if x['component']=='internal')['performance']['status']=='ready'


@pytest.mark.parametrize('kind',['Project','Presentation','Practical','Seminar','Activity','Case Study','MOOC','Mid-semester','Assignment'])
def test_internal_instrument_aliases_and_zero_weight_performance(kind):
    s,p,e=data();e[0].update(exam_type=kind,weightage=0)
    assert co.component(e[0])=='internal'
    result=a.build_course(s,p,e);item=next(x for x in result['instruments'] if x['id']==str(e[0]['_id']))
    assert item['instrument']!='Other / unclassified' and item['performance']['average']==55


def test_no_folder_name_guess_or_misclassification_of_near_prefixes():
    for kind in ['PROJECTOR','PRESENTATIONAL','MIDNIGHT','LABOUR']:
        exam={'exam_type':kind,'folder_name':'Mid semester'}
        assert co.component(exam)=='unknown' and a.instrument(exam)=='Other / unclassified'
    assert co.component({'exam_type':'Project','assessment_component':'external'})=='external'
    assert co.component({'exam_type':'Project','is_course_exit_summary':True})=='indirect'


@pytest.mark.parametrize('bad',['duplicate','unknown_co','zero_max','missing','non_numeric','bad_counted','source_conflict'])
def test_bad_instrument_data_blocks_its_percentage_only(bad):
    s,p,e=data();answer=e[0]['answers'][0];q=answer['questionwise_marking'][0]
    if bad=='duplicate':e[0]['answers'].append(deepcopy(answer))
    if bad=='unknown_co':q['co_marks'][0]['co_code']='CO999'
    if bad=='zero_max':q['co_marks'][0]['max_marks']=0
    if bad=='missing':answer['questionwise_marking']=[]
    if bad=='non_numeric':q['co_marks'][0]['obtained_marks']='bad'
    if bad=='bad_counted':q['counted']='false'
    if bad=='source_conflict':answer['_invalid_source']=True
    perf=a.performance(e[0],{'CO1','CO2'},50)
    assert perf['status']=='needs_review' and perf['average'] is None and perf['issues']
    assert all(c['average'] is None for c in perf['cos'])


def test_pending_review_excluded_attendance_and_optional_choices(monkeypatch):
    s,p,e=data()
    for answer in e[0]['answers']:
        extra=deepcopy(answer['questionwise_marking'][0]);extra.update(question_no=9,counted=False)
        extra['co_marks'][0]['obtained_marks']=1000
        answer['questionwise_marking'].append(extra)
    assert a.performance(e[0],{'CO1','CO2'},50)['average']==55
    e[0]['answers'].append({**deepcopy(e[0]['answers'][0]),'_id':ObjectId(),'student_id':'absent','attendance_status':'absent'})
    e[0]['answers'].append({**deepcopy(e[0]['answers'][0]),'_id':ObjectId(),'student_id':'deleted','deleted':True})
    perf=a.performance(e[0],{'CO1','CO2'},50)
    assert perf['students']==10 and perf['excluded']==1
    from app.services import evaluation_review
    monkeypatch.setattr(evaluation_review,'pending_review',lambda _:True)
    assert a.performance(e[0],{'CO1','CO2'},50)['status']=='needs_review'


def test_small_groups_missing_results_real_zero_and_unassessed_co():
    s,p,e=data();exam=e[0]
    for answer in exam['answers']:
        for cell in answer['questionwise_marking'][0]['co_marks']:cell['obtained_marks']=0
    perf=a.performance(exam,{'CO1','CO2','CO3'},50)
    assert perf['average']==0 and perf['cos'][-1]['average'] is None and perf['cos'][-1]['students']==0
    exam['answers'].pop();assert a.performance(exam,{'CO1','CO2'},50)['status']=='small_group'
    assert a.performance(exam,{'CO1','CO2'},50)['average'] is None
    exam['answers']=[];assert a.performance(exam,{'CO1'},None)['status']=='not_evaluated'
    assert a.build_course(s,p,[])['configuration_issues']


def test_views_are_anonymous_scoped_and_legacy_snapshots_do_not_fabricate_results():
    source=report();before=deepcopy(source)
    methodology=a.view(source,'methodology');continuous=a.view(source,'continuous')
    assert methodology['selected_course']['direct_weight']==100
    assert len(methodology['selected_course']['instruments'])==2
    assert len(continuous['selected_course']['instruments'])==1
    assert continuous['selected_course']['excluded_instruments']==1
    encoded=json.dumps(continuous)
    assert 'Private student' not in encoded and '_students' not in encoded and 'questionwise' not in encoded
    assert source==before
    assert a.view(source,'continuous',search='no course')['selected_course'] is None
    with pytest.raises(HTTPException):a.view(source,'continuous',course='foreign')
    with pytest.raises(HTTPException):a.view(source,'continuous',department='foreign')
    with pytest.raises(HTTPException):a.view(source,'other')
    source['courses'][0].pop('assessment_analysis')
    legacy=a.view(source,'methodology')['selected_course']
    assert not legacy['available'] and not legacy['configured'] and not legacy['instruments']
    assert legacy['direct_weight'] is None and legacy['weights']['internal'] is None


def test_exports_freeze_config_means_and_escape_text_without_student_identifiers():
    source=report();view=a.view(source,'continuous',course='course',export=True)
    book=load_workbook(io.BytesIO(a.workbook(view)))
    assert book['Assessment instruments']['B2'].value=='=SUM(1,2)' and book['Assessment instruments']['B2'].data_type=='s'
    assert book['Assessment instruments']['K2'].value==55
    markup=a.pdf_html(view)
    assert '&lt;script&gt;' in markup and '<script>' not in markup and 'Private student' not in markup
    assert '55' in markup and source['report_id'] in markup
    method=a.view(source,'methodology',export=True)
    assert load_workbook(io.BytesIO(a.workbook(method)))['Saved cohort bands'].max_row==5
    assert 'Cohort level' in a.pdf_html(method)


def test_http_tenant_snapshot_role_export_and_shared_build_contract(monkeypatch):
    from app.api.routers import reports_consolidated_co as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    from app.services import report_store,report_jobs
    db=world(0);uid=ObjectId();db.database.users.insert_one({'_id':uid});db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':uid}})
    identity={'role':2,'user_id':str(uid)};app=FastAPI();app.include_router(router.router)
    app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    dispatch=AsyncMock();monkeypatch.setattr(report_jobs,'dispatch',dispatch)
    async def scenario():
        key=co.scope_key(I,None,None,None);generation=await report_store.reserve(db,I,key,report_type=co.KIND)
        payload=report();frozen=await report_store.publish(db,I,key,generation,payload,report_type=co.KIND,source_revision=0)
        params={'report_id':frozen['report_id'],'course':'course'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            for kind in ('continuous','methodology'):
                path=f'/reports/assessment-analysis/{kind}'
                response=await client.get(path,params=params)
                assert response.status_code==200 and response.headers['cache-control']=='no-store'
                assert response.json()['data']['report_id']==frozen['report_id'] and 'Private student' not in response.text
                export=await client.get(path+'/export',params=params)
                assert export.status_code==200 and load_workbook(io.BytesIO(export.content))['Report info']['B1'].value==frozen['report_id']
                assert (await client.get(path,params={**params,'course':'foreign'})).status_code==404
                assert (await client.get(path+'/export',params={**params,'batch':str(FOREIGN)})).status_code==409
            assert dispatch.await_count==0
            identity['role']=3
            assert (await client.get('/reports/assessment-analysis/continuous',params=params)).status_code==403
            assert (await client.get('/reports/assessment-analysis/methodology/export',params=params)).status_code==403
        # The old v1 rule gets one existing report build, never a second worker kind.
        payload['rules']='consolidated-co-v1';generation=await report_store.reserve(db,I,key,report_type=co.KIND)
        await report_store.publish(db,I,key,generation,payload,report_type=co.KIND,source_revision=0)
        envelope=await co.read(db,I)
        assert envelope['stale'] and envelope['state']=='updating' and dispatch.await_count==1
        assert envelope['data']['rules']=='consolidated-co-v1'
    asyncio.run(scenario())
