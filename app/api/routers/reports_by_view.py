# ============================================================
# OBE "BY VIEW" ATTAINMENT REPORTS ROUTER
# Institute Admin only, scoped to the caller's own institute, rate limited per user.
# The attainment settings, the cascading filters, section assignment, the six report views (JSON) and their CSV / PDF exports.
# Every view and export is written to the access log (they can name students, and fail closed if the log cannot be written).
# ============================================================

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel

from app.api.deps import get_current_identity
from app.api.routers.reports_overview import _admin, _admin_institute, _pdf
from app.core.rate_limit import reports_by_view_rate_limit
from app.db.mongodb import get_database
from app.services import obe_exports, obe_scope, obe_views
from app.services.obe_settings import FIELD, resolve_weights, validate_weights
from app.services.reports_backlog import record_access

router = APIRouter(
    prefix="/reports/by-view", tags=["reports-by-view"],
    dependencies=[Depends(get_current_identity), Depends(reports_by_view_rate_limit)],
)


class AttainmentSettings(BaseModel):
    direct_weight: float
    indirect_weight: float
    programme: Optional[str] = None            # set: save as that programme's override; omitted: the institute default


async def _programme(db: AsyncIOMotorDatabase, institute_id: ObjectId, programme: Optional[str]):
    """The programme document, only if it belongs to this institute."""
    if not programme:
        return None
    if not ObjectId.is_valid(programme):
        raise HTTPException(status_code=400, detail="Invalid programme")
    doc = await db["programmeDetails"].find_one({"_id": ObjectId(programme), "institute_id": institute_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Programme not found")
    return doc


async def _settings_view(db: AsyncIOMotorDatabase, institute_id: ObjectId, programme: Optional[dict]):
    institute = await db["instituteDetails"].find_one({"_id": institute_id})
    if not institute:
        raise HTTPException(status_code=400, detail="Institute profile not found")
    return {
        "institute": resolve_weights(institute),
        "programme": resolve_weights(institute, programme) if programme else None,
    }


@router.get("/settings")
async def get_settings(
    programme: Optional[str] = Query(None),
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    """The weights in force for the institute and, when `programme` is given, for that programme."""
    institute_id = await _admin_institute(identity, db)
    return await _settings_view(db, institute_id, await _programme(db, institute_id, programme))


@router.put("/settings")
async def put_settings(
    body: AttainmentSettings,
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    """Save the Direct / Indirect weights for the institute, or for one programme when `programme` is given."""
    institute_id = await _admin_institute(identity, db)
    try:
        weights = validate_weights(body.direct_weight, body.indirect_weight)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    programme = await _programme(db, institute_id, body.programme)
    target = db["programmeDetails"] if programme else db["instituteDetails"]
    await target.update_one({"_id": programme["_id"] if programme else institute_id}, {"$set": {FIELD: weights}})
    return await _settings_view(db, institute_id, await _programme(db, institute_id, body.programme))


@router.delete("/settings")
async def reset_programme_settings(
    programme: str = Query(...),
    identity: dict = Depends(get_current_identity),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    """Remove a programme's override so it follows the institute weights again."""
    institute_id = await _admin_institute(identity, db)
    doc = await _programme(db, institute_id, programme)
    await db["programmeDetails"].update_one({"_id": doc["_id"]}, {"$unset": {FIELD: ""}})
    return await _settings_view(db, institute_id, await _programme(db, institute_id, programme))


# ---- cascading filters and section assignment ---------------------------------------------------------------------------------

async def _institute(identity: dict, db: AsyncIOMotorDatabase) -> Dict[str, Any]:
    return await obe_scope.college_institute(db, await _admin_institute(identity, db))


@router.get("/filters")
async def get_filters(identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database)):
    """Programmes, batches and courses (with their sections) that actually have something to report on."""
    return await obe_scope.build_filters(db, (await _institute(identity, db))["_id"])


class SectionAssignment(BaseModel):
    enrollment_no: str
    section: Optional[str] = None              # blank or omitted clears the section


class SectionAssignments(BaseModel):
    course: str
    assignments: List[SectionAssignment]


@router.put("/sections")
async def put_sections(body: SectionAssignments, identity: dict = Depends(get_current_identity),
                       db: AsyncIOMotorDatabase = Depends(get_database)):
    """Set sections for students already enrolled in a course. Reports which rows could not be applied and why."""
    institute = await _institute(identity, db)
    return await obe_scope.assign_sections(db, institute, body.course, [a.model_dump() for a in body.assignments])


# ---- the six views ------------------------------------------------------------------------------------------------------------------

VIEWS = ("student", "section", "course", "program", "batch", "average")


def _students_in(results: List[Dict[str, Any]]) -> int:
    return sum(len(r["students"]) for r in results)


async def _compute(db: AsyncIOMotorDatabase, institute: Dict[str, Any], view: str, course: Optional[str] = None,
                   section: Optional[str] = None, programme: Optional[str] = None, batch: Optional[str] = None,
                   semester: Optional[int] = None):
    """One view's data, shared by the JSON route and the exports: (scope, body, labels, students shown)."""
    if view in ("student", "section", "course"):
        result = await obe_scope.load_course(db, institute, course)
        body = {"student": obe_views.student_view, "section": obe_views.section_view, "course": obe_views.course_view}[view](result)
        if view == "student" and section:
            body["students"] = [s for s in body["students"] if s["section"] == section]
        scope = {"course": course, **({"section": section} if view == "student" else {})}
        label = f"{result['name']} ({result['code']})" if result.get("code") else str(result["name"])
        shown = len(body["students"]) if view == "student" else len(result["students"])
        return scope, body, {"course": label, "section": section}, shown
    results, batches = await obe_scope.load_programme_courses(db, institute, programme, None if view == "batch" else batch, semester)
    if view == "program":
        body = obe_views.program_view(results)
    elif view == "average":
        body = obe_views.averages_view(results)
    else:
        body = obe_views.batch_view(results, batches)
    programme_doc = await db["programmeDetails"].find_one({"_id": ObjectId(programme), "institute_id": institute["_id"]}) or {}
    extra = ""
    if batch and view != "batch":
        extra += f" | {(batches.get(ObjectId(batch)) or {}).get('batch_name')}"
    if semester:
        extra += f" | Semester {semester}"
    scope = {"programme": programme, **({} if view == "batch" else {"batch": batch}), "semester": semester}
    shown = len(body["students"]) if view == "program" else _students_in(results)
    return scope, body, {"programme": str(programme_doc.get("programme_name") or "Programme"), "extra": extra}, shown


async def _deliver(db: AsyncIOMotorDatabase, institute: Dict[str, Any], identity: dict, view: str, **params) -> Dict[str, Any]:
    scope, body, _, shown = await _compute(db, institute, view, **params)
    await record_access(db, institute["_id"], identity["user_id"], "view", f"by-view-{view}", scope, "", shown)
    return {"scope": scope, "generated_at": datetime.now(timezone.utc).isoformat(), **body}


@router.get("/student")
async def student_wise(course: str = Query(...), section: Optional[str] = Query(None),
                       identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database)):
    """1. Each student's CO and PO/PSO attainment in one course (optionally one section)."""
    return await _deliver(db, await _institute(identity, db), identity, "student", course=course, section=section)


@router.get("/section")
async def section_wise(course: str = Query(...), identity: dict = Depends(get_current_identity),
                       db: AsyncIOMotorDatabase = Depends(get_database)):
    """2. Average CO and PO/PSO attainment for each section of a course."""
    return await _deliver(db, await _institute(identity, db), identity, "section", course=course)


@router.get("/course")
async def course_wise(course: str = Query(...), identity: dict = Depends(get_current_identity),
                      db: AsyncIOMotorDatabase = Depends(get_database)):
    """3. Course-level CO and PO/PSO attainment, and the same for only the students who passed."""
    return await _deliver(db, await _institute(identity, db), identity, "course", course=course)


@router.get("/program")
async def program_wise(programme: str = Query(...), batch: Optional[str] = Query(None),
                       semester: Optional[int] = Query(None, ge=1, le=20), identity: dict = Depends(get_current_identity),
                       db: AsyncIOMotorDatabase = Depends(get_database)):
    """4. Each student's final PO/PSO across the programme's courses, weighted by credits."""
    return await _deliver(db, await _institute(identity, db), identity, "program", programme=programme, batch=batch, semester=semester)


@router.get("/batch")
async def batch_wise(programme: str = Query(...), semester: Optional[int] = Query(None, ge=1, le=20),
                     identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database)):
    """5. Average PO/PSO of the students who completed, batch against batch."""
    return await _deliver(db, await _institute(identity, db), identity, "batch", programme=programme, semester=semester)


@router.get("/average")
async def averages(programme: str = Query(...), batch: Optional[str] = Query(None),
                   semester: Optional[int] = Query(None, ge=1, le=20), identity: dict = Depends(get_current_identity),
                   db: AsyncIOMotorDatabase = Depends(get_database)):
    """6. Course and program averages of the students who passed / completed, with exact counts."""
    return await _deliver(db, await _institute(identity, db), identity, "average", programme=programme, batch=batch, semester=semester)


# ---- CSV and PDF exports ------------------------------------------------------------------------------------------------------------

@router.get("/export/{view}")
async def export_view(view: str, format: str = Query("csv", pattern="^(csv|pdf)$"), course: Optional[str] = Query(None),
                      section: Optional[str] = Query(None), programme: Optional[str] = Query(None),
                      batch: Optional[str] = Query(None), semester: Optional[int] = Query(None, ge=1, le=20),
                      identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database)):
    """The CSV or PDF of one view, built from the same data as the screen. Written to the access log as an export."""
    if view not in VIEWS:
        raise HTTPException(status_code=404, detail="Unknown view")
    user, institute_id = await _admin(identity, db)
    institute = await obe_scope.college_institute(db, institute_id)
    scope, body, labels, shown = await _compute(db, institute, view, course, section, programme, batch, semester)
    export = obe_exports.BUILDERS[view](body, labels, levels=format == "csv")
    if format == "pdf" and export.rows > obe_exports.PDF_ROW_LIMIT:
        raise HTTPException(status_code=400, detail="Too many rows for a PDF; download the CSV or choose a smaller scope")
    await record_access(db, institute_id, identity["user_id"], "export", f"by-view-{view}-{format}", scope, "", shown)
    if format == "pdf":
        who = user.get("fullName") or "-"
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        return await _pdf(obe_exports.to_html(export, institute.get("institute_name") or "-", who, stamp), f"by-view-{view}", body)
    name = f"by-view-{view}-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}"
    return Response(content=obe_exports.to_csv(export), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})
