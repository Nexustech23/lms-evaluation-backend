"""Shared authenticated HTTP boundary for saved final-PO and faculty reports."""
import asyncio
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _attainment_institute, _pdf, XLSX
from app.db.mongodb import get_database


def router_for(report):
    router=APIRouter(prefix='/reports/'+report.KIND,tags=['reports'],dependencies=[Depends(get_current_identity)])

    @router.get('')
    async def overview(response:Response,programme:Optional[str]=None,batch:Optional[str]=None,
            semester:Optional[int]=Query(None,ge=1,le=20),report_id:Optional[str]=None,
            period:Optional[str]=Query(None,max_length=100),search:str=Query('',max_length=150),page:int=Query(1,ge=1),
            identity=Depends(get_current_identity),db=Depends(get_database)):
        institute=await _attainment_institute(identity,db)
        result=await report.read(db,institute,programme,batch,semester,report_id)
        if result['data']:result['data']=report.view(result['data'],period,search,page)
        response.headers['Cache-Control']='no-store'
        if not result['data'] and result['state']!='failed':response.status_code=202;response.headers['Retry-After']='2'
        return result

    @router.post('/rebuild')
    async def rebuild(response:Response,programme:Optional[str]=None,batch:Optional[str]=None,
            semester:Optional[int]=Query(None,ge=1,le=20),identity=Depends(get_current_identity),db=Depends(get_database)):
        institute=await _attainment_institute(identity,db)
        result=await report.read(db,institute,programme,batch,semester,rebuild=True)
        result['data']=None;response.status_code=202;response.headers['Cache-Control']='no-store';return result

    @router.get('/{format}')
    async def export(format:str,report_id:str,programme:Optional[str]=None,batch:Optional[str]=None,
            semester:Optional[int]=Query(None,ge=1,le=20),period:Optional[str]=Query(None,max_length=100),
            search:str=Query('',max_length=150),identity=Depends(get_current_identity),db=Depends(get_database)):
        if format not in ('export','pdf'):raise HTTPException(404,'Unknown export format')
        institute=await _attainment_institute(identity,db)
        snapshot=(await report.read(db,institute,programme,batch,semester,report_id))['data']
        data=report.view(snapshot,period,search,export=True)
        if format=='pdf':
            if report.pdf_rows(data)>2000:raise HTTPException(400,'Select a smaller scope for PDF, or download Excel')
            response=await _pdf(report.pdf_html(data),report.KIND,{})
        else:response=Response(await asyncio.to_thread(report.workbook,data),media_type=XLSX,
            headers={'Content-Disposition':f'attachment; filename="{report.KIND}.xlsx"'})
        response.headers['Cache-Control']='no-store';return response

    return router
