# ============================================================
# REPORTS ROUTER
# The Institute Admin's Reports dashboard and its detail reports. Read-only; an admin sees only their own institute.
# ============================================================

from typing import Optional

import asyncio
from datetime import datetime, timezone

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.api.deps import get_current_identity, get_current_user_and_institute
from app.db.mongodb import get_database
from app.models.user import INSTITUTE
from app.services import reports_attainment, reports_backlog
from app.services import reports_attainment_runs
from app.services import report_jobs
from app.models.institute import institute_type_of
from app.services import reports_pdf
from app.services.pdf_render import render_html_to_pdf
from app.services.reports_data_check import build_data_check
from app.services.reports_overview import BACKLOG_LABELS, build_overview, institute_name_of
from app.services import reports_result_analysis as result_analysis
from app.services.reports_result_analysis import build_workbook

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

router = APIRouter(dependencies=[Depends(get_current_identity)], tags=["reports"])


@router.get('/reports/views/{kind}')
async def saved_report_view(
    kind: str, response: Response,
    programme: Optional[str] = None, batch: Optional[str] = None,
    semester: Optional[int] = Query(None, ge=1, le=20), report_id: Optional[str] = None,
    segment: str = 'all', search: str = Query('', max_length=150),
    failed_band: str = '', gpa_band: str = '', course: str = Query('', max_length=1000),
    page: int = Query(1, ge=1), page_size: int = Query(6, ge=1, le=100),
    identity: dict = Depends(get_current_identity), db=Depends(get_database),
):
    from app.services import report_views
    report_views.require_enabled(kind)
    institute = await _attainment_institute(identity, db)
    result = await report_views.read(db, institute, kind, programme, batch, semester, report_id)
    if result['data']:
        result['data'] = await report_views.hydrate(db, institute, kind, result['data'], segment, search, failed_band, gpa_band, course, page, page_size)
    if result['data'] and kind == 'backlog-at-risk':
        report = result['data']
        shown = len(report['students']['items']) + len(report['not_cleared']['items'])
        # A cached response is still a disclosure of student names: audit first.
        await reports_backlog.record_access(db, institute, identity['user_id'], 'view', kind,
                                           report['scope'], segment, shown)
        result['data'] = report
    response.headers['Cache-Control'] = 'no-store'
    if result['data'] is None and result['state'] != 'failed':
        response.status_code = 202
        response.headers['Retry-After'] = '2'
    return result


@router.post('/reports/views/{kind}/rebuild')
async def rebuild_saved_view(
    kind: str, response: Response, programme: Optional[str] = None, batch: Optional[str] = None,
    semester: Optional[int] = Query(None, ge=1, le=20),
    identity: dict = Depends(get_current_identity), db=Depends(get_database),
):
    from app.services import report_views, report_outbox
    report_views.require_enabled(kind)
    institute = await _attainment_institute(identity, db)
    job = await report_jobs.request_build(db, institute, programme, batch, semester, report_type=kind,
                                          requested_revision=await report_outbox.revision(db, institute))
    await report_jobs.dispatch(job)
    response.status_code = 202
    response.headers['Cache-Control'] = 'no-store'
    return report_jobs.public_status(job)


@router.get('/reports/views/{kind}/{report_id}/rows/{section}')
async def saved_report_rows(
    kind: str, report_id: str, section: str, response: Response,
    programme: Optional[str] = None, batch: Optional[str] = None,
    semester: Optional[int] = Query(None, ge=1, le=20),
    page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
    identity: dict = Depends(get_current_identity), db=Depends(get_database),
):
    from app.services import report_views
    report_views.require_enabled(kind)
    institute = await _attainment_institute(identity, db)
    # Exact tenant + kind + scope + complete manifest check before any row lookup.
    saved = await report_views.read(db, institute, kind, programme, batch, semester, report_id)
    report = saved['data']
    result = await report_views.section_page(db, institute, report, section, page, page_size)
    if kind == 'backlog-at-risk':
        await reports_backlog.record_access(db, institute, identity['user_id'], 'view', kind,
                                           report['scope'], 'everyone', len(result['items']))
    response.headers['Cache-Control'] = 'no-store'
    return {**result, 'report_id': report_id, 'section': section}


async def _admin(identity: dict, db: AsyncIOMotorDatabase):
    """The calling Institute Admin's user and institute; anyone else is refused."""
    if identity.get("role") != INSTITUTE:
        raise HTTPException(status_code=403, detail="Only institute admins allowed")
    user, institute_id, error = await get_current_user_and_institute(identity, db)
    if error:
        message, code = error
        raise HTTPException(status_code=code, detail=message)
    return user, institute_id


async def _admin_institute(identity: dict, db: AsyncIOMotorDatabase) -> ObjectId:
    return (await _admin(identity, db))[1]


@router.get("/reports/overview")
async def reports_overview(
    programme: Optional[str] = Query(None),
    batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    return await build_overview(db, await _admin_institute(identity, db), programme, batch, semester)


@router.get("/reports/data-check")
async def reports_data_check(
    programme: Optional[str] = Query(None),
    batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    return await build_data_check(db, await _admin_institute(identity, db), programme, batch, semester)


@router.get("/reports/result-analysis")
async def reports_result_analysis(
    programme: Optional[str] = Query(None),
    batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    return await result_analysis.read(db, await _admin_institute(identity, db), programme, batch, semester)


@router.get("/reports/result-analysis/export")
async def reports_result_analysis_export(
    programme: Optional[str] = Query(None),
    batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    report_id: Optional[str] = None,
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    user, institute_id = await _admin(identity, db)
    report = await result_analysis.read(db, institute_id, programme, batch, semester, report_id)
    content = await asyncio.to_thread(build_workbook, report, report["stamp"].get("institute") or "-",
                                      user.get("fullName") or "-")
    name = f"result-analysis-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.xlsx"
    return Response(content=content, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---- Backlog and At-risk: this report names students, so every view and export is written to the access log -----------

@router.get("/reports/backlog-at-risk")
async def reports_backlog_at_risk(
    programme: Optional[str] = Query(None),
    batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    segment: str = Query("all"),
    search: str = "", failed_band: str = "", gpa_band: str = "", course: str = "",
    page: int = 1, page_size: int = reports_backlog.LIST_LIMIT,
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    _, institute_id = await _admin(identity, db)
    if not 1 <= page_size <= reports_backlog.LIST_LIMIT or len(search) > 150 or len(course) > 1000:
        raise HTTPException(status_code=400, detail="Invalid list options")
    report = await reports_backlog.build_backlog(db, institute_id, programme, batch, semester, segment,
        limit=page_size, search=search, failed_band=failed_band, gpa_band=gpa_band, course=course, page=page)
    shown = len(report["students"]["items"]) + len(report["not_cleared"]["items"])
    await reports_backlog.record_access(db, institute_id, identity["user_id"], "view", "backlog-at-risk",
                                        report["scope"], segment, shown)
    return report


@router.get("/reports/backlog-at-risk/export")
async def reports_backlog_at_risk_export(
    programme: Optional[str] = Query(None),
    batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    segment: str = Query("all"),
    search: str = "", failed_band: str = "", gpa_band: str = "", course: str = "",
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    user, institute_id = await _admin(identity, db)
    report = await reports_backlog.build_backlog(db, institute_id, programme, batch, semester, segment,
        limit=reports_backlog.EXPORT_LIMIT, search=search, failed_band=failed_band, gpa_band=gpa_band, course=course)
    if report["students"]["truncated"]:
        raise HTTPException(status_code=400, detail="Export exceeds 5000 students. Narrow the report filters.")
    shown = len(report["students"]["items"]) + len(report["not_cleared"]["items"])
    await reports_backlog.record_access(db, institute_id, identity["user_id"], "export", "backlog-at-risk",
                                        report["scope"], segment, shown)
    institute = institute_name_of(await db["instituteDetails"].find_one({"_id": institute_id}))
    content = reports_backlog.build_workbook(report, institute or "-", user.get("fullName") or "-")
    name = f"backlog-at-risk-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.xlsx"
    return Response(content=content, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"'})


class ReportSettings(BaseModel):
    backlog_label: str


@router.put("/reports/settings")
async def reports_settings(
    body: ReportSettings,
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    """What this institute calls a failed subject carried forward. Only the listed words are accepted."""
    _, institute_id = await _admin(identity, db)
    if body.backlog_label not in BACKLOG_LABELS:
        raise HTTPException(status_code=400, detail="Unknown label")
    await db["instituteDetails"].update_one({"_id": institute_id}, {"$set": {"reports_backlog_label": body.backlog_label}})
    return {"backlog_label": body.backlog_label}


# ---- CO / PO Attainment: aggregates only, no student is named --------------------------------------------------------------

async def _attainment_institute(identity, db):
    institute_id = await _admin_institute(identity, db)
    institute = await db["instituteDetails"].find_one({"_id": institute_id})
    if not institute or institute_type_of(institute) != "college":
        raise HTTPException(403, "Reports are available for colleges only")
    return institute_id


@router.get("/reports/attainment/stream")
async def reports_attainment_stream(
    programme: Optional[str] = Query(None), batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20), refresh: bool = False,
    identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database),
):
    institute_id = await _attainment_institute(identity, db)
    return StreamingResponse(reports_attainment_runs.stream_report(db, institute_id, programme, batch, semester, refresh),
        media_type="text/event-stream", headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"})


@router.post('/reports/attainment/rebuild', status_code=202)
async def reports_attainment_rebuild(
    programme: Optional[str] = Query(None), batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database),
):
    institute_id = await _attainment_institute(identity, db)
    job = await report_jobs.request_build(db, institute_id, programme, batch, semester)
    await report_jobs.dispatch(job)
    return report_jobs.public_status(job)


@router.get('/reports/attainment/build/{job_id}')
async def reports_attainment_build_status(
    job_id: str, identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    institute_id = await _attainment_institute(identity, db)
    return report_jobs.public_status(await report_jobs.get_build(db, institute_id, job_id))


@router.get('/reports/attainment/freshness')
async def reports_attainment_freshness(
    programme: Optional[str] = Query(None), batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database),
):
    from app.services import report_outbox, report_store
    institute_id = await _attainment_institute(identity, db)
    key = reports_attainment_runs.scope_key(institute_id, programme, batch, semester)
    job = await report_jobs.active_build(db, institute_id, key)
    return {'source_revision': await report_outbox.revision(db, institute_id),
            'report_id': await report_store.latest_id(db, institute_id, key),
            'updating': bool(job)}

@router.get("/reports/attainment")
async def reports_attainment_summary(
    programme: Optional[str] = Query(None),
    batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    return await reports_attainment.build_attainment(db, await _admin_institute(identity, db), programme, batch, semester)


@router.get("/reports/attainment/export")
async def reports_attainment_export(
    programme: Optional[str] = Query(None),
    batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    report_id: Optional[str] = None,
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    user, institute_id = await _admin(identity, db)
    await _attainment_institute(identity, db)
    report = (await reports_attainment_runs.saved_report(db, institute_id, report_id, programme, batch, semester) if report_id
        else await reports_attainment.build_attainment(db, institute_id, programme, batch, semester))
    content = await asyncio.to_thread(reports_attainment.build_workbook, report, report["stamp"].get("institute") or "-", user.get("fullName") or "-")
    name = f"co-po-attainment-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.xlsx"
    return Response(content=content, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---- PDF versions of the aggregate reports (counts, averages and percentages only; no student is named) ---------------------

async def _pdf(html: str, filename: str, report: dict) -> Response:
    try:
        content = await asyncio.to_thread(render_html_to_pdf, html, reports_pdf.footer_for(report))
    except Exception as exc:                                       # Chromium missing, or the render failed
        raise HTTPException(status_code=503, detail="The PDF could not be created") from exc
    name = f"{filename}-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.pdf"
    return Response(content=content, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/reports/result-analysis/pdf")
async def reports_result_analysis_pdf(
    programme: Optional[str] = Query(None),
    batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    report_id: Optional[str] = None,
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    user, institute_id = await _admin(identity, db)
    report = await result_analysis.read(db, institute_id, programme, batch, semester, report_id)
    name = user.get("fullName") or "-"
    return await _pdf(reports_pdf.result_analysis_html(report, name, name), "result-analysis", report)


@router.get("/reports/data-check/pdf")
async def reports_data_check_pdf(
    programme: Optional[str] = Query(None),
    batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    user, institute_id = await _admin(identity, db)
    report = await build_data_check(db, institute_id, programme, batch, semester)
    name = user.get("fullName") or "-"
    return await _pdf(reports_pdf.data_check_html(report, name, name), "data-check", report)


@router.get("/reports/attainment/pdf")
async def reports_attainment_pdf(
    programme: Optional[str] = Query(None),
    batch: Optional[str] = Query(None),
    semester: Optional[int] = Query(None, ge=1, le=20),
    report_id: Optional[str] = None,
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    user, institute_id = await _admin(identity, db)
    await _attainment_institute(identity, db)
    report = (await reports_attainment_runs.saved_report(db, institute_id, report_id, programme, batch, semester) if report_id
        else await reports_attainment.build_attainment(db, institute_id, programme, batch, semester))
    name = user.get("fullName") or "-"
    return await _pdf(reports_pdf.attainment_html(report, name, name), "co-po-attainment", report)
