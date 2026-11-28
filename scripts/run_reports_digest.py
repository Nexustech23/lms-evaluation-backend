"""
Sends this week's Reports digest to every institute whose digest is switched on. Run it once a week from the server's scheduler
(cron, Windows Task Scheduler, or a cloud scheduler). Running it more than once in a week is harmless: one email per recipient per
ISO week.

Dry run by default: it builds each digest and says what WOULD happen, sends nothing and records nothing. Pass --send to really send.
Nothing can be sent unless SMTP_HOST and SMTP_FROM (and normally SMTP_USER and SMTP_PASSWORD) are set in the server's .env;
without them every institute is recorded as "not_configured".

Usage:
    python scripts/run_reports_digest.py            # dry run: who would get an email this week
    python scripts/run_reports_digest.py --send     # really send (needs the SMTP settings)
"""
import argparse
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.services.reports_digest_email import send_due_digests, smtp_configured  # noqa: E402


async def main(send: bool) -> None:
    client = AsyncIOMotorClient(settings.MONGODB_URI, serverSelectionTimeoutMS=15000)
    try:
        db = client[settings.DB_NAME]
        summary = await send_due_digests(db, dry_run=not send)
        summary["smtp_configured"] = smtp_configured()
        print(json.dumps(summary, indent=2))
    finally:
        client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Send this week's Reports digest.")
    parser.add_argument("--send", action="store_true", help="really send (default is a dry run)")
    asyncio.run(main(parser.parse_args().send))
