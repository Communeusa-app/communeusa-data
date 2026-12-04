#!/usr/bin/env python3
"""
executive-actions-sync.py

Records the bills Washington's governor signed or vetoed, from the action history Open States keeps for each
bill, and stores them in `executive_actions` so the governor's profile can show them.

Open States labels these actions with classifications:
    executive-signature        -> Signed
    executive-veto             -> Vetoed
    executive-veto-line-item   -> Partially vetoed

An action is credited to the active governor only when it happened on or after GOVERNOR_IN_OFFICE_FROM
(inauguration day), so a predecessor's signatures are never attached to the current governor.

Usage
-----
  python agents/executive-actions-sync.py --dry-run
  python agents/executive-actions-sync.py

Environment: SUPABASE_URL, SUPABASE_SERVICE_KEY, OPENSTATES_API_KEY
Optional:    OPENSTATES_PAGES (default 150), GOVERNOR_IN_OFFICE_FROM (default 2025-01-15)
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time

import requests
from supabase import create_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(message)s")
log = logging.getLogger(__name__)

OPENSTATES_BASE = "https://v3.openstates.org"
SESSION = "2025-2026"
PAGES = int(os.environ.get("OPENSTATES_PAGES", "150"))
PER_PAGE = 20          # Open States caps bills with extra data at 20 per page
PAUSE = 6.5            # about 10 requests a minute are allowed
GOVERNOR_IN_OFFICE_FROM = os.environ.get("GOVERNOR_IN_OFFICE_FROM", "2025-01-15")

ACTIONS = {
    "executive-signature": "Signed",
    "executive-veto": "Vetoed",
    "executive-veto-line-item": "Partially vetoed",
}


def find_governor(sb) -> dict | None:
    rows = (sb.table("officials").select("id,official_name,office_title,level")
            .eq("is_active", True).eq("level", "state").ilike("office_title", "%governor%").execute().data or [])
    rows = [r for r in rows if "lieutenant" not in (r["office_title"] or "").lower()]
    if len(rows) != 1:
        log.error("Expected exactly one active governor, found %d: %s", len(rows), [r["official_name"] for r in rows])
        return None
    return rows[0]


def fetch_actions(api_key: str) -> tuple[list[dict], bool]:
    """Returns (actions, complete). complete is False when Open States errored out early."""
    headers = {"X-API-KEY": api_key}
    found: list[dict] = []
    for page in range(1, PAGES + 1):
        resp = None
        for attempt in range(4):
            resp = requests.get(
                f"{OPENSTATES_BASE}/bills",
                params={"jurisdiction": "wa", "session": SESSION, "include": "actions",
                        "per_page": PER_PAGE, "page": page},
                headers=headers, timeout=60)
            if resp.status_code != 429:
                break
            wait = 30 * (attempt + 1)
            log.info("Open States asked us to slow down (HTTP 429), waiting %ds", wait)
            time.sleep(wait)
        try:
            resp.raise_for_status()
        except Exception as exc:
            log.error("Open States page %d error: %s", page, exc)
            return found, False
        data = resp.json()
        bills = data.get("results", [])
        if not bills:
            break
        for bill in bills:
            for act in bill.get("actions") or []:
                label = next((ACTIONS[c] for c in act.get("classification") or [] if c in ACTIONS), None)
                date = (act.get("date") or "")[:10]
                if not label or not date or date < GOVERNOR_IN_OFFICE_FROM:
                    continue
                found.append({
                    "bill_name": bill.get("identifier", "").strip(),
                    "bill_description": (bill.get("title") or "").strip() or None,
                    "action": label,
                    "action_date": date,
                    "session": SESSION,
                    "source_url": bill.get("openstates_url"),
                })
        max_page = (data.get("pagination") or {}).get("max_page") or page
        log.info("page %d of %d: %d governor actions so far", page, max_page, len(found))
        if page >= max_page:
            break
        time.sleep(PAUSE)
    return found, True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_KEY"])
    gov = find_governor(sb)
    if not gov:
        return 1
    log.info("Governor: %s (%s)", gov["official_name"], gov["office_title"])

    actions, complete = fetch_actions(os.environ["OPENSTATES_API_KEY"])
    unique = {(a["bill_name"], a["action"], a["action_date"]): a for a in actions if a["bill_name"]}
    rows = [{**a, "official_id": gov["id"]} for a in unique.values()]
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["action"]] = counts.get(r["action"], 0) + 1
    log.info("%d governor actions since %s: %s", len(rows), GOVERNOR_IN_OFFICE_FROM, counts)
    for r in sorted(rows, key=lambda r: r["action_date"], reverse=True)[:8]:
        log.info("    %s  %-16s %s  %s", r["action_date"], r["action"], r["bill_name"], (r["bill_description"] or "")[:70])

    if args.dry_run:
        log.info("=== dry run, nothing written ===")
        return 0 if complete else 1
    for i in range(0, len(rows), 200):
        sb.table("executive_actions").upsert(
            rows[i:i + 200], on_conflict="official_id,bill_name,action,action_date").execute()
    log.info("=== saved %d rows ===", len(rows))
    if not complete:
        log.error("Open States stopped early (rate limit?), so this run is PARTIAL. Re-run later; rows already saved are safe.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
