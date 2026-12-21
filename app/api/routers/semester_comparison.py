import asyncio
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.api.deps import get_current_identity
from app.db.mongodb import get_database
from app.api.routers.reports_overview import _attainment_institute, _pdf, XLSX
from app.services import semester_comparison as service
from app.services.reports_backlog import record_access

router = APIRouter(tags=['semester-comparison'], dependencies=[Depends(get_current_identity)])


@router.get('/reports/semester-comparison')
async def report(response: Response, programme: str | None = None, department: str | None = None,
                 batch: str | None = None, start: int | None = Query(None, ge=1, le=20),
                 end: int | None = Query(None, ge=1, le=20), basis: str = 'all', refresh: bool = False,
                 identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _attainment_institute(identity, db)
    saved = await service.read(db, institute, programme, department, batch, refresh=refresh)
    response.headers['Cache-Control'] = 'no-store'
    return service.view(saved, start, end, basis)


@router.get('/reports/semester-comparison/students')
async def students(response: Response, report_id: str, batch: str, semester: int = Query(..., ge=1, le=20),
                   programme: str | None = None, department: str | None = None,
                   search: str = Query('', max_length=150), status: str = 'all', page: int = Query(1, ge=1),
                   page_size: int = Query(10, ge=1, le=50), identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _attainment_institute(identity, db)
    saved = await service.read(db, institute, programme, department, batch, report_id)
    data = service.students(saved, semester, search, status, page, page_size)
    await record_access(db, institute, identity['user_id'], 'view', service.KIND,
        {**saved['scope'], 'report_id': report_id, 'semester': semester}, 'student results', len(data['items']))
    response.headers['Cache-Control'] = 'no-store'
    return data


@router.get('/reports/semester-comparison/student/{student_id}')
async def student(student_id: str, response: Response, report_id: str, batch: str,
                  programme: str | None = None, department: str | None = None,
                  identity=Depends(get_current_identity), db=Depends(get_database)):
    institute = await _attainment_institute(identity, db)
    saved = await service.read(db, institute, programme, department, batch, report_id)
    data = next((s for s in saved['_students'] if s['id'] == student_id), None)
    if not data:
        raise HTTPException(404, 'Student not found in this batch snapshot')
    await record_access(db, institute, identity['user_id'], 'view', service.KIND,
        {**saved['scope'], 'report_id': report_id}, 'student semester history', 1)
    response.headers['Cache-Control'] = 'no-store'
    return data


@router.get('/reports/semester-comparison/{format}')
async def export(format: str, report_id: str, batch: str, programme: str | None = None,
                 department: str | None = None, start: int | None = Query(None, ge=1, le=20),
                 end: int | None = Query(None, ge=1, le=20), basis: str = 'all', named: bool = False,
                 identity=Depends(get_current_identity), db=Depends(get_database)):
    if format not in ('export', 'pdf') or named and format != 'export':
        raise HTTPException(400, 'Named evidence is available in Excel only')
    institute = await _attainment_institute(identity, db)
    saved = await service.read(db, institute, programme, department, batch, report_id)
    service.selection(saved, start, end, basis)
    if named:
        await record_access(db, institute, identity['user_id'], 'export', service.KIND,
            {**saved['scope'], 'report_id': report_id}, 'named Excel evidence', len(saved['_students']))
    if format == 'pdf':
        response = await _pdf(service.pdf_html(saved, start, end, basis), 'semester-comparison', {})
    else:
        response = Response(await asyncio.to_thread(service.workbook, saved, start, end, basis, named),
            media_type=XLSX, headers={'Content-Disposition': 'attachment; filename="semester-comparison.xlsx"'})
    response.headers['Cache-Control'] = 'no-store'
    return response
