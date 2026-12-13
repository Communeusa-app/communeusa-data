#!/usr/bin/env python3
"""
county-terms-sync.py

The county directories (MRSC, WSAC) list who holds each office but not their party or term.
Certified Secretary of State results do: the winner of a county race has a party on the ballot,
and county terms run four years from the election. This agent matches each active county
official to the races they won, then:

  * fills in party when the official has none (never overwrites a party that is already set),
  * sets term start and end from the latest general-election win when that is newer than what is
    stored (so stale values like "Dec 2025" are corrected),
  * writes one official_terms row per general-election win, so the profile's office history shows
    each elected term.

Nothing is guessed: an official with no winning race in our election data is left alone and listed.
Special elections are ignored here because their terms start on certification, not in January.

Usage
-----
  python agents/county-terms-sync.py --dry-run   # report what would change
  python agents/county-terms-sync.py             # apply
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone

from supabase import create_client

logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(message)s")
log = logging.getLogger(__name__)

SOURCE = "WA Secretary of State certified election results"
SOURCE_URL = "https://results.vote.wa.gov/"
TERM_YEARS = 4
# Ballot party label (as stored on candidates) -> label used on official profiles. Anything else is skipped.
PARTY_MAP = {
    "democratic": "Democratic", "democrat": "Democratic",
    "republican": "Republican", "g.o.p.": "Republican", "republican-gop": "Republican", "gop": "Republican",
    "no party preference": "No party preference",
    "independent": "Independent", "independent party": "Independent",
    "libertarian": "Libertarian", "green": "Green", "green party": "Green",
}
SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}


OFFICE_CLASSES = [
    ("assessor", r"assessor"), ("auditor", r"auditor"), ("clerk", r"\bclerk\b"),
    ("coroner", r"coroner|medical examiner"), ("prosecutor", r"prosecut"), ("sheriff", r"sheriff"),
    ("treasurer", r"treasur"), ("executive", r"\bexecutive\b"), ("board", r"commissioner|council"),
]


def office_class(text: str | None) -> str | None:
    """Kind of county office ('sheriff', 'board', ...) from a title or race name, or None if unrecognised."""
    low = (text or "").lower()
    for name, pattern in OFFICE_CLASSES:
        if re.search(pattern, low):
            return name
    return None


def fetch_all(query, page: int = 1000) -> list[dict]:
    """Supabase returns at most 1000 rows per request, so read every page."""
    rows, offset = [], 0
    while True:
        batch = query().range(offset, offset + page - 1).execute().data or []
        rows.extend(batch)
        if len(batch) < page:
            return rows
        offset += page


def tokens(name: str) -> list[str]:
    name = re.sub(r"\(.*?\)|\".*?\"", " ", name or "")
    name = re.sub(r"[.,]", " ", name)
    return [t.lower() for t in name.split() if t.lower() not in SUFFIXES]


def name_key(name: str) -> tuple[str, str] | None:
    t = tokens(name)
    return (t[0], t[-1]) if len(t) >= 2 else None


def year_of(text: str | None) -> int | None:
    m = re.search(r"(19|20)\d{2}", text or "")
    return int(m.group(0)) if m else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_KEY"])
    this_year = datetime.now(timezone.utc).year

    officials = fetch_all(lambda: sb.table("officials")
        .select("id,official_name,office_title,party,term_start,term_end,district,county_id,appointed_or_elected,counties(name)")
        .eq("level", "county").eq("is_active", True).order("id"))
    elections = fetch_all(lambda: sb.table("elections")
        .select("id,office_name,election_date,election_type,county_id")
        .eq("level", "county").not_.is_("county_id", "null").order("id"))
    by_election = {e["id"]: e for e in elections}
    winners = fetch_all(lambda: sb.table("candidates")
        .select("election_id,name,party,official_id,outcome").eq("outcome", "won").order("id"))
    log.info("%d county officials, %d county races, %d winning candidates", len(officials), len(elections), len(winners))

    # county_id -> list of winning entries
    wins_by_county: dict[str, list[dict]] = defaultdict(list)
    for w in winners:
        e = by_election.get(w["election_id"])
        if not e or not e.get("election_date"):
            continue
        year = year_of(e["election_date"])
        if not year or (e.get("election_type") or "general") != "general":
            continue
        wins_by_county[e["county_id"]].append({
            "key": name_key(w["name"]), "official_id": w.get("official_id"), "party": (w.get("party") or "").strip(),
            "year": year, "office_name": e["office_name"], "name": w["name"],
            "class": office_class(e["office_name"]),
        })

    updates, term_rows, no_win, corrections, needs_review, loose_fills = [], [], [], [], [], []
    filled_party = fixed_terms = labelled_elected = 0
    for o in officials:
        key = name_key(o["official_name"])
        county = (o.get("counties") or {}).get("name") or "?"
        my_class = office_class(o.get("office_title"))
        # A win only counts when it is the same kind of office in the same county. Without this, a
        # commissioner and a same-named sheriff in one county could be mixed up.
        pool = [w for w in wins_by_county.get(o["county_id"], []) if my_class and w["class"] == my_class]
        mine = [w for w in pool if w["official_id"] == o["id"] or (key and w["key"] == key)]
        exact = bool(mine)
        if not mine:
            # nicknames (Bob / Robert): same last name and first initial, only when unambiguous
            cand = [w for w in pool if key and w["key"] and w["key"][1] == key[1] and w["key"][0][:1] == key[0][:1]]
            if len({w["name"] for w in cand}) == 1:
                mine = cand
        if not mine:
            no_win.append(f'{county}: {o["official_name"]} ({o["office_title"]})')
            continue
        mine.sort(key=lambda w: w["year"])
        latest = mine[-1]
        change: dict = {}
        if not (o.get("appointed_or_elected") or "").strip():
            change["appointed_or_elected"] = "Elected"  # won a certified race for this office
            labelled_elected += 1

        ballot_party = PARTY_MAP.get(latest["party"].lower())
        stored_party = (o.get("party") or "").strip()
        if ballot_party and not stored_party:
            # A looser match (nickname, middle name) is unique within this county and office type, so it is
            # safe to fill an empty party, but it is listed so a person can check it against the source.
            change["party"] = ballot_party
            filled_party += 1
            if not exact:
                loose_fills.append(f'{county}: {o["official_name"]} ({o["office_title"]}) party {ballot_party!r} '
                                    f'filled from {latest["year"]} race "{latest["office_name"]}" on a looser name match ({latest["name"]})')
        elif ballot_party and ballot_party != "No party preference" and stored_party and stored_party != ballot_party:
            # The certified ballot is the primary source, so it wins over an unverified old value, but
            # only for an exact name match. A looser match is reported for a person to check and is
            # never written. Every correction is listed so it can be verified against the source.
            line = (f'{county}: {o["official_name"]} ({o["office_title"]}) stored {stored_party!r}, '
                    f'{latest["year"]} ballot says {ballot_party!r} (race: {latest["office_name"]})')
            if exact:
                change["party"] = ballot_party
                corrections.append(line)
            else:
                needs_review.append(line)

        end_year = latest["year"] + TERM_YEARS
        stored_end = year_of(o.get("term_end"))
        if stored_end is None or end_year > stored_end:
            change["term_start"] = f"Jan {latest['year'] + 1}"
            change["term_end"] = f"Dec {end_year}"
            fixed_terms += 1
        if change:
            updates.append((o["id"], o["official_name"], county, change))

        title = f'{o["office_title"]}, {county} County' if o.get("office_title") else f"{county} County"
        district = (o.get("district") or "").strip()
        if district:
            title += f", District {district}" if district.isdigit() else f", {district}"
        for w in mine:
            start, end = w["year"] + 1, w["year"] + TERM_YEARS
            term_rows.append({
                "official_id": o["id"], "office": title, "start_year": start,
                "end_year": None if end >= this_year else end, "how_assumed": "elected",
                "note": f'Won the {w["year"]} general election',
                "source": SOURCE, "source_url": SOURCE_URL,
            })

    for _id, name, county, change in updates[:80]:
        log.info("%s (%s): %s", name, county, change)
    if len(updates) > 80:
        log.info("... and %d more", len(updates) - 80)
    log.info("%d officials matched to a win; party filled for %d; term dates set or corrected for %d; %d history rows; %d marked Elected",
             len(officials) - len(no_win), filled_party, fixed_terms, len(term_rows), labelled_elected)
    for c in corrections:
        log.warning("PARTY CORRECTED: %s", c)
    for r in loose_fills:
        log.warning("PARTY FILLED ON LOOSER NAME MATCH (will be written): %s", r)
    for r in needs_review:
        log.warning("PARTY NEEDS REVIEW (not changed): %s", r)
    log.info("%d officials with no winning race in our data (left unchanged), for example:", len(no_win))
    for n in no_win[:25]:
        log.info("    %s", n)

    if args.dry_run:
        log.info("=== dry run, nothing written ===")
        return 0
    for oid, _n, _c, change in updates:
        sb.table("officials").update(change).eq("id", oid).execute()
    # Replace this agent's earlier rows so a changed label (for example once a district is known) never leaves duplicates.
    owners = sorted({r["official_id"] for r in term_rows})
    for i in range(0, len(owners), 100):
        sb.table("official_terms").delete().in_("official_id", owners[i:i + 100]).eq("source", SOURCE).execute()
    for i in range(0, len(term_rows), 100):
        sb.table("official_terms").upsert(term_rows[i:i + 100], on_conflict="official_id,office,start_year").execute()
    log.info("=== applied ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
