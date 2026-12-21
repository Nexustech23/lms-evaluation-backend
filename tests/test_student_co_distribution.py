import asyncio
from copy import deepcopy
import io
import json

from bson import ObjectId
from fastapi import FastAPI, HTTPException
import httpx
from openpyxl import load_workbook
import pytest

from app.services import report_consolidated_co as report, report_student_co_distribution as dist
from tests.test_report_consolidated_co import saved
from tests.test_report_co_register import world, I, FOREIGN


def course():
    row = saved()['courses'][0]
    template = row['_students'][0]
    values = [0, 39.99, 40, 59.99, 60, 69.99, 70, 100, None]
    row['_students'] = []
    for i, value in enumerate(values):
        student = deepcopy(template)
        student.update(key=str(i), name=f'Student {i}', roll_no=f'R{i:02}', enrollment_no=f'E{i:02}', matched=i != 0)
        student['cos'] = {'CO1': {'percent': value, 'internal': value, 'external': None, 'status': 'ready' if value is not None else 'incomplete'},
                          'CO2': {'percent': 80, 'internal': 80, 'external': 80, 'status': 'ready'}}
        row['_students'].append(student)
    return row


def test_boundaries_denominator_missing_and_comparison_are_distinct_from_cohort_levels():
    row=course();before=deepcopy(row);data=dist.view(row)
    counts=data['distribution']['rows'][0]
    assert counts['counts']=={'under40':2,'40to60':2,'60to70':2,'70plus':2,'not_assessed':1}
    assert counts['total']==9 and counts['assessed']==8 and counts['meeting_comparison']==5
    assert data['distribution']['unmatched']==1
    assert row==before
    assert 'cohort' in data['distribution']['method']
    assert dist.view(row,component='external')['distribution']['rows'][0]['not_assessed']==9
    assert dist.view(row,component='internal')['distribution']['rows'][0]['counts']==counts['counts']


@pytest.mark.parametrize('value',[float('nan'),float('inf'),-1,101,True,'70'])
def test_invalid_scores_are_never_a_low_or_high_level(value):
    row=course();row['_students'][0]['cos']['CO1']['percent']=value
    assert dist.view(row)['distribution']['rows'][0]['not_assessed']==2


def test_incomplete_configuration_or_result_is_not_zero_and_missing_comparison_not_invented():
    row=course();row['_students'][0]['cos']['CO1']['status']='incomplete'
    assert dist.view(row)['distribution']['rows'][0]['not_assessed']==2
    row['issues']=['Invalid weights']
    assert all(r['not_assessed']==9 and not r['assessed'] for r in dist.view(row)['distribution']['rows'])
    row=course();row['comparison_percent']=None
    assert dist.view(row)['distribution']['rows'][0]['meeting_comparison'] is None
    row['_students']=[]
    data=dist.view(row);assert data['students']['total']==0 and data['students']['pages']==1
    assert all(sum(r['counts'].values())==0 for r in data['distribution']['rows'])


def test_filter_search_paging_and_download_agree_while_graph_keeps_whole_course_denominator():
    row=course()
    data=dist.view(row,co='CO1',band='70plus',page_size=1)
    assert data['students']['total']==2 and data['students']['pages']==2
    assert data['students']['items'][0]['roll_no']=='R06'
    assert data['distribution']['rows'][0]['total']==9
    assert dist.view(row,search='e07',co='CO1',band='70plus')['students']['items'][0]['name']=='Student 7'
    assert dist.view(row,search='r08',co='CO1',band='not_assessed')['students']['total']==1
    full=dist.view(row,co='CO1',band='70plus',page_size=1,export=True)
    assert len(full['students']['items'])==2
    assert dist.view(row,page=999,page_size=2)['students']['page']==5
    assert not dist.view(row,search='no such student')['students']['items']


@pytest.mark.parametrize('kwargs',[{'band':'unknown'},{'component':'all'},{'co':'CO99'},{'band':'under40'},{'page':0},{'page_size':100}])
def test_invalid_selections_are_rejected(kwargs):
    with pytest.raises(HTTPException):dist.view(course(),**kwargs)


def test_exports_preserve_zeros_unknowns_filter_context_and_escape_identifiers():
    row=course();row['_students'][0].update(name='=SUM(1,2)',roll_no='<script>R00</script>')
    data=dist.view(row,export=True);book=load_workbook(io.BytesIO(dist.workbook(data,'frozen123')))
    assert book.active['A2'].value=='=SUM(1,2)' and book.active['A2'].data_type=='s'
    assert book.active['E2'].value==0
    assert book['Report info']['B1'].value=='frozen123'
    assert book['Course score distribution']['D2'].value==2
    markup=dist.pdf_html(data,'frozen123')
    assert '<script>' not in markup and '&lt;script&gt;' in markup and 'frozen123' in markup
    assert 'Whole-course distribution' in markup


def test_http_snapshot_scope_role_audit_and_export_contract(monkeypatch):
    from app.api.routers import reports_consolidated_co as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    from app.services import report_store
    from app.services.reports_backlog import ACCESS_LOG
    db=world(0);uid=ObjectId();db.database.users.insert_one({'_id':uid,'role':2,'institute_id':I})
    db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':uid}})
    identity={'role':2,'user_id':str(uid)};app=FastAPI();app.include_router(router.router)
    app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    async def scenario():
        key=report.scope_key(I,None,None,None);generation=await report_store.reserve(db,I,key,report_type=report.KIND)
        data=saved();data['courses']=[course()]
        frozen=await report_store.publish(db,I,key,generation,data,report_type=report.KIND,source_revision=0)
        params={'report_id':frozen['report_id'],'course':'course','co':'CO1','band':'70plus'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            response=await client.get('/reports/consolidated-co/students',params=params)
            assert response.status_code==200 and response.headers['cache-control']=='no-store'
            assert response.json()['students']['total']==2 and response.json()['distribution']['total']==9
            assert db.database[ACCESS_LOG].count_documents({'action':'view'})==1
            export=await client.get('/reports/consolidated-co/students/export',params=params)
            assert export.status_code==200 and load_workbook(io.BytesIO(export.content)).active.max_row==3
            assert db.database[ACCESS_LOG].count_documents({'action':'export'})==1
            # Live source edits cannot change a pinned report or an export.
            data['courses'][0]['_students'][6]['cos']['CO1']['percent']=0
            again=await client.get('/reports/consolidated-co/students',params=params)
            assert again.json()['students']['total']==2
            for path in ('students','students/export','students/pdf'):
                assert (await client.get('/reports/consolidated-co/'+path,params={**params,'course':'foreign'})).status_code==404
                assert (await client.get('/reports/consolidated-co/'+path,params={**params,'batch':str(FOREIGN)})).status_code==409
            assert (await client.get('/reports/consolidated-co/students',params={**params,'co':'CO99'})).status_code==404
            async def deny(*args,**kwargs):raise HTTPException(503,'Audit unavailable')
            monkeypatch.setattr(router,'record_access',deny)
            for path in ('students','students/export','students/pdf'):
                blocked=await client.get('/reports/consolidated-co/'+path,params=params)
                assert blocked.status_code==503 and 'Student 6' not in blocked.text
            identity['role']=3
            assert (await client.get('/reports/consolidated-co/students',params=params)).status_code==403
            assert (await client.get('/reports/consolidated-co/students/export',params=params)).status_code==403
    asyncio.run(scenario())
