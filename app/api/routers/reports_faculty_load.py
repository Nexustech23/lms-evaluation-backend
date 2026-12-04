import asyncio
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _admin_institute, _pdf, XLSX
from app.db.mongodb import get_database
from app.services import report_faculty_load as report

router = APIRouter(tags=['reports'], dependencies=[Depends(get_current_identity)])


@router.get('/reports/faculty-teaching-load')
async def faculty_load(response: Response, programme: Optional[str] = None, department: Optional[str] = None,
        batch: Optional[str] = None, semester: Optional[int] = Query(None, ge=1, le=20), faculty: Optional[str] = None,
        search: str = Query('', max_length=150), status: str = 'all', session: str = 'all', page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
        identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _admin_institute(identity, db)
    response.headers['Cache-Control'] = 'no-store'
    return await report.build(db, institute, programme, department, batch, semester, faculty, search, status, page, page_size, session=session)


@router.get('/reports/faculty-teaching-load/{format}')
async def export_load(format: str, programme: Optional[str] = None, department: Optional[str] = None,
        batch: Optional[str] = None, semester: Optional[int] = Query(None, ge=1, le=20), faculty: Optional[str] = None,
        search: str = Query('', max_length=150), status: str = 'all', session: str = 'all', lang: str = 'en', identity=Depends(get_current_identity), db=Depends(get_database)):
    if format not in ('export', 'pdf'):
        raise HTTPException(404, 'Unknown export format')
    institute = await _admin_institute(identity, db)
    data = await report.build(db, institute, programme, department, batch, semester, faculty, search, status, export=True, session=session)
    if format == 'pdf':
        if data['courses']['total'] + len(data['matching_faculty']) > 1000:
            raise HTTPException(400, 'Choose a smaller scope for PDF, or download Excel')
        response = await _pdf(report.pdf_html(data, lang), 'faculty-teaching-load', {})
    else:
        response = Response(await asyncio.to_thread(report.workbook, data), media_type=XLSX,
                            headers={'Content-Disposition': 'attachment; filename="faculty-teaching-load.xlsx"'})
    response.headers['Cache-Control'] = 'no-store'
    return response
