import asyncio
import json
import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from app.core.report_compression import ReportGZipMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from app.core.diagnostics import configure_logging, event, install_route_diagnostics, stage
from app.core.diagnostic_details import resource_monitor, resources
from app.core.workflow_diagnostics import dependency_monitor
configure_logging()

from app.api.routers import (
    ai_tutor,
    answers,
    auth,
    bulk_update,
    client_diagnostics,
    contact,
    course_material,
    evaluation,
    exams,
    faculty_materials,
    grading,
    institute_hierarchy,
    marks_import,
    mock_tests,
    mycareerguru_auth,
    profile,
    question_paper,
    relative_grading,
    reports_by_view,
    reports_overview,
    reports_co_register,
    reports_po_register,
    reports_course_po,
    reports_credit_distribution,
    reports_curriculum_structure,
    reports_consolidated_co,
    student_projects,
    graduation_success,
    semester_comparison,
    outcome_heatmap,
    outcome_trends,
    question_paper_quality,
    academic_performance_index,
    reports_direct_po,
    reports_pso_attainment,
    reports_indirect_po,
    reports_final_po,
    reports_faculty_performance,
    reports_faculty_load,
    reports_course_pass,
    reports_exports,
    reports_packs,
    reports_email,
    roadmap,
    roles,
    school_grading,
    self_learner_analytics,
    self_learner_course_material,
    student_subjects,
    student_dashboard,
    student_results,
    subject_results,
    transcripts,
)
from app.core.config import settings
from app.core.observability import RequestTimingMiddleware, install_slow_query_logging
from app.core.queue import close_queue, connect_to_queue
from app.core.rate_limit import GlobalRateLimitMiddleware
from app.core.redis_client import close_redis_connection, connect_to_redis
from app.db.indexes import ensure_indexes
from app.db.mongodb import close_mongo_connection, connect_to_mongo, get_database, ping_mongo
from app.services.ai_usage import ensure_ai_usage_indexes
from app.services.ai_usage_rollups import usage_reconciliation_loop
from app.services.report_store import ensure_indexes as ensure_report_store_indexes
from app.services.report_jobs import ensure_indexes as ensure_report_job_indexes
from app.services.report_outbox import ensure_indexes as ensure_report_outbox_indexes

logging.getLogger("pymongo").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    event('application.starting', resources=resources.sample())
    # uvicorn forces WindowsSelectorEventLoopPolicy on Windows (its default
    # asyncio loop backend, since uvloop isn't available there), which has no
    # subprocess transport — any code that spawns a subprocess raises
    # NotImplementedError. Playwright (used for PDF rendering) needs one to
    # launch its browser. Overriding the policy back to Proactor here — after
    # uvicorn's own startup has already set Selector and started its main
    # loop — doesn't touch that already-running loop, but does mean any NEW
    # loop created later (which is exactly what Playwright's sync API spins
    # up internally, per-call, in its own thread) picks up Proactor instead.
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    # Blocking SDK calls (Gemini/Claude/Playwright/requests) go through
    # asyncio.to_thread; the default executor is only cpu+4 threads, which
    # serialises them under any concurrency. Size it explicitly.
    from concurrent.futures import ThreadPoolExecutor

    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=settings.THREAD_POOL_WORKERS, thread_name_prefix="blk")
    )

    # Must register the command listener BEFORE the Mongo client is created.
    with stage('application.startup_dependencies'):
        install_slow_query_logging()
        connect_to_mongo()
        await ping_mongo()
        await ensure_ai_usage_indexes(get_database())
        await ensure_indexes(get_database())
        await ensure_report_store_indexes(get_database())
        await ensure_report_job_indexes(get_database())
        await ensure_report_outbox_indexes(get_database())
        await student_projects.service.ensure_indexes(get_database())
        await outcome_trends.service.ensure_indexes(get_database())
        connect_to_redis()
        await connect_to_queue()
    usage_reconciler = asyncio.create_task(usage_reconciliation_loop(get_database()))
    resource_task = asyncio.create_task(resource_monitor())
    dependency_task = asyncio.create_task(dependency_monitor())
    event("application.ready", queue_mode=settings.QUEUE_MODE)
    try:
        yield
    finally:
        dependency_task.cancel()
        try:
            await dependency_task
        except asyncio.CancelledError:
            pass
        except Exception:
            event('dependency.monitor_stopped',error_type='MonitorFailure')
        resource_task.cancel()
        try:
            await resource_task
        except asyncio.CancelledError:
            pass
        usage_reconciler.cancel()
        try:
            await usage_reconciler
        except asyncio.CancelledError:
            pass
    await close_queue()
    await close_redis_connection()
    close_mongo_connection()
    event("application.stopped")


app = FastAPI(title="LMS Evaluation API", lifespan=lifespan)

# Compress large JSON responses (CO/PO matrices, transcript lists,
# filter-data, result exports). Registered innermost so it compresses the
# final body after every other middleware has run.
app.add_middleware(ReportGZipMiddleware, minimum_size=1024)

# Registered before CORSMiddleware so CORS ends up as the outer layer (FastAPI
# wraps middleware in reverse registration order) — otherwise a 429 response
# short-circuited by GlobalRateLimitMiddleware would go out with no CORS
# headers, and the browser would block it before the frontend ever saw it.
app.add_middleware(GlobalRateLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID", "X-Response-Time-ms"],
)

# Registered last => outermost => measures total wall-clock per request,
# including every other middleware. Adds an X-Response-Time-ms header.
app.add_middleware(RequestTimingMiddleware)


# FastAPI's HTTPException(detail=...) natively produces {"detail": ...}, but
# the Flask backend (and most of the frontend's error-reading code, e.g.
# `err?.response?.data?.error`) expects {"error": ...}. Rather than touching
# every one of the ~340 raise HTTPException(...) call sites across the
# routers, add both keys here in one place so existing frontend error
# handling keeps showing the real backend message instead of falling back
# to generic hardcoded text. Endpoints that already build their own
# JSONResponse with an "error" key (e.g. ai_tutor.py) bypass this handler
# entirely and are unaffected.
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    if isinstance(exc.detail, dict):
        body = dict(exc.detail)
        # Preserve the real payload even when it uses none of the recognized
        # keys, instead of discarding it behind a hardcoded generic message.
        body.setdefault(
            "error",
            body.get("error") or body.get("detail") or body.get("message") or json.dumps(exc.detail),
        )
        body.setdefault("detail", exc.detail)
    else:
        body = {"detail": exc.detail, "error": exc.detail}

    event("api.rejected", status=exc.status_code, error_type="HTTPException")
    return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers)

# All routers are mounted at root (no /api prefix) to match the Flask
# backend's URL layout, so the existing Next.js frontend could point at
# this backend later without changes.
app.include_router(auth.router)
app.include_router(roles.router)
app.include_router(profile.router)
app.include_router(contact.router)
app.include_router(institute_hierarchy.router)
app.include_router(exams.router)
app.include_router(evaluation.router)
app.include_router(answers.router)
app.include_router(ai_tutor.router)
app.include_router(question_paper.router)
app.include_router(grading.router)
app.include_router(marks_import.router)
app.include_router(mock_tests.router)
app.include_router(mycareerguru_auth.router)
app.include_router(relative_grading.router)
app.include_router(school_grading.router)
app.include_router(bulk_update.router)
app.include_router(roadmap.router)
app.include_router(self_learner_analytics.router)
app.include_router(subject_results.router)
app.include_router(faculty_materials.router)
app.include_router(course_material.router)
app.include_router(self_learner_course_material.router)
app.include_router(student_subjects.router)
app.include_router(student_dashboard.router)
app.include_router(student_results.router)
app.include_router(reports_overview.router)
app.include_router(reports_co_register.router)
app.include_router(reports_po_register.router)
app.include_router(reports_course_po.router)
app.include_router(reports_credit_distribution.router)
app.include_router(reports_curriculum_structure.router)
app.include_router(reports_consolidated_co.router)
app.include_router(student_projects.router)
app.include_router(graduation_success.router)
app.include_router(semester_comparison.router)
app.include_router(outcome_heatmap.router)
app.include_router(outcome_trends.router)
app.include_router(question_paper_quality.router)
app.include_router(academic_performance_index.router)
app.include_router(reports_direct_po.router)
app.include_router(reports_pso_attainment.router)
app.include_router(reports_indirect_po.router)
app.include_router(reports_final_po.router)
app.include_router(reports_faculty_performance.router)
app.include_router(reports_faculty_load.router)
app.include_router(reports_course_pass.router)
app.include_router(reports_exports.router)
app.include_router(reports_packs.router)
app.include_router(reports_email.router)
app.include_router(reports_packs.public_router)
app.include_router(reports_by_view.router)
app.include_router(transcripts.router)
app.include_router(client_diagnostics.router)


@app.get("/")
async def index():
    return "Server is running - Claude-Generated Transcripts + Choice-Based Marking"


@app.get("/health")
async def health():
    try:
        db = get_database()
        await db.command("ping")
        database_status = "connected"
    except Exception:
        database_status = "disconnected"

    return {
        "status": "healthy",
        "database": database_status,
        "imagekit": "configured" if settings.IMAGEKIT_PUBLIC_KEY and settings.IMAGEKIT_PRIVATE_KEY else "not configured",
        "ai_models": {"gemini": "gemini-2.5-flash", "claude": "claude-sonnet-4-6"},
        "collections": {
            "newsaved": "newsavedDocs",
            "answer": "answerDetails",
            "evaluation": "evaluationDetails",
        },
    }


@app.exception_handler(RequestValidationError)
async def diagnostic_validation_error(request, exc):
    event("api.validation_failed", status=422,
          reason_code='REQUEST_SCHEMA_INVALID',
          errors=[{"location":list(e["loc"]), "type":e["type"]} for e in exc.errors()])
    return await request_validation_exception_handler(request, exc)

@app.exception_handler(Exception)
async def diagnostic_unhandled_error(request: Request, exc: Exception):
    # Preserve Starlette's default safe 500 text while exposing its trace ID.
    request_id = getattr(request.state, 'diagnostic_request_id', '')
    return PlainTextResponse('Internal Server Error', status_code=500,
                             headers={'X-Request-ID': request_id})


install_route_diagnostics(app)
