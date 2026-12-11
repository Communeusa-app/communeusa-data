#!/usr/bin/env python3
"""
committees-sync.py

Saves committee and subcommittee assignments for Washington's current officials.

  federal  - unitedstates/congress-legislators (committee-membership-current.json), role as listed (Chair,
             Ranking Member, Vice Chair, Ex Officio)
  state    - Washington Legislature web services (GetActiveCommittees, GetCommitteeMembers); no role is
             published in the member list, so none is saved

Members are matched to existing officials by chamber, district and last name, the same way the sponsorship
sync does. Anyone who cannot be matched is listed and skipped. For each matched official the saved list for
that source is replaced, so a member who left a committee disappears. If a source cannot be read in full, that
source is left alone and the run exits with an error.

Usage:  python agents/committees-sync.py [--dry-run]
Needs SUPABASE_URL and SUPABASE_SERVICE_KEY (matching reads the officials table, even for --dry-run).
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import time
import xml.etree.ElementTree as ET

import requests
from supabase import create_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(message)s")
log = logging.getLogger("committees-sync")

USER_AGENT = "CommuneUSA/1.0 (nonpartisan civic data; https://communeusa.com)"
CL = "https://unitedstates.github.io/congress-legislators/"
WSL = "https://wslwebservices.leg.wa.gov/CommitteeService.asmx/"
NS = {"w": "http://WSLWebServices.leg.wa.gov/"}
BIENNIUM = os.environ.get("COMMITTEE_BIENNIUM", "2025-26")
STATE_ABBR = os.environ.get("COMMITTEE_STATE", "WA")
SRC_FED = "congress-legislators"
SRC_STATE = "WA Legislature"
PAUSE = 0.3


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


def get(url: str, params: dict | None = None):
    for attempt in range(4):
        try:
            r = requests.get(url, params=params, timeout=90, headers={"User-Agent": USER_AGENT})
        except requests.RequestException as exc:
            log.warning("GET %s failed (%s), retry %d", url, exc, attempt + 1)
            time.sleep(10 * (attempt + 1))
            continue
        if r.status_code == 200:
            return r
        if r.status_code in (403, 429) or r.status_code >= 500:
            log.warning("GET %s -> HTTP %d, retry %d", url, r.status_code, attempt + 1)
            time.sleep(15 * (attempt + 1))
            continue
        log.error("GET %s -> HTTP %d", url, r.status_code)
        return None
    return None


def make_matcher(officials: list[dict], use_district: bool):
    """chamber (+ district for House and state seats) + last name -> official id, or None."""
    def match(name: str, chamber: str | None, district) -> str | None:
        d = to_int(district)
        ln = last_name(name)
        cands = [o for o in officials if chamber_of_title(o["office_title"]) == chamber]
        if use_district and d is not None:
            cands = [o for o in cands if to_int(o.get("district")) == d]
        hits = [o for o in cands if last_name(o["official_name"]) == ln]
        if len(hits) == 1:
            return hits[0]["id"]
        if use_district and len(cands) == 1 and not hits and ln and ln in norm(cands[0]["official_name"]):
            return cands[0]["id"]
        return None
    return match


def federal_rows(officials: list[dict]):
    """Returns (rows keyed by (official_id, committee, subcommittee), complete)."""
    legs_r = get(CL + "legislators-current.json")
    mem_r = get(CL + "committee-membership-current.json")
    com_r = get(CL + "committees-current.json")
    if not (legs_r and mem_r and com_r):
        return {}, False
    legs, members, committees = legs_r.json(), mem_r.json(), com_r.json()
    top = {c["thomas_id"]: c["name"] for c in committees}
    sub = {}
    for c in committees:
        for s in c.get("subcommittees") or []:
            sub[c["thomas_id"] + s["thomas_id"]] = (c["name"], s["name"])
    people = {}
    for l in legs:
        t = l["terms"][-1]
        if t["state"] == STATE_ABBR:
            people[l["id"]["bioguide"]] = (l["name"]["official_full"], "upper" if t["type"] == "sen" else "lower", t.get("district"))
    log.info("%d current %s members of Congress in the source", len(people), STATE_ABBR)
    match = make_matcher(officials, use_district=True)
    rows: dict[tuple, dict] = {}
    unmatched = []
    matched_people = set()
    for bio, (full, chamber, district) in people.items():
        oid = match(full, chamber, district if chamber == "lower" else None)
        if not oid:
            unmatched.append(full)
            continue
        matched_people.add(oid)
    for code, ms in members.items():
        if code in top:
            committee, subcommittee = top[code], ""
        elif code in sub:
            committee, subcommittee = sub[code]
        else:
            continue
        for m in ms:
            p = people.get(m.get("bioguide"))
            if not p:
                continue
            full, chamber, district = p
            oid = match(full, chamber, district if chamber == "lower" else None)
            if not oid:
                continue
            rows[(oid, committee, subcommittee)] = {
                "official_id": oid, "committee": committee, "subcommittee": subcommittee,
                "role": (m.get("title") or None), "source": SRC_FED,
                "source_url": "https://github.com/unitedstates/congress-legislators",
            }
    if unmatched:
        log.warning("federal members with no matching official, skipped: %s", unmatched)
    log.info("federal: %d assignments for %d matched members", len(rows), len(matched_people))
    return rows, True


def state_rows(officials: list[dict]):
    r = get(WSL + "GetActiveCommittees")
    if not r:
        return {}, False
    root = ET.fromstring(r.text)
    committees = []
    for c in root.findall("w:Committee", NS):
        committees.append({
            "name": (c.findtext("w:Name", "", NS) or "").strip(),
            "long": (c.findtext("w:LongName", "", NS) or "").strip(),
            "agency": (c.findtext("w:Agency", "", NS) or "").strip(),
        })
    log.info("%d active state committees", len(committees))
    match = make_matcher(officials, use_district=True)
    rows: dict[tuple, dict] = {}
    unmatched: dict[str, int] = {}
    complete = True
    for c in committees:
        chamber = {"House": "lower", "Senate": "upper"}.get(c["agency"])
        if not chamber:
            log.info("skipping %s committee %s (not House or Senate)", c["agency"] or "unknown", c["name"])
            continue
        mr = get(WSL + "GetCommitteeMembers", {"biennium": BIENNIUM, "agency": c["agency"], "committeeName": c["name"]})
        time.sleep(PAUSE)
        if not mr:
            log.error("could not read members of %s", c["long"])
            complete = False
            continue
        for m in ET.fromstring(mr.text).findall("w:Member", NS):
            name = (m.findtext("w:Name", "", NS) or "").strip()
            district = m.findtext("w:District", "", NS)
            oid = match(name, chamber, district)
            if not oid:
                unmatched[f"{name} ({c['agency']} {district})"] = unmatched.get(f"{name} ({c['agency']} {district})", 0) + 1
                continue
            committee = c["long"] or c["name"]
            rows[(oid, committee, "")] = {
                "official_id": oid, "committee": committee, "subcommittee": "", "role": None,
                "source": SRC_STATE, "source_url": "https://app.leg.wa.gov/ccsl/",
            }
    if unmatched:
        log.info("%d state committee members not matched to a current official (skipped), top: %s",
                 len(unmatched), sorted(unmatched.items(), key=lambda kv: -kv[1])[:20])
    log.info("state: %d assignments for %d members", len(rows), len({k[0] for k in rows}))
    return rows, complete


def save(sb, rows: dict[tuple, dict], source: str) -> int:
    by_official: dict[str, list[dict]] = {}
    for r in rows.values():
        by_official.setdefault(r["official_id"], []).append(r)
    for oid, items in by_official.items():
        sb.table("official_committees").delete().eq("official_id", oid).eq("source", source).execute()
        sb.table("official_committees").insert(items).execute()
    return len(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_KEY"])

    st = sb.table("states").select("id").eq("abbreviation", STATE_ABBR).execute().data or []
    if len(st) != 1:
        log.error("Expected one state row for %s", STATE_ABBR)
        return 1

    def officials_of(level: str) -> list[dict]:
        return (sb.table("officials").select("id,official_name,office_title,district")
                .eq("level", level).eq("state_id", st[0]["id"]).eq("is_active", True).limit(1000).execute().data or [])

    ok = True
    for label, level, fn, source in (("federal", "federal", federal_rows, SRC_FED), ("state", "state", state_rows, SRC_STATE)):
        officials = officials_of(level)
        log.info("=== %s: %d active officials to match against ===", label, len(officials))
        rows, complete = fn(officials)
        for r in list(rows.values())[:5]:
            log.info("    %s | %s | %s", r["committee"][:60], r["subcommittee"][:40], r["role"] or "")
        if not complete:
            log.error("%s source could not be read in full, leaving saved %s committees as they are", label, label)
            ok = False
            continue
        if not rows:
            log.error("%s: nothing matched, not saving", label)
            ok = False
            continue
        if args.dry_run:
            log.info("%s: dry run, nothing written", label)
        else:
            log.info("%s: saved %d assignments", label, save(sb, rows, source))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
