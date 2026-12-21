import asyncio
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _admin_institute, _pdf, XLSX
from app.db.mongodb import get_database
from app.services import report_course_po as report

router = APIRouter(tags=['reports'], dependencies=[Depends(get_current_identity)])


@router.get('/reports/course-po-matrix')
async def course_po_matrix(response: Response, programme: Optional[str] = None, department: Optional[str] = None,
        batch: Optional[str] = None, semester: Optional[int] = Query(None, ge=1, le=20), search: str = Query('', max_length=150),
        status: str = 'all', course: Optional[str] = None, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
        family: Literal['PO', 'PSO'] = 'PO', identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _admin_institute(identity, db)
    response.headers['Cache-Control'] = 'no-store'
    return await report.build(db, institute, programme, department, batch, semester, search, status, page, page_size, course=course,
                              family=family)


@router.get('/reports/course-po-matrix/{format}')
async def export_matrix(format: str, programme: Optional[str] = None, department: Optional[str] = None,
        batch: Optional[str] = None, semester: Optional[int] = Query(None, ge=1, le=20), search: str = Query('', max_length=150),
        status: str = 'all', course: Optional[str] = None, family: Literal['PO', 'PSO'] = 'PO',
        identity=Depends(get_current_identity), db=Depends(get_database)):
    if format not in ('export', 'pdf'):
        raise HTTPException(404, 'Unknown export format')
    institute = await _admin_institute(identity, db)
    data = await report.build(db, institute, programme, department, batch, semester, search, status, export=True, course=course,
                              family=family)
    if format == 'pdf':
        if data['courses']['total'] > 300 or any(len(g['columns']) > 18 for g in data['groups']):
            raise HTTPException(400, 'Choose a smaller scope for PDF, or download Excel')
        response = await _pdf(report.pdf_html(data), 'course-po-matrix', {})
    else:
        response = Response(await asyncio.to_thread(report.workbook, data), media_type=XLSX,
                            headers={'Content-Disposition': 'attachment; filename="course-po-matrix.xlsx"'})
    response.headers['Cache-Control'] = 'no-store'
    return response
