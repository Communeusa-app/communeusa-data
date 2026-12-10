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
USER_AGENT = "CommuneUSA/1.0 (nonpartisan civic data; https://communeusa.com)"
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s")
log = logging.getLogger("legistar-discover")


def get(client: str, path: str, params: dict | None = None):
    url = f"{BASE}/{client}/{path}"
    resp = None
    for attempt in range(4):
        try:
            resp = requests.get(url, params=params, timeout=60,
                                headers={"Accept": "application/json", "User-Agent": USER_AGENT})
        except Exception as exc:
            log.error("GET %s failed: %s", path, exc)
            return None
        log.info("GET /%s %s -> HTTP %d", path, params or "", resp.status_code)
        if resp.status_code != 403:
            break
        log.warning("    403, waiting before retry %d", attempt + 1)
        time.sleep(15 * (attempt + 1))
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


def probe_votes(c: str) -> int:
    """Where does Seattle keep how each member voted? Looks at every history row of recently decided bills,
    then asks the votes endpoint directly for agenda items, ignoring the roll-call flag."""
    decided = get(c, "matters", {"$top": 6, "$orderby": "MatterPassedDate desc",
                                  "$filter": "MatterPassedDate ne null and (MatterTypeName eq 'Ordinance (Ord)' or MatterTypeName eq 'Council Bill (CB)' or MatterTypeName eq 'Resolution (Res)')"}) or []
    for m in decided:
        mid = m.get("MatterId")
        log.info("==== %s | %s | status=%s | passed=%s | %s", m.get("MatterFile"), m.get("MatterTypeName"),
                 m.get("MatterStatusName"), (m.get("MatterPassedDate") or "")[:10], (m.get("MatterTitle") or "")[:70])
        hist = get(c, f"matters/{mid}/histories") or []
        for h in hist:
            log.info("    %s | %s | %s | passed=%s | rollcall=%s | tally=%s | mover=%s | event=%s",
                     (h.get("MatterHistoryActionDate") or "")[:10], h.get("MatterHistoryActionBodyName"),
                     h.get("MatterHistoryActionName"), h.get("MatterHistoryPassedFlagName"),
                     h.get("MatterHistoryRollCallFlag"), h.get("MatterHistoryTally"),
                     h.get("MatterHistoryMoverName"), h.get("MatterHistoryEventId"))
        tried = 0
        for h in hist:
            ev = h.get("MatterHistoryEventId")
            if not ev or tried >= 2:
                continue
            items = get(c, f"events/{ev}/eventitems") or []
            item = next((i for i in items if i.get("EventItemMatterId") == mid), None)
            if not item:
                log.info("    event %s has no agenda item for this matter", ev)
                continue
            tried += 1
            log.info("    event item %s: passed=%s rollcall=%s tally=%s",
                     item.get("EventItemId"), item.get("EventItemPassedFlagName"),
                     item.get("EventItemRollCallFlag"), item.get("EventItemTally"))
            votes = get(c, f"eventitems/{item['EventItemId']}/votes") or []
            log.info("    votes endpoint returned %d rows", len(votes))
            for v in votes:
                log.info("        %s: %s", v.get("VotePersonName"), v.get("VoteValueName"))
            if votes:
                show("    vote record", votes[0], 700)
    log.info("=== vote probe done, nothing written ===")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["votes"], default=None, help="run just the vote probe")
    ap.add_argument("--client", default="seattle")
    ap.add_argument("--matters", type=int, default=6)
    args = ap.parse_args()
    c = args.client
    if args.only == "votes":
        return probe_votes(c)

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

    # --- Pass 2: council members, council bills, and where votes live -----------------------------------
    recs = get(c, "officerecords", {"$filter": "OfficeRecordBodyId eq 138", "$orderby": "OfficeRecordStartDate desc", "$top": 25})
    if recs:
        show("office record sample", recs[0], 900)
        log.info("Most recent City Council office records:")
        for r in recs:
            log.info("    person=%s title=%s start=%s end=%s",
                     r.get("OfficeRecordFullName"), r.get("OfficeRecordTitle"),
                     (r.get("OfficeRecordStartDate") or "")[:10], (r.get("OfficeRecordEndDate") or "")[:10])

    types = get(c, "mattertypes")
    if types:
        log.info("Matter types: %s", [(t.get("MatterTypeId"), t.get("MatterTypeName")) for t in types])

    bills = get(c, "matters", {"$top": 5, "$orderby": "MatterIntroDate desc",
                               "$filter": "MatterTypeName eq 'Council Bill (CB)'"})
    for m in bills or []:
        mid = m.get("MatterId")
        sp = get(c, f"matters/{mid}/sponsors") or []
        hist = get(c, f"matters/{mid}/histories") or []
        log.info("COUNCIL BILL %s | %s | status=%s | body=%s | passed=%s | sponsors=%s | %d history rows | %s",
                 m.get("MatterFile"), (m.get("MatterIntroDate") or "")[:10], m.get("MatterStatusName"),
                 m.get("MatterBodyName"), (m.get("MatterPassedDate") or "")[:10],
                 [x.get("MatterSponsorName") for x in sp], len(hist), (m.get("MatterTitle") or "")[:80])
        for h in hist[:3]:
            show("  history row", h, 1500)

    # Housing legislation, to see how it is labelled.
    housing = get(c, "matters", {"$top": 5, "$orderby": "MatterIntroDate desc",
                                 "$filter": "substringof('housing', MatterTitle) eq true"})
    for m in housing or []:
        log.info("HOUSING %s | %s | %s | %s | %s", m.get("MatterFile"), (m.get("MatterIntroDate") or "")[:10],
                 m.get("MatterTypeName"), m.get("MatterStatusName"), (m.get("MatterTitle") or "")[:90])

    # Votes: look at the most recent City Council meetings and their agenda items.
    events = get(c, "events", {"$filter": "EventBodyId eq 138 and EventDate lt datetime'2026-12-05'",
                               "$orderby": "EventDate desc", "$top": 4})
    found_votes = False
    for ev in events or []:
        log.info("EVENT %s | %s | %s | agenda status=%s minutes status=%s",
                 ev.get("EventId"), (ev.get("EventDate") or "")[:10], ev.get("EventBodyName"),
                 ev.get("EventAgendaStatusName"), ev.get("EventMinutesStatusName"))
        items = get(c, f"events/{ev['EventId']}/eventitems") or []
        log.info("    %d agenda items", len(items))
        if items:
            show("    event item sample", items[0], 1500)
        for it in items:
            if it.get("EventItemRollCallFlag") == 1 and it.get("EventItemMatterId"):
                votes = get(c, f"eventitems/{it['EventItemId']}/votes") or []
                log.info("    ROLL CALL item %s matter %s (%s) passed=%s: %d votes",
                         it.get("EventItemId"), it.get("EventItemMatterId"), it.get("EventItemMatterFile"),
                         it.get("EventItemPassedFlagName"), len(votes))
                for v in votes:
                    log.info("        %s: %s", v.get("VotePersonName"), v.get("VoteValueName"))
                if votes:
                    show("    vote record", votes[0], 900)
                    found_votes = True
                    break
        if found_votes:
            break
    if not found_votes:
        log.warning("No roll call votes found in the last 4 council meetings.")

    log.info("=== discovery done, nothing written ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
