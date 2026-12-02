"""Authenticated snapshot export requests, status and private downloads."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _admin, _attainment_institute
from app.db.mongodb import get_database
from app.services import report_exports, reports_backlog

router = APIRouter(dependencies=[Depends(get_current_identity)], tags=['reports'])


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['attainment', 'result-analysis', 'data-check', 'scorecard', 'backlog-at-risk']
    report_id: str = Field(min_length=32, max_length=32, pattern=r'^[0-9a-f]{32}$')
    format: Literal['xlsx', 'pdf']
    programme: Optional[str] = Field(None, max_length=64)
    batch: Optional[str] = Field(None, max_length=64)
    semester: Optional[int] = Field(None, ge=1, le=20)
    segment: str = Field('all', max_length=16)
    search: str = Field('', max_length=150)
    failed_band: str = Field('', max_length=16)
    gpa_band: str = Field('', max_length=16)
    course: str = Field('', max_length=1000)
    retry: bool = False


@router.post('/reports/exports')
async def request_export(body: ExportRequest, response: Response,
                         identity=Depends(get_current_identity), db=Depends(get_database)):
    report_exports.require_enabled()
    user, institute = await _admin(identity, db)
    await _attainment_institute(identity, db)
    options = {key: getattr(body, key) for key in ('segment', 'search', 'failed_band', 'gpa_band', 'course')}
    job = await report_exports.request(db, institute, identity['user_id'], user.get('fullName') or '-',
        body.kind, body.report_id, body.format, body.programme, body.batch, body.semester, options, body.retry)
    response.headers['Cache-Control'] = 'no-store'
    response.status_code = 200 if job['state'] == 'complete' else 202
    return report_exports.public_status(job)


@router.get('/reports/exports/{export_id}')
async def export_status(export_id: str, response: Response,
                        identity=Depends(get_current_identity), db=Depends(get_database)):
    report_exports.require_enabled()
    institute = await _attainment_institute(identity, db)
    job = await report_exports.authorized(db, institute, identity['user_id'], export_id)
    response.headers['Cache-Control'] = 'no-store'
    return report_exports.public_status(job)


@router.get('/reports/exports/{export_id}/download')
async def download_export(export_id: str, identity=Depends(get_current_identity), db=Depends(get_database)):
    report_exports.require_enabled()
    institute = await _attainment_institute(identity, db)
    job = await report_exports.authorized(db, institute, identity['user_id'], export_id)
    body = await report_exports.content(db, job)
    if job['kind'] == 'backlog-at-risk':
        # A reused file is still a new disclosure; audit every download, not just
        # the first render. Failure prevents any file bytes reaching the caller.
        await reports_backlog.record_access(db, institute, identity['user_id'], 'export', job['kind'],
                                            {**job['report_scope'], 'report_id': job['report_id'], 'export_id': job['_id']},
                                            job['options']['segment'], job['rows'])
    return Response(content=body, media_type=report_exports.XLSX if job['format'] == 'xlsx' else 'application/pdf',
        headers={'Cache-Control': 'no-store', 'Content-Disposition': f'attachment; filename="{job["filename"]}"',
                 'ETag': f'"{job["sha256"]}"', 'X-Report-Id': job['report_id'],
                 'X-Content-Type-Options': 'nosniff'})
