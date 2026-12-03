"""Institute-owned course catalogue, including courses that have no exam results."""
import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _admin_institute, _pdf, XLSX
from app.db.mongodb import get_database
from app.services import report_co_register as register

router = APIRouter(tags=['reports'], dependencies=[Depends(get_current_identity)])


@router.get('/reports/course-outcome-register')
async def course_outcome_register(response: Response, programme: Optional[str] = None, department: Optional[str] = None,
        batch: Optional[str] = None, semester: Optional[int] = Query(None, ge=1, le=20),
        search: str = Query('', max_length=150), status: str = 'all', page: int = Query(1, ge=1),
        page_size: int = Query(25, ge=1, le=100), identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _admin_institute(identity, db)
    response.headers['Cache-Control'] = 'no-store'
    return await register.build(db, institute, programme, department, batch, semester, search, status, page, page_size)


@router.get('/reports/course-outcome-register/{format}')
async def export_register(format: str, programme: Optional[str] = None, department: Optional[str] = None,
        batch: Optional[str] = None, semester: Optional[int] = Query(None, ge=1, le=20),
        search: str = Query('', max_length=150), status: str = 'all',
        identity=Depends(get_current_identity), db=Depends(get_database)):
    from fastapi import HTTPException
    if format not in ('export', 'pdf'):
        raise HTTPException(404, 'Unknown export format')
    institute = await _admin_institute(identity, db)
    report = await register.build(db, institute, programme, department, batch, semester, search, status, export=True)
    if format == 'pdf':
        if sum(max(1, c['co_count']) for c in report['courses']['items']) > 1000:
            raise HTTPException(400, 'Choose a smaller scope for PDF, or download Excel')
        response = await _pdf(register.pdf_html(report), 'course-outcome-register', {})
    else:
        content = await asyncio.to_thread(register.workbook, report)
        response = Response(content, media_type=XLSX,
            headers={'Content-Disposition': 'attachment; filename="course-outcome-register.xlsx"'})
    response.headers['Cache-Control'] = 'no-store'
    return response
