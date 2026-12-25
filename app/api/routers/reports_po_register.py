import asyncio
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _admin_institute, _pdf, XLSX
from app.db.mongodb import get_database
from app.services import report_po_register as register

router = APIRouter(tags=['reports'], dependencies=[Depends(get_current_identity)])


@router.get('/reports/programme-outcome-register')
async def programme_outcome_register(response: Response, programme: Optional[str] = None, department: Optional[str] = None,
        kind: str = 'all', search: str = Query('', max_length=150), status: str = 'all',
        page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
        identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _admin_institute(identity, db)
    response.headers['Cache-Control'] = 'no-store'
    return await register.build(db, institute, programme, department, kind, search, status, page, page_size)


@router.get('/reports/programme-outcome-register/{format}')
async def export_register(format: str, programme: Optional[str] = None, department: Optional[str] = None,
        kind: str = 'all', search: str = Query('', max_length=150), status: str = 'all',
        identity=Depends(get_current_identity), db=Depends(get_database)):
    if format not in ('export', 'pdf'):
        raise HTTPException(404, 'Unknown export format')
    institute = await _admin_institute(identity, db)
    report = await register.build(db, institute, programme, department, kind, search, status, export=True)
    if format == 'pdf':
        if sum(1 for _ in register.export_rows(report)) > 1000:
            raise HTTPException(400, 'Choose a smaller scope for PDF, or download Excel')
        response = await _pdf(register.pdf_html(report), 'programme-outcome-register', {})
    else:
        response = Response(await asyncio.to_thread(register.workbook, report), media_type=XLSX,
            headers={'Content-Disposition': 'attachment; filename="programme-outcome-register.xlsx"'})
    response.headers['Cache-Control'] = 'no-store'
    return response
