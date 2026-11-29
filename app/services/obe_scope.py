# ============================================================
# OBE "By View": turning a request's scope (programme / batch / semester / course) into course results, plus the cascading
# filter lists and the section assignment. Everything is limited to the caller's own institute and to colleges. The reads
# never write; the one write is `assign_sections`, which only sets `section` on existing enrolments.
# ============================================================

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from bson import ObjectId
from fastapi import HTTPException

from app.models.institute import institute_type_of
from app.models.obe_fields import optional_label
from app.services.obe_settings import resolve_weights
from app.services.obe_student_attainment import RELATIONS, UNASSIGNED, compute_course, load_roster, norm_id

MAX_COURSES = 200            # a safety net far above a real degree programme (40-60 courses), not a working limit
MAX_ASSIGNMENTS = 2000       # section assignments in one request
CONCURRENCY = 4              # courses worked out at the same time


def object_id(value: Optional[str], name: str) -> Optional[ObjectId]:
    if value in (None, "", "undefined"):
        return None
    if not ObjectId.is_valid(str(value)):
        raise HTTPException(status_code=400, detail=f"Invalid {name}")
    return ObjectId(str(value))


async def college_institute(db, institute_id: ObjectId) -> Dict[str, Any]:
    institute = await db["instituteDetails"].find_one({"_id": institute_id})
    if not institute:
        raise HTTPException(status_code=400, detail="Institute profile not found")
    if institute_type_of(institute) != "college":
        raise HTTPException(status_code=403, detail="Reports are available for colleges only")
    return institute


async def _programme(db, institute_id: ObjectId, programme: Optional[ObjectId], required: bool = True):
    if programme is None:
        if required:
            raise HTTPException(status_code=400, detail="programme is required")
        return None
    doc = await db["programmeDetails"].find_one({"_id": programme, "institute_id": institute_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Programme not found")
    return doc


def _live(query: Dict[str, Any]) -> Dict[str, Any]:
    return {**query, "is_deleted": {"$ne": True}}


async def compute_courses(db, institute: Dict[str, Any], subjects: List[Dict[str, Any]],
                          programmes: Dict[Any, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every course's student-level result, a few at a time. One roster read per programme, shared by its courses."""
    rosters: Dict[Any, Dict[str, Any]] = {}
    for programme_id in {s.get("programme_id") for s in subjects}:
        rosters[programme_id] = await load_roster(db, institute["_id"], programme_id)
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(subject: Dict[str, Any]) -> Dict[str, Any]:
        async with gate:
            weights = resolve_weights(institute, programmes.get(subject.get("programme_id")))
            return await compute_course(db, institute["_id"], subject, weights, rosters[subject.get("programme_id")])

    return list(await asyncio.gather(*(one(s) for s in subjects)))


async def load_course(db, institute: Dict[str, Any], course: Optional[str]) -> Dict[str, Any]:
    """One course's result."""
    course_id = object_id(course, "course")
    if course_id is None:
        raise HTTPException(status_code=400, detail="course is required")
    subject = await db["subjectDetails"].find_one(_live({"_id": course_id, "institute_id": institute["_id"]}))
    if not subject:
        raise HTTPException(status_code=404, detail="Course not found")
    programme = await db["programmeDetails"].find_one({"_id": subject.get("programme_id"), "institute_id": institute["_id"]})
    return (await compute_courses(db, institute, [subject], {subject.get("programme_id"): programme or {}}))[0]


async def load_programme_courses(db, institute: Dict[str, Any], programme: Optional[str], batch: Optional[str],
                                 semester: Optional[int]) -> Tuple[List[Dict[str, Any]], Dict[Any, Dict[str, Any]]]:
    """The results of every course in a programme (optionally one batch / semester), and the programme's batches."""
    institute_id = institute["_id"]
    programme_doc = await _programme(db, institute_id, object_id(programme, "programme"))
    batches = {b["_id"]: b async for b in db["batchDetails"].find({"institute_id": institute_id, "programme_id": programme_doc["_id"]})
               if not b.get("deleted")}
    batch_id = object_id(batch, "batch")
    if batch_id is not None and batch_id not in batches:
        raise HTTPException(status_code=404, detail="Batch not found")
    query: Dict[str, Any] = {"institute_id": institute_id, "programme_id": programme_doc["_id"]}
    if batch_id is not None:
        query["batch_id"] = batch_id
    if semester is not None:
        query["semester"] = semester
    subjects = sorted([s async for s in db["subjectDetails"].find(_live(query))],
                      key=lambda s: (s.get("semester") or 0, str(s.get("subject_name") or "")))
    if len(subjects) > MAX_COURSES:
        raise HTTPException(status_code=400, detail="Too many courses in this scope; choose a batch or semester first")
    results = await compute_courses(db, institute, subjects, {programme_doc["_id"]: programme_doc})
    return results, batches


async def build_filters(db, institute_id: ObjectId) -> Dict[str, Any]:
    """What the scope bar can offer, already cascaded: only courses that have exams, only the batches and programmes that
    hold such a course, and each course's sections (with "Unassigned" when some enrolment has none)."""
    subjects = [s async for s in db["subjectDetails"].find(_live({"institute_id": institute_id}))]
    ids = [s["_id"] for s in subjects]
    with_exams = {e["subject_id"] async for e in db["newsavedDocs"].find({"subject_id": {"$in": ids}}, {"subject_id": 1})} if ids else set()
    courses = [s for s in subjects if s["_id"] in with_exams]
    sections: Dict[Any, set] = {}
    if courses:
        async for rel in db[RELATIONS].find(_live({"subject_id": {"$in": [c["_id"] for c in courses]}})):
            sections.setdefault(rel.get("subject_id"), set()).add(rel.get("section") or UNASSIGNED)
    batch_ids = {c.get("batch_id") for c in courses}
    programme_ids = {c.get("programme_id") for c in courses}
    batches = [b async for b in db["batchDetails"].find({"institute_id": institute_id}) if b["_id"] in batch_ids and not b.get("deleted")]
    programmes = [p async for p in db["programmeDetails"].find({"institute_id": institute_id}) if p["_id"] in programme_ids]
    text = lambda v: str(v) if v else None                                                      # noqa: E731
    return {
        "programmes": sorted(({"id": str(p["_id"]), "name": p.get("programme_name")} for p in programmes), key=lambda p: str(p["name"])),
        "batches": sorted(({"id": str(b["_id"]), "name": b.get("batch_name"), "programme_id": text(b.get("programme_id")),
                            "start_year": b.get("start_year"), "end_year": b.get("end_year")} for b in batches),
                          key=lambda b: str(b["name"])),
        "courses": sorted(({"id": str(c["_id"]), "name": c.get("subject_name"), "code": c.get("subject_code"),
                            "programme_id": text(c.get("programme_id")), "batch_id": text(c.get("batch_id")),
                            "semester": c.get("semester"), "credits": c.get("credits"),
                            "sections": sorted(sections.get(c["_id"], set()))} for c in courses),
                          key=lambda c: (c["semester"] or 0, str(c["name"]))),
    }


async def assign_sections(db, institute: Dict[str, Any], course: str, assignments: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Set the section of students already enrolled in a course, keyed by enrollment number. A blank section clears it.
    Nothing is created: a student who is not enrolled, unknown, or shared by two records is reported, never guessed."""
    if len(assignments) > MAX_ASSIGNMENTS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_ASSIGNMENTS} assignments at a time")
    course_id = object_id(course, "course")
    subject = await db["subjectDetails"].find_one(_live({"_id": course_id, "institute_id": institute["_id"]})) if course_id else None
    if not subject:
        raise HTTPException(status_code=404, detail="Course not found")
    roster = await load_roster(db, institute["_id"], subject.get("programme_id"))
    by_key: Dict[str, List[Dict[str, Any]]] = {}
    for student in roster["students"]:
        if norm_id(student.get("enrollment_no")):
            by_key.setdefault(norm_id(student["enrollment_no"]), []).append(student)
    done, problems = 0, []
    now = datetime.now(timezone.utc)
    for item in assignments:
        key = item.get("enrollment_no")
        try:
            section = optional_label(item.get("section"), "section")
        except ValueError as exc:
            problems.append({"enrollment_no": key, "reason": str(exc)})
            continue
        found = by_key.get(norm_id(key), [])
        if len(found) != 1:
            problems.append({"enrollment_no": key, "reason": "ambiguous" if found else "not_found"})
            continue
        result = await db[RELATIONS].update_one(
            _live({"student_id": found[0]["_id"], "subject_id": subject["_id"]}), {"$set": {"section": section, "updated_at": now}})
        if result.matched_count:
            done += 1
        else:
            problems.append({"enrollment_no": key, "reason": "not_enrolled"})
    return {"updated": done, "not_updated": problems}
