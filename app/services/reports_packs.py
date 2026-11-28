# ============================================================
# Evidence packs: a report frozen at one moment, so that what an institute hands to NAAC, NBA or a committee can never
# silently change.
#
# ISSUING = FREEZING. The numbers are worked out once, stored as canonical JSON, and the PDF (and Excel) are rendered from
# that stored result, never from live data. Later marks can change the live report; they cannot change an issued pack.
# A correction is a new version that points back at the one it replaces (supersedes). Nothing is ever overwritten or
# deleted; the only change made to an issued record is a one-time "superseded_by" pointer on the old version.
#
# Aggregates only: the Backlog report (it names students) cannot be issued as a pack.
# The JSON hash is printed inside the PDF; a file cannot contain its own hash, so the file hashes are shown on the
# verification page instead. A hash proves the file is the one the system issued; it does not stop someone with direct
# database access from editing a record, which is what the write-once rules and the audit log are for.
# ============================================================

import asyncio
import hashlib
import json
import secrets
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bson import Binary, ObjectId
from fastapi import HTTPException

from app.services import reports_attainment, reports_pdf, reports_result_analysis
from app.services.pdf_render import render_html_to_pdf
from app.services.reports_data_check import build_data_check
from app.services.reports_result_analysis import build_result_analysis
from app.services.reports_scorecard import build_scorecard

RUNS = "reportRuns"
AUDIT = "reportAudit"
CHANGE_TYPES = ("initial", "scheduled_revision", "correction_of_error")
MIN_REASON = 5
LIST_LIMIT = 200
_indexed = False

# what can be issued: key -> (title, builder, html renderer, workbook builder or None)
PACKS = {
    "result-analysis": "Result Analysis",
    "attainment": "CO / PO Attainment",
    "data-check": "Data Check",
    "scorecard": "Committee Scorecard",
}


def canonical(report: Dict[str, Any]) -> str:
    """The report as sorted, compact JSON: the same result always gives the same text, so the same hash."""
    return json.dumps(report, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def scope_key(report_key: str, report: Dict[str, Any]) -> str:
    scope = report["scope"]
    return "|".join([report_key, str(scope.get("programme")), str(scope.get("batch")), str(scope.get("semester"))])


async def ensure_indexes(db) -> None:
    """The one place a UNIQUE index is created: this collection is new, so it cannot already hold duplicates. It stops two
    admins (or one double click) from issuing the same version twice."""
    global _indexed
    if _indexed:
        return
    try:
        await db[RUNS].create_index([("institute_id", 1), ("scope_key", 1), ("version", 1)], unique=True)
        await db[RUNS].create_index([("pack_code", 1)], unique=True)
        _indexed = True
    except Exception:                                                # pragma: no cover - a fake database has no indexes
        _indexed = True


async def audit(db, institute_id: Optional[ObjectId], run_id: Optional[ObjectId], action: str, by: Optional[str] = None,
                detail: Optional[Dict[str, Any]] = None) -> None:
    """Append one event. Never raises: the pack itself is the record, and a failed log line must not undo an issue."""
    try:
        await db[AUDIT].insert_one({"institute_id": institute_id, "run_id": run_id, "action": action, "by": by,
                                    "detail": detail or {}, "at": datetime.now(timezone.utc)})
    except Exception:                                                # pragma: no cover
        pass


async def _build(db, institute_id: ObjectId, key: str, programme: Optional[str], batch: Optional[str],
                 semester: Optional[int]) -> Dict[str, Any]:
    if key == "result-analysis":
        return await build_result_analysis(db, institute_id, programme, batch, semester)
    if key == "data-check":
        return await build_data_check(db, institute_id, programme, batch, semester)
    if key == "scorecard":
        return await build_scorecard(db, institute_id, programme, batch, semester)
    report = await reports_attainment.build_attainment(db, institute_id, programme, batch, semester)
    if report.get("too_many"):
        raise HTTPException(status_code=400, detail="Too many courses in this scope; choose a programme or batch first")
    return report


def _counts(key: str, report: Dict[str, Any]) -> Dict[str, Any]:
    """The record counts printed on the cover: how much data the pack stands on."""
    if key == "result-analysis":
        s = report["summary"]
        return {"students_appeared": s["appeared"], "subjects": len(report["subjects"]),
                "programmes": len(report["programmes"])}
    if key == "data-check":
        s = report["summary"]
        return {"courses_without_mapping": s["courses"]["count"], "courses": s["courses"]["of"],
                "exams_without_cos": s["exams"]["count"], "exams": s["exams"]["of"],
                "answer_sheets": s["evaluation"]["of"], "results_out_of_date": s["stale"]["count"]}
    if key == "scorecard":
        kpis = report["kpis"]
        return {"measures": len(kpis), "below_target": sum(1 for k in kpis if k["status"] == "below_target"),
                "on_target": sum(1 for k in kpis if k["status"] == "on_target"),
                "targets_set": report.get("targets_set", 0)}
    return dict(report.get("counts") or {})


def _html(key: str, report: Dict[str, Any], institute: str, by: str) -> str:
    if key == "result-analysis":
        return reports_pdf.result_analysis_html(report, institute, by)
    if key == "data-check":
        return reports_pdf.data_check_html(report, institute, by)
    if key == "scorecard":
        return reports_pdf.scorecard_html(report, institute, by)
    return reports_pdf.attainment_html(report, institute, by)


def _workbook(key: str, report: Dict[str, Any], institute: str, by: str) -> Optional[bytes]:
    if key == "result-analysis":
        return reports_result_analysis.build_workbook(report, institute, by)
    if key == "attainment":
        return reports_attainment.build_workbook(report, institute, by)
    return None                                                      # Data Check and the scorecard have no Excel version


def cover_html(meta: Dict[str, Any]) -> str:
    """The cover page: what this is, who issued it, which version, what it replaces, how to verify it, and a blank block
    for the people who sign it by hand. No signature image is ever inserted."""
    e = reports_pdf.e
    counts = "".join(f"<li>{e(k.replace('_', ' ').capitalize())}: {e(v)}</li>" for k, v in meta["counts"].items())
    replaces = (f"<div class='meta'>Replaces version {e(meta['supersedes_version'])} ({e(meta['supersedes_ref'])}). "
                f"Type of change: {e(meta['change_type'].replace('_', ' '))}. Reason: {e(meta['reason'])}</div>"
                if meta.get("supersedes_ref") else "")
    sign = "".join(f"<td style='height:70px;width:33%;vertical-align:bottom'>{label}<br/>Name, date and seal</td>"
                   for label in ("Prepared by", "Verified by", "Approved by"))
    return (
        f"<div style='page-break-after:always'>"
        f"<div class='inst'>{e(meta['institute'])}</div><h1>Evidence pack: {e(meta['title'])}</h1>"
        f"<div class='meta'>Version {e(meta['version'])} | Pack reference {e(meta['ref'])} | Issued {e(meta['issued_at'][:16].replace('T', ' '))} UTC by {e(meta['issued_by'])}</div>"
        f"<div class='meta'>Scope: {e(meta['scope'])}</div>"
        f"<div class='meta'>Data as of {e(reports_pdf._when(meta['as_of']))} UTC | Rules {e(meta['rules_version'])}</div>"
        f"{replaces}<hr class='rule'/>"
        f"<h2>What this document stands on</h2><ul>{counts}</ul>"
        f"<h2>Verification</h2>"
        f"<p>Verification code: <b>{e(meta['pack_code'])}</b><br/>Check it on the institute's Reports page (Evidence packs, Verify) "
        f"or at /reports/verify/{e(meta['pack_code'])}.</p>"
        f"<p class='note'>Result fingerprint (SHA-256 of the stored result): {e(meta['json_sha256'])}<br/>"
        f"The fingerprint of this PDF file cannot be printed inside the file itself; it is shown on the verification page.</p>"
        f"<p class='note'>This pack is frozen: later changes to marks do not change it. A correction is issued as a new "
        f"version that names the one it replaces. It contains counts, averages and percentages only; no student is named.</p>"
        f"<h2>Signatures</h2><table><tr>{sign}</tr></table>"
        f"</div>")


async def issue(db, institute_id: ObjectId, user: Dict[str, Any], key: str, programme: Optional[str],
                batch: Optional[str], semester: Optional[int], change_type: str, reason: str) -> Dict[str, Any]:
    """Freeze one report. Returns the pack's metadata (never the stored files)."""
    if key not in PACKS:
        raise HTTPException(status_code=400, detail="This report cannot be issued as an evidence pack")
    if change_type not in CHANGE_TYPES:
        raise HTTPException(status_code=400, detail="Unknown type of change")
    reason = (reason or "").strip()
    await ensure_indexes(db)

    report = await _build(db, institute_id, key, programme, batch, semester)
    chain = scope_key(key, report)
    previous = None
    async for doc in db[RUNS].find({"institute_id": institute_id, "scope_key": chain}).sort("version", -1).limit(1):
        previous = doc
    if previous is None and change_type != "initial":
        raise HTTPException(status_code=400, detail="There is no earlier pack for this scope, so this must be an initial issue")
    if previous is not None and change_type == "initial":
        raise HTTPException(status_code=409, detail="A pack already exists for this scope; issue a revision or a correction")
    if change_type != "initial" and len(reason) < MIN_REASON:
        raise HTTPException(status_code=400, detail="A reason is needed when a pack replaces an earlier one")

    version = (previous["version"] + 1) if previous else 1
    ref, code = "EP-" + secrets.token_hex(4).upper(), secrets.token_hex(8)
    admin = user.get("fullName") or "-"
    status = f"Issued evidence pack, version {version}. Frozen: later changes to marks do not change it."
    stamp = report["stamp"]
    stamp.update({"run_ref": ref, "status": status, "issued": True, "version": version})
    institute = stamp.get("institute") or "-"

    result_json = canonical(report)
    json_hash = sha256(result_json.encode("utf-8"))
    meta = {"institute": institute, "title": PACKS[key], "version": version, "ref": ref, "pack_code": code,
            "issued_at": datetime.now(timezone.utc).isoformat(), "issued_by": admin, "scope": stamp["scope"],
            "as_of": stamp.get("data_as_of"), "rules_version": stamp["rules_version"], "counts": _counts(key, report),
            "json_sha256": json_hash, "change_type": change_type, "reason": reason or "First issue",
            "supersedes_ref": previous["ref"] if previous else None,
            "supersedes_version": previous["version"] if previous else None}

    # Render from the stored result (a JSON round trip), exactly what a later re-render would see.
    frozen = json.loads(result_json)
    body = _html(key, frozen, institute, admin)
    html = body.replace("<body>", "<body>" + cover_html(meta), 1)
    try:
        pdf_bytes = await asyncio.to_thread(render_html_to_pdf, html, reports_pdf.footer_for(frozen))
    except Exception as exc:                                         # Chromium missing, or the render failed
        raise HTTPException(status_code=503, detail="The PDF could not be created, so no pack was issued") from exc
    xlsx_bytes = _workbook(key, frozen, institute, admin)

    record = {
        "institute_id": institute_id, "report": key, "title": PACKS[key], "scope_key": chain, "scope": stamp["scope"],
        "scope_ids": report["scope"], "version": version, "ref": ref, "pack_code": code,
        "supersedes": previous["_id"] if previous else None, "supersedes_ref": previous["ref"] if previous else None,
        "superseded_by": None, "change_type": change_type, "reason": reason or "First issue",
        "issued_by": ObjectId(str(user["_id"])), "issued_by_name": admin, "issued_at": datetime.now(timezone.utc),
        "as_of": stamp.get("data_as_of"), "rules_version": stamp["rules_version"], "institute_name": institute,
        "counts": meta["counts"], "result_json": result_json, "json_sha256": json_hash,
        "pdf": Binary(pdf_bytes), "pdf_sha256": sha256(pdf_bytes), "pdf_bytes": len(pdf_bytes),
        "xlsx": Binary(xlsx_bytes) if xlsx_bytes else None, "xlsx_sha256": sha256(xlsx_bytes) if xlsx_bytes else None,
        "xlsx_bytes": len(xlsx_bytes) if xlsx_bytes else 0,
    }
    try:
        inserted = await db[RUNS].insert_one(record)
    except Exception as exc:
        if "duplicate" in str(exc).lower() or "E11000" in str(exc):
            raise HTTPException(status_code=409, detail="Another pack for this scope was issued at the same moment; refresh and check") from exc
        raise
    run_id = inserted.inserted_id
    if previous is not None:                                         # the only change ever made to an issued record
        await db[RUNS].update_one({"_id": previous["_id"], "superseded_by": None},
                                  {"$set": {"superseded_by": run_id, "superseded_by_ref": ref,
                                            "superseded_at": datetime.now(timezone.utc)}})
        await audit(db, institute_id, previous["_id"], "superseded", str(user["_id"]), {"by_ref": ref})
    await audit(db, institute_id, run_id, "issued", str(user["_id"]), {"ref": ref, "version": version, "report": key})
    return public_view({**record, "_id": run_id})


def public_view(doc: Dict[str, Any]) -> Dict[str, Any]:
    """The metadata of a pack: no files, no result JSON, and nothing about any student."""
    return {
        "id": str(doc["_id"]), "ref": doc["ref"], "pack_code": doc["pack_code"], "report": doc["report"],
        "title": doc["title"], "institute": doc.get("institute_name"), "scope": doc["scope"], "version": doc["version"],
        "status": "superseded" if doc.get("superseded_by") else "current",
        "superseded_by_ref": doc.get("superseded_by_ref"), "supersedes_ref": doc.get("supersedes_ref"),
        "change_type": doc["change_type"], "reason": doc["reason"],
        "issued_at": doc["issued_at"].isoformat() if isinstance(doc["issued_at"], datetime) else doc["issued_at"],
        "issued_by": doc.get("issued_by_name"), "as_of": doc.get("as_of"), "rules_version": doc["rules_version"],
        "counts": doc.get("counts") or {},
        "files": {"result_sha256": doc["json_sha256"], "pdf_sha256": doc["pdf_sha256"], "pdf_bytes": doc["pdf_bytes"],
                  "xlsx_sha256": doc.get("xlsx_sha256"), "xlsx_bytes": doc.get("xlsx_bytes", 0)},
    }


async def list_packs(db, institute_id: ObjectId) -> List[Dict[str, Any]]:
    cursor = db[RUNS].find({"institute_id": institute_id}).sort("issued_at", -1).limit(LIST_LIMIT)
    return [public_view(doc) async for doc in cursor]


async def get_pack(db, institute_id: ObjectId, pack_id: str) -> Dict[str, Any]:
    if not ObjectId.is_valid(pack_id):
        raise HTTPException(status_code=404, detail="Pack not found")
    doc = await db[RUNS].find_one({"_id": ObjectId(pack_id), "institute_id": institute_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Pack not found")          # also what another institute's pack looks like
    return doc


async def verify(db, code: str) -> Dict[str, Any]:
    """The public check: given a verification code, say what the pack is and whether it is still the current version.
    Only metadata and fingerprints are returned."""
    doc = await db[RUNS].find_one({"pack_code": (code or "").strip().lower()})
    if not doc:
        await audit(db, None, None, "verify_not_found")
        raise HTTPException(status_code=404, detail="No evidence pack has this code")
    await audit(db, doc["institute_id"], doc["_id"], "verified")
    view = public_view(doc)
    view.pop("id", None)
    newer = await db[RUNS].find_one({"_id": doc["superseded_by"]}) if doc.get("superseded_by") else None
    view["newer_code"] = newer["pack_code"] if newer else None
    return view


async def access_log(db, institute_id: ObjectId, limit: int = LIST_LIMIT) -> List[Dict[str, Any]]:
    """Who viewed or exported a list of named students (the existing reportAccessLog, which could only be written)."""
    cursor = db["reportAccessLog"].find({"institute_id": institute_id}).sort("at", -1).limit(limit)
    return [{"at": d["at"].isoformat() if isinstance(d.get("at"), datetime) else d.get("at"),
             "user_id": str(d.get("user_id")), "action": d.get("action"), "report": d.get("report"),
             "segment": d.get("segment"), "rows": d.get("rows"), "scope": d.get("scope")} async for d in cursor]
