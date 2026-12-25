# ============================================================
# Delivery for the Reports weekly digest: a plain-SMTP sender, a signed unsubscribe link, and the "run every due digest" step that a
# weekly scheduled task calls. Nothing here runs by itself and nothing is sent unless SMTP is configured in the server's .env:
# with no SMTP_HOST / SMTP_FROM the sender refuses ("not configured") and the digest records that.
#
#   * The unsubscribe link carries a signed token (HMAC-SHA256 with the app's secret) for ONE institute and ONE recipient, so it cannot
#     be guessed or reused for anyone else. Opening it shows a confirmation page; pressing the button (or a mail client's one-click
#     unsubscribe) switches the digest off for that institute. Turning it back on is in the Reports settings.
#   * Idempotent per recipient per ISO week (reports_digest.send_digest), so running the weekly task twice sends once.
#   * The password is read only from the environment; it is never logged or returned by any route.
# ============================================================

import asyncio
import base64
import hashlib
import hmac
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any, Dict, Optional

from bson import ObjectId

from app.core.config import settings
from app.services import reports_digest as rd


def smtp_configured() -> bool:
    return bool(settings.SMTP_HOST.strip() and settings.SMTP_FROM.strip())


# ---- the signed unsubscribe link -------------------------------------------------------------------------------------------

def _sign(payload: str) -> str:
    return hmac.new(settings.JWT_SECRET_KEY.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def make_unsubscribe_token(institute_id: Any, user_id: Any) -> str:
    payload = base64.urlsafe_b64encode(f"{institute_id}.{user_id}".encode("utf-8")).decode("ascii").rstrip("=")
    return f"{payload}.{_sign(payload)}"


def read_unsubscribe_token(token: str) -> Optional[Dict[str, ObjectId]]:
    """The institute and user a valid token names, or None for anything forged, damaged or empty."""
    try:
        payload, signature = (token or "").split(".", 1)
        if not hmac.compare_digest(signature, _sign(payload)):
            return None
        institute, user = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode("utf-8").split(".", 1)
        if not (ObjectId.is_valid(institute) and ObjectId.is_valid(user)):
            return None
        return {"institute_id": ObjectId(institute), "user_id": ObjectId(user)}
    except Exception:
        return None


def unsubscribe_url(institute_id: Any, user_id: Any) -> str:
    base = (settings.REPORTS_APP_URL or "").rstrip("/")
    return f"{base}/api/reports/digest/unsubscribe/{make_unsubscribe_token(institute_id, user_id)}" if base else ""


async def unsubscribe(db, token: str) -> bool:
    """Switch the digest off for the institute the token names. True if the token was valid. Safe to repeat."""
    who = read_unsubscribe_token(token)
    if who is None:
        return False
    await rd.set_enabled(db, who["institute_id"], str(who["user_id"]), False)
    institute = await db['instituteDetails'].find_one({'_id': who['institute_id']})
    if institute and str(institute.get('user_id')) == str(who['user_id']):
        async for schedule in db['reportEmailSchedules'].find(
                {'institute_id': str(who['institute_id']), 'enabled': True}):
            await db['reportEmailSchedules'].update_one(
                {'_id': schedule['_id'], 'institute_id': str(who['institute_id'])},
                {'$set': {'enabled': False}, '$inc': {'revision': 1}})
    await rd.audit_unsubscribe(db, who["institute_id"], who["user_id"])
    return True


# ---- the sender ------------------------------------------------------------------------------------------------------------

class SmtpSender:
    """Sends through the SMTP server named in the settings. Refuses (NotConfigured) when none is set."""

    async def send(self, to: str, subject: str, text: str, html: str, unsubscribe_link: str = "") -> None:
        if not smtp_configured():
            raise rd.NotConfigured("No email provider is configured")
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = settings.SMTP_FROM, to, subject
        if unsubscribe_link:
            message["List-Unsubscribe"] = f"<{unsubscribe_link}>"
            message["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        message.set_content(text)
        message.add_alternative(html, subtype="html")
        await asyncio.to_thread(self._deliver, message)

    @staticmethod
    def _deliver(message: EmailMessage) -> None:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20) as server:
            if settings.SMTP_STARTTLS:
                server.starttls()
            if settings.SMTP_USER:
                server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            server.send_message(message)


# ---- the weekly run --------------------------------------------------------------------------------------------------------

async def send_due_digests(db, sender=None, now: Optional[datetime] = None, dry_run: bool = True) -> Dict[str, Any]:
    """Go through every institute whose digest is switched on and send this week's message to its admin (once per week).
    `dry_run` (the default) builds each digest but sends and records nothing; pass dry_run=False to really send."""
    now = now or datetime.now(timezone.utc)
    summary: Dict[str, Any] = {"week": rd.iso_week(now), "institutes": 0, "results": {}, "dry_run": dry_run}
    async for config in db[rd.SETTINGS].find({"enabled": True}):
        institute = await db["instituteDetails"].find_one({"_id": config["institute_id"]})
        user = await db["users"].find_one({"_id": institute["user_id"]}) if institute and institute.get("user_id") else None
        summary["institutes"] += 1
        if not user:
            status = "no_admin"
        elif dry_run:
            status = "would_send" if user.get("email") else "no_address"
            await rd.build_digest(db, config["institute_id"], user.get("email"))
        else:
            status = (await rd.send_digest(db, config["institute_id"], user, sender or SmtpSender(), now))["status"]
        summary["results"][status] = summary["results"].get(status, 0) + 1
    return summary
