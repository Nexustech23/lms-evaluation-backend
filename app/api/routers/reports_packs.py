# ============================================================
# EVIDENCE PACKS ROUTER
# Issue, list and download frozen reports (Institute Admin only, own institute only), plus one PUBLIC check by verification
# code that returns metadata and fingerprints only. Nothing here changes or deletes an issued pack.
# ============================================================

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field

from app.api.deps import get_current_identity
from app.api.routers.reports_overview import XLSX, _admin
from app.db.mongodb import get_database
from app.services import reports_packs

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


@public_router.get("/reports/verify/{code}")
async def verify_pack(code: str, db: AsyncIOMotorDatabase = Depends(get_database)):
    """Public. Metadata and fingerprints only: no marks, no names, no files."""
    return await reports_packs.verify(db, code)
