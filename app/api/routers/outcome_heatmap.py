import asyncio
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.db.mongodb import get_database
from app.api.routers.reports_overview import _attainment_institute, _pdf, XLSX
from app.services import outcome_heatmap as service

router = APIRouter(tags=['outcome-heatmap'], dependencies=[Depends(get_current_identity)])


@router.get('/reports/outcome-heatmap')
async def report(response: Response, outcome: Literal['CO','PO','PSO']='CO', programme: str|None=None,
                 department: str|None=None, batch: str|None=None, semester: int|None=Query(None,ge=1,le=20),
                 search: str=Query('',max_length=150), status: str='all', sort: str='course',
                 outcome_code: str|None=Query(None,max_length=30),
                 page: int=Query(1,ge=1), page_size: int=Query(12,ge=1,le=50),
                 identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _attainment_institute(identity, db)
    envelope = await service.read(db, institute, outcome, programme, department, batch, semester)
    response.headers['Cache-Control'] = 'no-store'
    return service.view(envelope, search, status, sort, page, page_size, outcome_code=outcome_code)


@router.post('/reports/outcome-heatmap/rebuild', status_code=202)
async def rebuild(response: Response, outcome: Literal['CO','PO','PSO']='CO', programme: str|None=None,
                  department: str|None=None, batch: str|None=None, semester: int|None=Query(None,ge=1,le=20),
                  identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _attainment_institute(identity, db)
    response.headers['Cache-Control'] = 'no-store'
    return await service.rebuild(db, institute, outcome, programme, department, batch, semester)


@router.get('/reports/outcome-heatmap/cell')
async def cell(response: Response, report_id: str, expected_revision: int=Query(...,ge=0),
               course: str=Query(...,max_length=100), code: str=Query(...,max_length=30),
               outcome: Literal['CO','PO','PSO']='CO', programme: str|None=None, department: str|None=None,
               batch: str|None=None, semester: int|None=Query(None,ge=1,le=20),
               identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _attainment_institute(identity, db)
    envelope = await service.read(db, institute, outcome, programme, department, batch, semester, report_id, expected_revision)
    response.headers['Cache-Control'] = 'no-store'
    return service.detail(envelope, course, code)


@router.get('/reports/outcome-heatmap/{format}')
async def export(format: str, report_id: str, expected_revision: int=Query(...,ge=0),
                 outcome: Literal['CO','PO','PSO']='CO', programme: str|None=None, department: str|None=None,
                 batch: str|None=None, semester: int|None=Query(None,ge=1,le=20),
                 search: str=Query('',max_length=150), status: str='all', sort: str='course',
                 outcome_code: str|None=Query(None,max_length=30),
                 identity=Depends(get_current_identity), db=Depends(get_database)):
    if format not in ('export','pdf'):
        raise HTTPException(404, 'Unknown export format')
    institute = await _attainment_institute(identity, db)
    envelope = await service.read(db, institute, outcome, programme, department, batch, semester, report_id, expected_revision)
    public = service.view(envelope, search, status, sort, export=True, outcome_code=outcome_code)
    if not public.get('data'):
        raise HTTPException(409, 'Open a completed source report before exporting')
    if format == 'pdf':
        response = await _pdf(service.pdf_html(public), 'outcome-attainment-heatmap', {})
    else:
        response = Response(await asyncio.to_thread(service.workbook, public), media_type=XLSX,
            headers={'Content-Disposition':'attachment; filename="outcome-attainment-heatmap.xlsx"'})
    response.headers['Cache-Control'] = 'no-store'
    return response
