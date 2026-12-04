#!/usr/bin/env python3
"""
legistar-discover.py

Read-only exploration of a city's Legistar API (default: Seattle). Writes NOTHING to the database and needs no
secrets. It prints what the API actually returns (bodies, recent legislation, sponsors, history, votes) so the
real sync can be built from real field names instead of assumptions.

Usage
-----
  python agents/legistar-discover.py
  python agents/legistar-discover.py --client seattle --matters 8
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time

import requests

BASE = "https://webapi.legistar.com/v1"
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s")
log = logging.getLogger("legistar-discover")


def get(client: str, path: str, params: dict | None = None):
    url = f"{BASE}/{client}/{path}"
    try:
        resp = requests.get(url, params=params, timeout=60, headers={"Accept": "application/json"})
    except Exception as exc:
        log.error("GET %s failed: %s", path, exc)
        return None
    log.info("GET /%s %s -> HTTP %d", path, params or "", resp.status_code)
    if resp.status_code != 200:
        log.error("    body: %s", resp.text[:300])
        return None
    time.sleep(0.5)
    try:
        return resp.json()
    except ValueError:
        log.error("    not JSON: %s", resp.text[:300])
        return None


def show(label: str, obj, limit: int = 1800) -> None:
    text = json.dumps(obj, indent=1, default=str)
    log.info("%s:\n%s%s", label, text[:limit], "\n... (truncated)" if len(text) > limit else "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--client", default="seattle")
    ap.add_argument("--matters", type=int, default=6)
    args = ap.parse_args()
    c = args.client

    bodies = get(c, "bodies")
    if bodies is None:
        log.error("Could not read bodies. Stopping.")
        return 1
    log.info("%d bodies:", len(bodies))
    for b in bodies:
        log.info("    id=%s type=%s active=%s name=%s", b.get("BodyId"), b.get("BodyTypeName"), b.get("BodyActiveFlag"), b.get("BodyName"))

    persons = get(c, "persons", {"$top": 400})
    if persons:
        log.info("%d persons returned; sample record keys: %s", len(persons), sorted(persons[0].keys()))
        active = [p for p in persons if p.get("PersonActiveFlag") == 1]
        log.info("%d marked active. Active people:", len(active))
        for p in active[:40]:
            log.info("    id=%s name=%s", p.get("PersonId"), p.get("PersonFullName"))

    matters = get(c, "matters", {"$top": args.matters, "$orderby": "MatterIntroDate desc"})
    if not matters:
        log.error("No matters returned.")
        return 1
    show("First matter (all fields)", matters[0])
    log.info("Recent matters:")
    for m in matters:
        log.info("    id=%s file=%s type=%s status=%s intro=%s | %s",
                 m.get("MatterId"), m.get("MatterFile"), m.get("MatterTypeName"), m.get("MatterStatusName"),
                 (m.get("MatterIntroDate") or "")[:10], (m.get("MatterTitle") or "")[:90])

    for m in matters[:3]:
        mid = m.get("MatterId")
        log.info("---- matter %s (%s) ----", mid, m.get("MatterFile"))
        sponsors = get(c, f"matters/{mid}/sponsors")
        if sponsors is not None:
            log.info("%d sponsors: %s", len(sponsors), [s.get("MatterSponsorName") for s in sponsors])
            if sponsors:
                show("sponsor record", sponsors[0], 800)
        hist = get(c, f"matters/{mid}/histories")
        if hist is not None:
            log.info("%d history rows", len(hist))
            for h in hist[:8]:
                log.info("    %s | %s | action=%s | result=%s | passed=%s | eventitem=%s",
                         (h.get("MatterHistoryActionDate") or "")[:10], h.get("MatterHistoryActionBodyName"),
                         h.get("MatterHistoryActionName"), h.get("MatterHistoryPassedFlagName"),
                         h.get("MatterHistoryPassedFlag"), h.get("MatterHistoryEventId"))
            if hist:
                show("history record", hist[0], 1200)

    # Find a matter that was actually voted on, and print its roll call. A history row names the meeting
    # (MatterHistoryEventId); the meeting's agenda items link back to the matter and carry the votes.
    voted = get(c, "matters", {"$top": 40, "$orderby": "MatterPassedDate desc",
                                "$filter": "MatterPassedDate ne null"})
    done = False
    for m in (voted or [])[:8]:
        mid = m.get("MatterId")
        hist = get(c, f"matters/{mid}/histories") or []
        for h in hist:
            if h.get("MatterHistoryRollCallFlag") != 1 or not h.get("MatterHistoryEventId"):
                continue
            items = get(c, f"events/{h['MatterHistoryEventId']}/eventitems") or []
            item = next((i for i in items if i.get("EventItemMatterId") == mid), None)
            if not item:
                continue
            log.info("---- roll call for %s (%s) at event %s, item %s ----",
                     mid, m.get("MatterFile"), h["MatterHistoryEventId"], item.get("EventItemId"))
            votes = get(c, f"eventitems/{item['EventItemId']}/votes")
            if votes:
                log.info("%d votes:", len(votes))
                for v in votes:
                    log.info("    %s: %s", v.get("VotePersonName"), v.get("VoteValueName"))
                show("vote record", votes[0], 800)
                done = True
                break
        if done:
            break
    if not done:
        log.warning("Did not find a matter with a readable roll call in the 8 most recently passed.")

    log.info("=== discovery done, nothing written ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
