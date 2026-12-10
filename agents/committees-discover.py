#!/usr/bin/env python3
"""
committees-discover.py

Read-only. Shows what three public sources say about committee membership so the real sync can be built from
verified fields. Writes nothing and needs no secrets.

  federal  - the unitedstates/congress-legislators project (current members and committee membership)
  state    - the Washington Legislature web services (active committees and one committee's members)
  city     - Seattle's Legistar (members of each active council committee, with chair titles)

Usage:  python agents/committees-discover.py
"""

from __future__ import annotations

import json
import logging
import sys

import time

import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(message)s")
log = logging.getLogger(__name__)

CL = "https://unitedstates.github.io/congress-legislators/"
WSL = "https://wslwebservices.leg.wa.gov/CommitteeService.asmx/"
LEGISTAR = "https://webapi.legistar.com/v1/seattle"
USER_AGENT = "CommuneUSA/1.0 (nonpartisan civic data; https://communeusa.com)"


def get(url: str, params: dict | None = None, as_json: bool = False):
    r = None
    for attempt in range(4):
        try:
            r = requests.get(url, params=params, timeout=90, headers={"User-Agent": USER_AGENT})
        except requests.RequestException as exc:
            log.warning("GET %s failed: %s", url, exc)
            return None
        if r.status_code != 403:
            break
        log.warning("GET %s -> HTTP 403, waiting before retry %d", url, attempt + 1)
        time.sleep(15 * (attempt + 1))
    log.info("GET %s %s -> HTTP %d (%d bytes)", url, params or "", r.status_code, len(r.content))
    if r.status_code != 200:
        log.warning("    body: %s", r.text[:200])
        return None
    return r.json() if as_json else r.text


def federal() -> None:
    log.info("=== federal (congress-legislators) ===")
    legs = get(CL + "legislators-current.json", as_json=True)
    members = get(CL + "committee-membership-current.json", as_json=True)
    committees = get(CL + "committees-current.json", as_json=True)
    if not (legs and members and committees):
        return
    names = {c["thomas_id"]: c["name"] for c in committees}
    sub = {}
    for c in committees:
        for s in c.get("subcommittees", []) or []:
            sub[c["thomas_id"] + s["thomas_id"]] = f'{c["name"]} / {s["name"]}'
    wa = [l for l in legs if l["terms"][-1]["state"] == "WA"]
    log.info("%d current Washington members of Congress", len(wa))
    for l in wa:
        t = l["terms"][-1]
        bio = l["id"]["bioguide"]
        mine = []
        for code, ms in members.items():
            for m in ms:
                if m.get("bioguide") == bio:
                    mine.append(f'{names.get(code) or sub.get(code) or code}' + (f' ({m["title"]})' if m.get("title") else ""))
        log.info("    %s | %s | district=%s | bioguide=%s | %d assignments", l["name"]["official_full"], t["type"],
                 t.get("district"), bio, len(mine))
        for c in mine[:8]:
            log.info("        %s", c)


def state() -> None:
    log.info("=== state (WA Legislature web services) ===")
    xml = get(WSL + "GetActiveCommittees")
    if xml:
        log.info("first 1500 chars:\n%s", xml[:1500])
    xml = get(WSL + "GetCommitteeMembers", {"biennium": "2025-26", "agency": "House", "committeeName": "Housing"})
    if xml:
        log.info("one committee's members (first 2500 chars):\n%s", xml[:2500])


def city() -> None:
    log.info("=== city (Seattle Legistar) ===")
    bodies = get(LEGISTAR + "/bodies", as_json=True) or []
    active = [b for b in bodies if b.get("BodyActiveFlag") == 1 and b.get("BodyTypeName") == "Council Committee"]
    log.info("%d active council committees", len(active))
    for b in active:
        recs = get(LEGISTAR + "/officerecords", {
            "$filter": f"OfficeRecordBodyId eq {b['BodyId']} and OfficeRecordEndDate ge datetime'2026-12-09'",
            "$top": 30}, as_json=True) or []
        log.info("  %s (%d members)", b["BodyName"], len(recs))
        for r in recs:
            log.info("      %s | %s | %s", r.get("OfficeRecordFullName"), r.get("OfficeRecordTitle"), r.get("OfficeRecordMemberType"))


def main() -> int:
    federal()
    state()
    city()
    log.info("=== committee discovery done, nothing written ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
