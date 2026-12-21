import asyncio
from typing import Literal
from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.db.mongodb import get_database
from app.api.routers.reports_overview import _attainment_institute, _pdf, XLSX
from app.services import outcome_trends as service

router=APIRouter(tags=['outcome-trends'])


@router.get('/reports/outcome-trends/candidate')
async def candidate(response:Response,family:Literal['PO','PSO'],programme:str,batch:str,
                    semester:int=Query(...,ge=1,le=20),department:str|None=None,
                    identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    envelope=await service.candidate(db,institute,family,programme,department,batch,semester)
    response.headers['Cache-Control']='no-store'
    return service.heat.view(envelope,page_size=1)


class Period(BaseModel):
    family:Literal['PO','PSO']
    programme:str
    department:str|None=None
    batch:str
    semester:int=Field(ge=1,le=20)
    report_id:str=Field(max_length=100)
    expected_revision:int=Field(ge=0)
    academic_year:str=Field(max_length=9)
    as_of:str=Field(max_length=10)
    classification:Literal['institution','synthetic_demo']
    dates_confirmed:Literal[True]


@router.post('/reports/outcome-trends/periods',status_code=201)
async def capture(body:Period,response:Response,identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    response.headers['Cache-Control']='no-store'
    values=body.model_dump();values.pop('dates_confirmed')
    return await service.capture(db,institute,identity['user_id'],**values)


@router.get('/reports/outcome-trends')
@router.get('/reports/outcome-trends/{format}')
async def report(response:Response,format:str|None=None,family:Literal['PO','PSO']='PO',programme:str|None=None,
                 department:str|None=None,semester:int=Query(6,ge=1,le=20),mode:Literal['years','batches']='years',
                 batch:str|None=None,year:str|None=Query(None,max_length=9),code:str|None=Query(None,max_length=30),
                 focus_batch:str|None=Query(None,max_length=40),
                 history_revision:str|None=Query(None,max_length=64),identity=Depends(get_current_identity),db=Depends(get_database)):
    institute=await _attainment_institute(identity,db)
    result=await service.read(db,institute,family,programme,department,semester,mode,batch,year,code,focus_batch)
    response.headers['Cache-Control']='no-store'
    if not format:return result
    if format not in ('export','pdf'):raise HTTPException(404,'Unknown format')
    if not result.get('data') or not result['data']['rows']:raise HTTPException(409,'No recorded periods to export')
    if history_revision != result['data']['revision']:raise HTTPException(409,'History changed; refresh before exporting')
    if format=='pdf':
        download=await _pdf(service.pdf_html(result),'outcome-performance-trend',{})
    else:
        download=Response(await asyncio.to_thread(service.workbook,result),media_type=XLSX,
            headers={'Content-Disposition':'attachment; filename="outcome-performance-trend.xlsx"'})
    download.headers['Cache-Control']='no-store'
    return download
