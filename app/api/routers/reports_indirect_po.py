"""Tenant-bound, immutable survey report views and exports."""
import asyncio
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _attainment_institute, _pdf, XLSX
from app.db.mongodb import get_database
from app.services import report_indirect_po as report

router = APIRouter(tags=['reports'], dependencies=[Depends(get_current_identity)])


@router.get('/reports/indirect-po')
async def overview(response: Response, programme: Optional[str] = None, batch: Optional[str] = None,
        semester: Optional[int] = Query(None, ge=1, le=20), report_id: Optional[str] = None,
        period: Optional[str] = Query(None, max_length=100), category: Optional[str] = Query(None, max_length=100),
        survey: Optional[str] = None, search: str = Query('', max_length=150), page: int = Query(1, ge=1),
        identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _attainment_institute(identity, db)
    result = await report.read(db, institute, programme, batch, semester, report_id)
    if result['data']: result['data'] = report.view(result['data'], period, category, survey, search, page)
    response.headers['Cache-Control'] = 'no-store'
    if not result['data'] and result['state'] != 'failed':
        response.status_code = 202; response.headers['Retry-After'] = '2'
    return result


@router.post('/reports/indirect-po/rebuild')
async def rebuild(response: Response, programme: Optional[str] = None, batch: Optional[str] = None,
        semester: Optional[int] = Query(None, ge=1, le=20),
        identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _attainment_institute(identity, db)
    result = await report.read(db, institute, programme, batch, semester, rebuild=True)
    result['data'] = None; response.status_code = 202; response.headers['Cache-Control'] = 'no-store'
    return result


@router.get('/reports/indirect-po/{format}')
async def export(format: str, report_id: str, programme: Optional[str] = None, batch: Optional[str] = None,
        semester: Optional[int] = Query(None, ge=1, le=20), period: Optional[str] = Query(None, max_length=100),
        category: Optional[str] = Query(None, max_length=100), survey: Optional[str] = None,
        search: str = Query('', max_length=150), identity=Depends(get_current_identity), db=Depends(get_database)):
    if format not in ('export', 'pdf'): raise HTTPException(404, 'Unknown export format')
    institute = await _attainment_institute(identity, db)
    saved = (await report.read(db, institute, programme, batch, semester, report_id))['data']
    data = report.view(saved, period, category, survey, search, export=True)
    if format == 'pdf':
        if sum(len(r['questions']) for r in data['surveys']['items']) > 2000:
            raise HTTPException(400, 'Select a survey or smaller scope for PDF, or download Excel')
        response = await _pdf(report.pdf_html(data), 'indirect-po-attainment', {})
    else:
        response = Response(await asyncio.to_thread(report.workbook, data), media_type=XLSX,
                            headers={'Content-Disposition': 'attachment; filename="indirect-po-attainment.xlsx"'})
    response.headers['Cache-Control'] = 'no-store'
    return response
