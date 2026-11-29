# ============================================================
# EVIDENCE PACKS ROUTER
# Issue, list and download frozen reports (Institute Admin only, own institute only), plus one PUBLIC check by verification
# code that returns metadata and fingerprints only. Nothing here changes or deletes an issued pack.
# ============================================================

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field

from app.api.deps import get_current_identity
from app.api.routers.reports_overview import XLSX, _admin, _pdf
from app.db.mongodb import get_database
from app.services import reports_board, reports_digest, reports_digest_email, reports_packs, reports_pdf, reports_scorecard

router = APIRouter(dependencies=[Depends(get_current_identity)], tags=["reports"])
public_router = APIRouter(tags=["reports"])


class IssueRequest(BaseModel):
    report: str
    programme: Optional[str] = None
    batch: Optional[str] = None
    semester: Optional[int] = Field(None, ge=1, le=20)
    change_type: str = "initial"
    reason: str = ""


@router.post("/reports/packs")
async def issue_pack(body: IssueRequest, identity: dict = Depends(get_current_identity),
                     db: AsyncIOMotorDatabase = Depends(get_database)):
    user, institute_id = await _admin(identity, db)
    return await reports_packs.issue(db, institute_id, user, body.report, body.programme, body.batch, body.semester,
                                     body.change_type, body.reason)


@router.get("/reports/packs")
async def list_packs(identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database)):
    _, institute_id = await _admin(identity, db)
    return {"items": await reports_packs.list_packs(db, institute_id), "reports": reports_packs.PACKS}


@router.get("/reports/packs/{pack_id}")
async def get_pack(pack_id: str, identity: dict = Depends(get_current_identity),
                   db: AsyncIOMotorDatabase = Depends(get_database)):
    _, institute_id = await _admin(identity, db)
    doc = await reports_packs.get_pack(db, institute_id, pack_id)
    await reports_packs.audit(db, institute_id, doc["_id"], "viewed", identity["user_id"])
    return reports_packs.public_view(doc)


@router.get("/reports/packs/{pack_id}/pdf")
async def download_pack_pdf(pack_id: str, identity: dict = Depends(get_current_identity),
                            db: AsyncIOMotorDatabase = Depends(get_database)):
    _, institute_id = await _admin(identity, db)
    doc = await reports_packs.get_pack(db, institute_id, pack_id)
    await reports_packs.audit(db, institute_id, doc["_id"], "downloaded_pdf", identity["user_id"])
    name = f"evidence-pack-{doc['report']}-v{doc['version']}-{doc['ref']}.pdf"
    return Response(content=bytes(doc["pdf"]), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/reports/packs/{pack_id}/xlsx")
async def download_pack_xlsx(pack_id: str, identity: dict = Depends(get_current_identity),
                             db: AsyncIOMotorDatabase = Depends(get_database)):
    _, institute_id = await _admin(identity, db)
    doc = await reports_packs.get_pack(db, institute_id, pack_id)
    if not doc.get("xlsx"):
        raise HTTPException(status_code=404, detail="This pack has no Excel file")
    await reports_packs.audit(db, institute_id, doc["_id"], "downloaded_xlsx", identity["user_id"])
    name = f"evidence-pack-{doc['report']}-v{doc['version']}-{doc['ref']}.xlsx"
    return Response(content=bytes(doc["xlsx"]), media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/reports/access-log")
async def access_log(limit: int = Query(100, ge=1, le=reports_packs.LIST_LIMIT),
                     identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database)):
    """Who viewed or exported a list of named students, newest first."""
    _, institute_id = await _admin(identity, db)
    return {"items": await reports_packs.access_log(db, institute_id, limit)}


# ---- the evaluation board -------------------------------------------------------------------------------------------------

@router.get("/reports/board")
async def evaluation_board(programme: Optional[str] = Query(None), batch: Optional[str] = Query(None),
                           semester: Optional[int] = Query(None, ge=1, le=20), identity: dict = Depends(get_current_identity),
                           db: AsyncIOMotorDatabase = Depends(get_database)):
    """Where answer sheets are stuck: counts per stage with ageing, and by course. No student or faculty member is named."""
    _, institute_id = await _admin(identity, db)
    return await reports_board.build_board(db, institute_id, programme, batch, semester)


# ---- the weekly digest (preview and settings only: nothing is sent until an email provider is approved) -------------------

class DigestSettingsRequest(BaseModel):
    enabled: bool


@router.get("/reports/digest/preview")
async def digest_preview(identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database)):
    """The digest exactly as it would be sent now, to the admin's own address. Nothing is sent or stored."""
    user, institute_id = await _admin(identity, db)
    digest = await reports_digest.build_digest(db, institute_id, user.get("email"))
    return {**digest, "settings": await reports_digest.get_settings(db, institute_id)}


@router.get("/reports/digest/settings")
async def digest_settings(identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database)):
    _, institute_id = await _admin(identity, db)
    return {**await reports_digest.get_settings(db, institute_id),
            "recent": await reports_digest.recent_runs(db, institute_id)}


@router.put("/reports/digest/settings")
async def set_digest_settings(body: DigestSettingsRequest, identity: dict = Depends(get_current_identity),
                              db: AsyncIOMotorDatabase = Depends(get_database)):
    """Turn the weekly digest on or off. While no email provider is configured, turning it on sends nothing."""
    _, institute_id = await _admin(identity, db)
    return await reports_digest.set_enabled(db, institute_id, identity["user_id"], body.enabled)


# ---- the committee scorecard and its targets -------------------------------------------------------------------------------

@router.get("/reports/scorecard")
async def scorecard(programme: Optional[str] = Query(None), batch: Optional[str] = Query(None),
                    semester: Optional[int] = Query(None, ge=1, le=20), identity: dict = Depends(get_current_identity),
                    db: AsyncIOMotorDatabase = Depends(get_database)):
    _, institute_id = await _admin(identity, db)
    return await reports_scorecard.build_scorecard(db, institute_id, programme, batch, semester)


@router.get("/reports/scorecard/pdf")
async def scorecard_pdf(programme: Optional[str] = Query(None), batch: Optional[str] = Query(None),
                        semester: Optional[int] = Query(None, ge=1, le=20), identity: dict = Depends(get_current_identity),
                        db: AsyncIOMotorDatabase = Depends(get_database)):
    user, institute_id = await _admin(identity, db)
    report = await reports_scorecard.build_scorecard(db, institute_id, programme, batch, semester)
    name = user.get("fullName") or "-"
    return await _pdf(reports_pdf.scorecard_html(report, name, name), "committee-scorecard", report)


class TargetRequest(BaseModel):
    value: float
    review_by: Optional[str] = None


@router.get("/reports/targets")
async def targets(identity: dict = Depends(get_current_identity), db: AsyncIOMotorDatabase = Depends(get_database)):
    """The targets the institute has set (none are pre-filled) and the six measures they can be set for."""
    _, institute_id = await _admin(identity, db)
    return {"targets": await reports_scorecard.get_targets(db, institute_id),
            "measures": [{"key": k["key"], "label": k["label"], "direction": k["direction"],
                          "definition": k["definition"]} for k in reports_scorecard.KPIS]}


@router.put("/reports/targets/{kpi}")
async def set_target(kpi: str, body: TargetRequest, identity: dict = Depends(get_current_identity),
                     db: AsyncIOMotorDatabase = Depends(get_database)):
    """Set (or change) one target. The old one is kept in the history; nothing is overwritten or deleted."""
    user, institute_id = await _admin(identity, db)
    return await reports_scorecard.set_target(db, institute_id, user, kpi, body.value, body.review_by)


_PAGE = ("<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
         "<title>Reports summary email</title><body style='font-family:Arial,sans-serif;max-width:32rem;margin:3rem auto;padding:0 1rem'>"
         "{body}</body></html>")


@public_router.get("/reports/digest/unsubscribe/{token}", response_class=HTMLResponse)
async def unsubscribe_page(token: str):
    """Opening the link only asks; nothing changes until the button is pressed (mail scanners open links on their own)."""
    if reports_digest_email.read_unsubscribe_token(token) is None:
        return HTMLResponse(_PAGE.format(body="<h1>This link is not valid</h1><p>It may be damaged or out of date.</p>"), status_code=400)
    return HTMLResponse(_PAGE.format(body=(
        "<h1>Stop the weekly Reports summary?</h1><p>You will stop getting this email. You can turn it back on in the Reports settings.</p>"
        f"<form method='post' action='/api/reports/digest/unsubscribe/{token}'><button type='submit' style='padding:.6rem 1rem'>"
        "Stop these emails</button></form>")))


@public_router.post("/reports/digest/unsubscribe/{token}", response_class=HTMLResponse)
async def unsubscribe_now(token: str, db: AsyncIOMotorDatabase = Depends(get_database)):
    """Switches the digest off for the institute the signed token names. Also the target of a mail client's one-click unsubscribe."""
    if not await reports_digest_email.unsubscribe(db, token):
        return HTMLResponse(_PAGE.format(body="<h1>This link is not valid</h1>"), status_code=400)
    return HTMLResponse(_PAGE.format(body="<h1>Done</h1><p>You will not get the weekly Reports summary any more.</p>"))


@public_router.get("/reports/verify/{code}")
async def verify_pack(code: str, db: AsyncIOMotorDatabase = Depends(get_database)):
    """Public. Metadata and fingerprints only: no marks, no names, no files."""
    return await reports_packs.verify(db, code)
