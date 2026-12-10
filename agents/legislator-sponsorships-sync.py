#!/usr/bin/env python3
"""
legislator-sponsorships-sync.py

Records which Washington bills each state legislator sponsored or co-sponsored, from Open States, into
`bill_sponsorships` (see migrations/add_bill_sponsorships.sql).

A sponsor is linked to a profile by chamber, district and last name (two representatives share a district, so the
last name separates them). Sponsors who cannot be matched, such as former members, are logged and skipped.

Usage
-----
  python agents/legislator-sponsorships-sync.py --dry-run
  python agents/legislator-sponsorships-sync.py

Environment: SUPABASE_URL, SUPABASE_SERVICE_KEY, OPENSTATES_API_KEY
Optional:    OPENSTATES_PAGES (default 200), SPONSORSHIP_SESSION (default 2025-2026)

Open States allows about 10 requests a minute and a daily limit, so this makes one pass over the session's bills
(20 per page) and stops with an error, saving what it has, if it is rate limited.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import time

import requests
from supabase import create_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(message)s")
log = logging.getLogger(__name__)

BASE = "https://v3.openstates.org"
SESSION = os.environ.get("SPONSORSHIP_SESSION", "2025-2026")
PAGES = int(os.environ.get("OPENSTATES_PAGES", "200"))
PER_PAGE = 20
PAUSE = 6.5


def norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z ]", " ", (s or "").lower()).split())


def last_name(s: str) -> str:
    parts = norm(s).split()
    return parts[-1] if parts else ""


def chamber_of_title(title: str) -> str | None:
    t = (title or "").lower()
    if "senat" in t:
        return "upper"
    if "house" in t or "representative" in t:
        return "lower"
    return None


def to_int(v) -> int | None:
    m = re.search(r"\d+", str(v or ""))
    return int(m.group()) if m else None


def date_only(v: str | None) -> str | None:
    return (v or "")[:10] or None


def build_matcher(officials: list[dict]):
    by_key: dict[tuple[str, int], list[dict]] = {}
    for o in officials:
        ch, d = chamber_of_title(o["office_title"]), to_int(o.get("district"))
        if ch and d:
            by_key.setdefault((ch, d), []).append(o)

    def match(name: str, chamber: str | None, district) -> str | None:
        d = to_int(district)
        cands = by_key.get((chamber or "", d or -1), [])
        ln = last_name(name)
        hits = [c for c in cands if last_name(c["official_name"]) == ln]
        if len(hits) == 1:
            return hits[0]["id"]
        if len(cands) == 1 and not hits and ln and ln in norm(cands[0]["official_name"]):
            return cands[0]["id"]
        return None
    return match


def fetch_bills(api_key: str) -> tuple[list[dict], bool]:
    headers = {"X-API-KEY": api_key}
    out: list[dict] = []
    for page in range(1, PAGES + 1):
        resp = None
        for attempt in range(5):
            try:
                resp = requests.get(f"{BASE}/bills", headers=headers, timeout=60, params={
                    "jurisdiction": "wa", "session": SESSION, "include": "sponsorships",
                    "per_page": PER_PAGE, "page": page})
            except requests.RequestException as exc:
                log.warning("Open States page %d request failed (%s), retry %d", page, exc, attempt + 1)
                resp = None
                time.sleep(15 * (attempt + 1))
                continue
            if resp.status_code != 429 and resp.status_code < 500:
                break
            # rate limited (429) or a server hiccup (5xx): wait and ask for the same page again
            wait = 30 * (attempt + 1)
            log.info("Open States answered HTTP %d for page %d, waiting %ds (retry %d)", resp.status_code, page, wait, attempt + 1)
            time.sleep(wait)
        if resp is None:
            log.error("Open States page %d never answered", page)
            return out, False
        try:
            resp.raise_for_status()
        except Exception as exc:
            log.error("Open States page %d error: %s", page, exc)
            return out, False
        data = resp.json()
        bills = data.get("results", [])
        out.extend(bills)
        max_page = (data.get("pagination") or {}).get("max_page") or page
        if page % 10 == 0 or page >= max_page:
            log.info("page %d of %d: %d bills so far", page, max_page, len(out))
        if not bills or page >= max_page:
            return out, True
        time.sleep(PAUSE)
    return out, True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_KEY"])

    st = sb.table("states").select("id").eq("abbreviation", "WA").execute().data or []
    if len(st) != 1:
        log.error("Expected one Washington state row")
        return 1
    officials = (sb.table("officials").select("id,official_name,office_title,district")
                 .eq("level", "state").eq("state_id", st[0]["id"]).eq("is_active", True).limit(1000).execute().data or [])
    match = build_matcher(officials)
    log.info("%d active state officials to match sponsors against", len(officials))

    bills, complete = fetch_bills(os.environ["OPENSTATES_API_KEY"])
    log.info("Read %d bills", len(bills))

    rows: dict[tuple, dict] = {}
    unmatched: dict[str, int] = {}
    kinds = {"primary": 0, "cosponsor": 0}
    shape_logged = False
    for b in bills:
        for sp in b.get("sponsorships") or []:
            person = sp.get("person")
            if sp.get("entity_type") != "person" or not person:
                continue
            role = person.get("current_role") or {}
            chamber = role.get("org_classification")
            oid = match(person.get("name") or sp.get("name") or "", chamber, role.get("district"))
            if not oid:
                key = f'{sp.get("name")} ({chamber} {role.get("district")})'
                unmatched[key] = unmatched.get(key, 0) + 1
                continue
            kind = "primary" if (sp.get("primary") or sp.get("classification") == "primary") else "cosponsor"
            kinds[kind] += 1
            ident = (b.get("identifier") or "").strip()
            rows[(oid, ident, SESSION)] = {
                "official_id": oid, "bill_name": ident, "bill_title": (b.get("title") or "").strip() or None,
                "session": SESSION, "sponsorship": kind, "introduced_date": date_only(b.get("first_action_date")),
                "latest_action": b.get("latest_action_description"),
                "latest_action_date": date_only(b.get("latest_action_date")), "source_url": b.get("openstates_url"),
            }
            if not shape_logged:
                log.info("sample sponsorship: %s", {k: sp.get(k) for k in ("name", "entity_type", "primary", "classification")}
                         | {"role": role})
                shape_logged = True

    log.info("%d sponsorship rows matched to profiles (%s)", len(rows), kinds)
    if unmatched:
        top = sorted(unmatched.items(), key=lambda kv: -kv[1])[:25]
        log.info("%d sponsor names not matched to a current legislator (skipped), top: %s", len(unmatched), top)
    for r in list(rows.values())[:6]:
        log.info("    %s | %s | %s | %s", r["bill_name"], r["sponsorship"], r["latest_action_date"], (r["bill_title"] or "")[:70])

    if args.dry_run:
        log.info("=== dry run, nothing written ===")
        return 0 if complete else 1
    batch = list(rows.values())
    for i in range(0, len(batch), 200):
        sb.table("bill_sponsorships").upsert(batch[i:i + 200], on_conflict="official_id,bill_name,session").execute()
    log.info("=== saved %d rows ===", len(batch))
    if not complete:
        log.error("Open States stopped early (rate limit?), so this run is PARTIAL. Re-run later; saved rows are safe.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
