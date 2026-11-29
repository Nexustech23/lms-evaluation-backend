# ============================================================
# Weekly Reports digest (Institute Admin only): one short message with a few numbers, at most three things that need
# attention, and one link. It brings the dashboard to people who do not log in; it does not replace it.
#
# THIS MODULE NEVER SENDS ANYTHING BY ITSELF. It builds the message (plain text and HTML), decides whether a send is due, and
# records the result, but the actual delivery is a `Sender` that must be supplied. The default sender refuses with
# "not configured", so until an email provider is approved and set up nothing can leave the system. Rules kept here:
#   * No student is named and no faculty member is named: numbers, courses and counts only.
#   * Scoped to ONE institute, read from the recipient's own account on the server, never from a request value.
#   * "All clear" is a real message with a time on it, so silence never means "we failed to send".
#   * One digest per recipient per ISO week: a unique key in `reportDigestRuns` stops a retry or double run from sending twice.
#   * Numbers use the same small-group rules as the dashboard, so a rate from fewer than 10 students is "-".
# ============================================================

import html as _html
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Protocol

from bson import ObjectId
from fastapi import HTTPException

from app.core.config import settings
from app.services.reports_board import build_board
from app.services.reports_overview import build_overview

SETTINGS = "reportDigestSettings"
RUNS = "reportDigestRuns"
DIGEST_TYPE = "weekly"
MAX_EXCEPTIONS = 3
_indexed = False


class NotConfigured(Exception):
    """Raised by the default sender: no email provider has been set up."""


class Sender(Protocol):
    async def send(self, to: str, subject: str, text: str, html: str, unsubscribe_link: str = "") -> None: ...


class NullSender:
    """The default: refuses to send. A real sender (an email provider) is a separate, approved step."""

    async def send(self, to: str, subject: str, text: str, html: str, unsubscribe_link: str = "") -> None:
        raise NotConfigured("No email provider is configured")


def iso_week(now: Optional[datetime] = None) -> str:
    year, week, _ = (now or datetime.now(timezone.utc)).isocalendar()
    return f"{year}-W{week:02d}"


def mask(email: Optional[str]) -> Optional[str]:
    """a***@example.com, so the preview can show where it would go without printing the whole address."""
    if not email or "@" not in email:
        return None
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain}"


# ---- the message -----------------------------------------------------------------------------------------------------------

def _link() -> str:
    base = (settings.REPORTS_APP_URL or "").rstrip("/")
    return f"{base}/admin/reports" if base else ""


def _numbers(overview: Dict[str, Any], board: Dict[str, Any]) -> List[Dict[str, Any]]:
    tiles = overview["tiles"]
    p = tiles["pass_percent"]
    pass_line = {"label": "Pass %", "value": None if p["value"] is None else f"{p['value']:g}%", "detail": None}
    if p["value"] is not None and p.get("previous") is not None:
        diff = round(p["value"] - p["previous"], 1)
        pass_line["detail"] = ("same as last semester" if diff == 0 else
                               f"{'up' if diff > 0 else 'down'} {abs(diff):g} points from {p['previous']:g}% last semester")
    elif p["reason"] == "small_group":
        pass_line["detail"] = "fewer than 10 students: not shown"
    waiting = board["open"]
    long_waits = sum(b["count"] for s in board["stages"] if s["open"] for b in (s["buckets"] or []) if b["label"].startswith("8"))
    d = tiles["data_checks"]
    support = tiles["at_risk"]
    return [
        pass_line,
        {"label": "Answer sheets still needing work", "value": str(waiting) if board["total"] else None,
         "detail": (f"{long_waits} waiting 8 days or more" if long_waits else None) if board["total"] else "no answer sheets yet"},
        {"label": "Data to fix", "value": None if d["value"] is None else str(d["value"]),
         "detail": None if d["value"] is None else f"{d.get('courses', 0)} courses, {d.get('exams', 0)} exams, {d.get('stale', 0)} results"},
        {"label": "Students needing support", "value": None if support["value"] is None else str(support["value"]),
         "detail": "fewer than 10 students: not shown" if support["reason"] == "small_group" else None},
    ]


def _exceptions(overview: Dict[str, Any], board: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    for course in board["courses"]["items"][:2]:
        wait = f", the longest {course['oldest_days']} days" if course["oldest_days"] is not None else ""
        out.append(f"{course['name']}: {course['uploaded'] + course['waiting_review']} answer sheets are waiting{wait}.")
    d = overview["tiles"]["data_checks"]
    if d.get("courses"):
        out.append(f"{d['courses']} courses have no CO-PO mapping, so their outcome attainment cannot be worked out.")
    if d.get("stale"):
        out.append(f"{d['stale']} results are out of date and left out of every number.")
    return out[:MAX_EXCEPTIONS]


async def build_digest(db, institute_id: ObjectId, recipient_email: Optional[str] = None,
                       unsubscribe_link: str = "") -> Dict[str, Any]:
    """The digest for one institute as it would be sent now. Pure reading; nothing is sent or stored."""
    overview = await build_overview(db, institute_id)
    board = await build_board(db, institute_id)
    institute = overview["stamp"].get("institute") or "Your institute"
    numbers, exceptions = _numbers(overview, board), _exceptions(overview, board)
    now = datetime.now(timezone.utc)
    when = now.strftime("%Y-%m-%d %H:%M UTC")
    as_of = overview["stamp"].get("data_as_of")
    all_clear = not exceptions and not board["open"]
    link = _link()
    subject = f"{institute}: Reports summary, all clear" if all_clear else f"{institute}: Reports summary, {len(exceptions)} to look at" if exceptions else f"{institute}: Reports summary"
    lines = [f"{institute} - Reports summary ({when})", ""]
    lines += [f"{n['label']}: {n['value'] if n['value'] is not None else '-'}" + (f" ({n['detail']})" if n["detail"] else "") for n in numbers]
    lines.append("")
    if all_clear:
        lines.append(f"All clear. Nothing needs attention as of {when}.")
    else:
        lines.append("Needs attention:" if exceptions else "Nothing specific needs attention, but some answer sheets are still open.")
        lines += [f"- {e}" for e in exceptions]
    lines += ["", f"Open Reports: {link}" if link else "Open Reports in the app.",
              f"Data as of {as_of or 'not available'}. This message names no student.",
              "You can turn this summary off in the Reports settings."]
    if unsubscribe_link:
        lines.append(f"Stop these emails: {unsubscribe_link}")
    text = "\n".join(lines)
    esc = _html.escape
    items = "".join(f"<li><b>{esc(n['label'])}:</b> {esc(str(n['value'])) if n['value'] is not None else '-'}"
                    + (f" <span style='color:#555'>({esc(n['detail'])})</span>" if n["detail"] else "") + "</li>" for n in numbers)
    attention = (f"<p><b>All clear.</b> Nothing needs attention as of {esc(when)}.</p>" if all_clear else
                 ("<p><b>Needs attention:</b></p><ul>" + "".join(f"<li>{esc(e)}</li>" for e in exceptions) + "</ul>") if exceptions else
                 "<p>Nothing specific needs attention, but some answer sheets are still open.</p>")
    cta = f'<p><a href="{esc(link)}">Open Reports</a></p>' if link else "<p>Open Reports in the app.</p>"
    body = (f"<div style='font-family:Arial,sans-serif;font-size:14px;color:#111'><h2 style='margin:0 0 8px'>{esc(institute)}: Reports summary</h2>"
            f"<ul>{items}</ul>{attention}{cta}<p style='color:#555;font-size:12px'>Data as of {esc(as_of or 'not available')}. "
            f"This message names no student. You can turn this summary off in the Reports settings."
            + (f' <a href="{esc(unsubscribe_link)}">Stop these emails</a>' if unsubscribe_link else "") + "</p></div>")
    return {"subject": subject, "text": text, "html": body, "numbers": numbers, "exceptions": exceptions,
            "all_clear": all_clear, "has_link": bool(link), "to": mask(recipient_email), "built_at": now.isoformat(),
            "week": iso_week(now), "as_of": as_of}


# ---- settings and the send step --------------------------------------------------------------------------------------------

async def get_settings(db, institute_id: ObjectId) -> Dict[str, Any]:
    doc = await db[SETTINGS].find_one({"institute_id": institute_id}) or {}
    from app.services.reports_digest_email import smtp_configured
    return {"enabled": bool(doc.get("enabled", False)), "type": DIGEST_TYPE,
            "delivery": "configured" if smtp_configured() else "not_configured"}


async def set_enabled(db, institute_id: ObjectId, user_id: str, enabled: bool) -> Dict[str, Any]:
    doc = await db[SETTINGS].find_one({"institute_id": institute_id})
    values = {"enabled": bool(enabled), "changed_by": ObjectId(user_id) if ObjectId.is_valid(user_id) else user_id,
              "changed_at": datetime.now(timezone.utc)}
    if doc:
        await db[SETTINGS].update_one({"_id": doc["_id"]}, {"$set": values})
    else:
        await db[SETTINGS].insert_one({"institute_id": institute_id, **values})
    return await get_settings(db, institute_id)


async def _ensure_indexes(db) -> None:
    global _indexed
    if _indexed:
        return
    try:
        await db[RUNS].create_index([("institute_id", 1), ("user_id", 1), ("week", 1), ("type", 1)], unique=True)
    except Exception:                                                # pragma: no cover - a fake database has no indexes
        pass
    _indexed = True


async def send_digest(db, institute_id: ObjectId, user: Dict[str, Any], sender: Optional[Sender] = None,
                      now: Optional[datetime] = None) -> Dict[str, Any]:
    """Send this week's digest to one recipient, once. Returns what happened; never raises for a delivery problem."""
    sender = sender or NullSender()
    week = iso_week(now)
    config = await get_settings(db, institute_id)
    if not config["enabled"]:
        return {"status": "disabled", "week": week}
    email = user.get("email")
    if not email:
        return {"status": "no_address", "week": week}
    await _ensure_indexes(db)
    key = {"institute_id": institute_id, "user_id": user["_id"], "week": week, "type": DIGEST_TYPE}
    existing = await db[RUNS].find_one(key)
    if existing and existing["status"] in ("sent", "sending"):
        return {"status": "already_sent", "week": week}
    from app.services.reports_digest_email import unsubscribe_url        # imported here: that module imports this one
    link = unsubscribe_url(institute_id, user["_id"])
    digest = await build_digest(db, institute_id, email, link)
    fields = {"status": "sending", "started_at": datetime.now(timezone.utc), "subject": digest["subject"],
              "all_clear": digest["all_clear"], "to": digest["to"], "error": None}
    if existing:                                                     # a failed or not-configured try is retried, not duplicated
        run_id = existing["_id"]
        await db[RUNS].update_one({"_id": run_id, "status": existing["status"]}, {"$set": fields})
    else:
        try:
            run_id = (await db[RUNS].insert_one({**key, **fields})).inserted_id   # the unique key makes a racing run fail here
        except Exception as exc:
            if "duplicate" in str(exc).lower() or "E11000" in str(exc):
                return {"status": "already_sent", "week": week}
            raise
    try:
        await sender.send(email, digest["subject"], digest["text"], digest["html"], link)
        status, error = "sent", None
    except NotConfigured as exc:
        status, error = "not_configured", str(exc)
    except Exception as exc:                                         # a delivery problem is recorded and visible, not hidden
        status, error = "failed", str(exc)[:200]
    await db[RUNS].update_one({"_id": run_id},
                              {"$set": {"status": status, "error": error, "finished_at": datetime.now(timezone.utc)}})
    return {"status": status, "week": week, "error": error}


async def recent_runs(db, institute_id: ObjectId, limit: int = 20) -> List[Dict[str, Any]]:
    cursor = db[RUNS].find({"institute_id": institute_id}).sort("started_at", -1).limit(limit)
    return [{"week": d["week"], "status": d["status"], "subject": d.get("subject"), "error": d.get("error"),
             "at": d["started_at"].isoformat() if isinstance(d.get("started_at"), datetime) else None} async for d in cursor]


def require_email(user: Dict[str, Any]) -> str:
    email = user.get("email")
    if not email:
        raise HTTPException(status_code=400, detail="This account has no email address")
    return email


async def audit_unsubscribe(db, institute_id: ObjectId, user_id: ObjectId) -> None:
    """Remember that the digest was switched off from an email link (best effort)."""
    try:
        await db["reportAudit"].insert_one({"institute_id": institute_id, "run_id": None, "action": "digest_unsubscribed",
                                            "by": str(user_id), "detail": {}, "at": datetime.now(timezone.utc)})
    except Exception:                                                # pragma: no cover
        pass
