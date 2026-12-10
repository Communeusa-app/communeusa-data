#!/usr/bin/env python3
"""
city-legislation-sync.py

Syncs a city council's legislation, sponsors and member votes from its Legistar API into
`city_legislation`, `city_legislation_sponsors` and `city_votes` (see migrations/add_city_legislation.sql).

Only Council Bills, Ordinances and Resolutions are kept. Information items, appointments, clerk files and
agenda calendars are skipped. A vote is recorded for each motion (history row) that has a result, and keeps the
motion name ("pass", "pass as amended", "postponed") so a vote to postpone is never shown as a vote to pass.

Members are linked to profiles by name, among that city's officials (including former ones). Anyone without a
profile is still stored by name, with no link.

Usage
-----
  python agents/city-legislation-sync.py --dry-run
  python agents/city-legislation-sync.py

Environment: SUPABASE_URL, SUPABASE_SERVICE_KEY
Optional:    LEGISTAR_CLIENT (seattle), LEGISTAR_CITY (Seattle), LEGISTAR_SINCE (2025-01-01), LEGISTAR_PAUSE (0.4)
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

BASE = "https://webapi.legistar.com/v1"
CLIENT = os.environ.get("LEGISTAR_CLIENT", "seattle")
CITY = os.environ.get("LEGISTAR_CITY", "Seattle")
SINCE = os.environ.get("LEGISTAR_SINCE", "2025-01-01")
PAUSE = float(os.environ.get("LEGISTAR_PAUSE", "0.4"))
TYPES = ["Council Bill (CB)", "Ordinance (Ord)", "Resolution (Res)"]
PAGE = 500
PLACEHOLDER_SPONSORS = {"no sponsor required", "none"}
SKIP_VOTE_VALUES = {"NonMember-NV"}   # listed on the roll but not a member of that body; carries no information

USER_AGENT = "CommuneUSA/1.0 (nonpartisan civic data; https://communeusa.com)"
_session = requests.Session()
_session.headers["Accept"] = "application/json"
_session.headers["User-Agent"] = USER_AGENT


def api(path: str, params: dict | None = None) -> list | None:
    for attempt in range(4):
        try:
            r = _session.get(f"{BASE}/{CLIENT}/{path}", params=params, timeout=60)
        except requests.RequestException as exc:
            log.warning("GET %s failed (%s), retry %d", path, exc, attempt + 1)
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code == 200:
            time.sleep(PAUSE)
            try:
                return r.json()
            except ValueError:
                return None
        if r.status_code in (403, 429, 500, 502, 503):
            # Legistar's front door sometimes answers 403 for a moment; wait and ask again before giving up
            log.warning("GET %s -> HTTP %d, retry %d", path, r.status_code, attempt + 1)
            time.sleep(15 * (attempt + 1))
            continue
        log.warning("GET %s -> HTTP %d", path, r.status_code)
        return None
    return None


def norm(name: str) -> str:
    """Lowercase, letters and spaces only, single-spaced: 'Alexis  Mercedes Rinck' -> 'alexis mercedes rinck'."""
    return " ".join(re.sub(r"[^a-z ]", " ", (name or "").lower()).split())


def build_matcher(officials: list[dict]):
    full: dict[str, list[dict]] = {}
    short: dict[str, list[dict]] = {}
    for o in officials:
        n = norm(o["official_name"])
        if not n:
            continue
        full.setdefault(n, []).append(o)
        parts = n.split()
        short.setdefault(f"{parts[0][0]} {parts[-1]}", []).append(o)

    def match(name: str) -> str | None:
        n = norm(name)
        hits = full.get(n, [])
        if not hits and n:
            parts = n.split()
            hits = short.get(f"{parts[0][0]} {parts[-1]}", [])
        if len(hits) > 1:      # prefer the active record when a name appears twice
            active = [h for h in hits if h.get("is_active")]
            hits = active if len(active) == 1 else hits
        return hits[0]["id"] if len(hits) == 1 else None
    return match


def date_only(v: str | None) -> str | None:
    return (v or "")[:10] or None


def fetch_matters() -> list[dict]:
    type_filter = " or ".join(f"MatterTypeName eq '{t}'" for t in TYPES)
    flt = f"MatterIntroDate ge datetime'{SINCE}' and ({type_filter})"
    out: list[dict] = []
    skip = 0
    while True:
        rows = api("matters", {"$filter": flt, "$orderby": "MatterId", "$top": PAGE, "$skip": skip})
        if rows is None:
            raise RuntimeError(f"Could not read matters at offset {skip}")
        out.extend(rows)
        if len(rows) < PAGE:
            return out
        skip += PAGE


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="only process the first N matters (testing)")
    args = ap.parse_args()
    sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_KEY"])

    munis = sb.table("municipalities").select("id,name").ilike("name", CITY).execute().data or []
    if len(munis) != 1:
        log.error("Expected one municipality named %s, found %d", CITY, len(munis))
        return 1
    muni_id = munis[0]["id"]
    officials = (sb.table("officials").select("id,official_name,is_active")
                 .eq("level", "city").eq("municipality_id", muni_id).execute().data or [])
    match = build_matcher(officials)
    log.info("%s: %d city officials on file (current and former) to match names against", CITY, len(officials))

    matters = fetch_matters()
    if args.limit:
        matters = matters[:args.limit]
    log.info("%d %s matters introduced since %s", len(matters), "/".join(t.split("(")[-1].rstrip(")") for t in TYPES), SINCE)

    legislation, sponsors, votes = [], [], []
    unmatched: dict[str, int] = {}
    event_cache: dict[int, list] = {}
    incomplete = False

    for i, m in enumerate(matters, 1):
        mid = m["MatterId"]
        legislation.append({
            "municipality_id": muni_id, "matter_id": mid, "file_number": (m.get("MatterFile") or "").strip(),
            "matter_type": m.get("MatterTypeName"), "title": (m.get("MatterTitle") or m.get("MatterName") or "").strip(),
            "status": m.get("MatterStatusName"), "body_name": m.get("MatterBodyName"),
            "intro_date": date_only(m.get("MatterIntroDate")), "passed_date": date_only(m.get("MatterPassedDate")),
            "enactment_number": m.get("MatterEnactmentNumber"),
            "source_url": f"https://{CLIENT}.legistar.com/LegislationDetail.aspx?ID={mid}&GUID={m.get('MatterGuid')}",
        })
        sp = api(f"matters/{mid}/sponsors")
        hist = api(f"matters/{mid}/histories")
        if sp is None or hist is None:
            incomplete = True
            log.warning("Skipping sponsors/votes for %s (API error)", m.get("MatterFile"))
            continue
        for s in sp:
            nm = (s.get("MatterSponsorName") or "").strip()
            if nm and nm.lower() not in PLACEHOLDER_SPONSORS:
                oid = match(nm)
                if not oid:
                    unmatched[nm] = unmatched.get(nm, 0) + 1
                sponsors.append({"matter_id": mid, "official_id": oid, "sponsor_name": nm,
                                 "position": s.get("MatterSponsorSequence") or 0})
        for h in hist:
            ev = h.get("MatterHistoryEventId")
            if not ev or not h.get("MatterHistoryPassedFlagName"):
                continue          # only motions with a result carry votes
            if ev not in event_cache:
                event_cache[ev] = api(f"events/{ev}/eventitems") or []
            item = next((x for x in event_cache[ev] if x.get("EventItemMatterId") == mid
                         and x.get("EventItemPassedFlagName")), None)
            if not item:
                continue
            for v in api(f"eventitems/{item['EventItemId']}/votes") or []:
                nm = (v.get("VotePersonName") or "").strip()
                if not nm or (v.get("VoteValueName") or "") in SKIP_VOTE_VALUES:
                    continue
                oid = match(nm)
                if not oid:
                    unmatched[nm] = unmatched.get(nm, 0) + 1
                votes.append({"matter_id": mid, "official_id": oid, "person_name": nm,
                              "vote": v.get("VoteValueName") or "Unknown", "motion": h.get("MatterHistoryActionName"),
                              "body_name": h.get("MatterHistoryActionBodyName"),
                              "action_date": date_only(h.get("MatterHistoryActionDate")),
                              "result": h.get("MatterHistoryPassedFlagName"), "history_id": h["MatterHistoryId"]})
        if i % 50 == 0:
            log.info("%d / %d matters read: %d sponsors, %d votes so far", i, len(matters), len(sponsors), len(votes))

    log.info("Read %d matters, %d sponsor rows, %d vote rows", len(legislation), len(sponsors), len(votes))
    by_vote: dict[str, int] = {}
    for v in votes:
        by_vote[v["vote"]] = by_vote.get(v["vote"], 0) + 1
    log.info("Vote values: %s", by_vote)
    if unmatched:
        log.info("Names with no matching profile (stored by name only): %s",
                 sorted(unmatched.items(), key=lambda kv: -kv[1])[:25])
    for r in legislation[:5]:
        log.info("    %s | %s | %s | %s", r["file_number"], r["status"], r["matter_type"], r["title"][:80])

    if args.dry_run:
        log.info("=== dry run, nothing written ===")
        return 1 if incomplete else 0

    ids: dict[int, str] = {}
    for i in range(0, len(legislation), 200):
        res = sb.table("city_legislation").upsert(legislation[i:i + 200], on_conflict="municipality_id,matter_id").execute()
        for row in res.data or []:
            ids[row["matter_id"]] = row["id"]

    def attach(rows: list[dict], table: str, conflict: str) -> int:
        keys = conflict.split(",")
        unique: dict[tuple, dict] = {}
        for r in rows:
            lid = ids.get(r.pop("matter_id"))
            if lid:
                row = {**r, "legislation_id": lid}
                unique[tuple(row[k] for k in keys)] = row     # one row per conflict key; Postgres rejects repeats in a batch
        if len(unique) < len(rows):
            log.info("%s: dropped %d repeated rows", table, len(rows) - len(unique))
        out = list(unique.values())
        for i in range(0, len(out), 200):
            sb.table(table).upsert(out[i:i + 200], on_conflict=conflict).execute()
        return len(out)

    n_sp = attach(sponsors, "city_legislation_sponsors", "legislation_id,sponsor_name")
    n_v = attach(votes, "city_votes", "legislation_id,history_id,person_name")
    log.info("=== saved %d legislation, %d sponsor rows, %d vote rows ===", len(ids), n_sp, n_v)
    if incomplete:
        log.error("Some items were skipped because the API errored. Re-run to fill them in.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
