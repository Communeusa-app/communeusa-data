#!/usr/bin/env python3
"""
county-districts-sync.py

Fills `county_districts` from the Census Bureau's relationship files: which 119th congressional districts and
2024 state senate and house districts overlap each Washington county. The county panel uses it to list only the
officials who actually represent part of a county.

Overlaps that are boundary noise (under 0.5% of BOTH the county and the district by land area) are dropped.
Land-area share is NOT used as a cutoff beyond that, because a small share of an urban county can hold many
people (WA-1 is 3.5% of King County's land but a large part of its own district).

Usage
-----
  python agents/county-districts-sync.py --dry-run
  python agents/county-districts-sync.py

Environment: SUPABASE_URL, SUPABASE_SERVICE_KEY
"""

from __future__ import annotations

import argparse
import csv
import io
import logging
import os
import sys

import requests
from supabase import create_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(message)s")
log = logging.getLogger(__name__)

BASE = "https://www2.census.gov/geo/docs/maps-data/data/rel2020/cd-sld/"
SOURCES = [
    ("congress",     "tab20_cd11920_county20_natl.txt",     "CD119_20"),
    ("state_senate", "tab20_sldu202420_county20_natl.txt",  "SLDU2024_20"),
    ("state_house",  "tab20_sldl202420_county20_natl.txt",  "SLDL2024_20"),
]
STATE_FIPS = "53"
NOISE = 0.005


def load(file: str, tag: str) -> list[dict]:
    r = requests.get(BASE + file, timeout=180)
    r.raise_for_status()
    text = r.content.decode("utf-8-sig", errors="replace")
    out = []
    for row in csv.DictReader(io.StringIO(text), delimiter="|"):
        county_geoid = row.get("GEOID_COUNTY_20") or ""
        dist_geoid = row.get(f"GEOID_{tag}") or ""
        if not county_geoid.startswith(STATE_FIPS) or not dist_geoid.startswith(STATE_FIPS):
            continue
        suffix = dist_geoid[len(STATE_FIPS):]
        if not suffix.isdigit() or int(suffix) == 0:
            continue      # placeholder "no district" areas
        part = float(row["AREALAND_PART"] or 0)
        county_area = float(row["AREALAND_COUNTY_20"] or 0)
        dist_area = float(row[f"AREALAND_{tag}"] or 0)
        out.append({
            "county_name": (row.get("NAMELSAD_COUNTY_20") or "").replace(" County", "").strip(),
            "district": int(suffix),
            "share_of_county": part / county_area if county_area else 0.0,
            "share_of_district": part / dist_area if dist_area else 0.0,
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_KEY"])

    st = sb.table("states").select("id").eq("abbreviation", "WA").execute().data or []
    if len(st) != 1:
        log.error("Expected one Washington state row, found %d", len(st))
        return 1
    counties = sb.table("counties").select("id,name").eq("state_id", st[0]["id"]).execute().data or []
    by_name = {c["name"].strip().lower(): c["id"] for c in counties}
    log.info("%d Washington counties in the database", len(counties))

    rows, unmatched = [], set()
    for chamber, file, tag in SOURCES:
        found = load(file, tag)
        kept = [f for f in found if f["share_of_county"] >= NOISE or f["share_of_district"] >= NOISE]
        log.info("%s: %d overlaps in the file, %d kept (%d dropped as boundary noise)",
                 chamber, len(found), len(kept), len(found) - len(kept))
        for f in found:
            if f not in kept:
                log.info("    dropped: district %d in %s County (%.3f%% of county, %.3f%% of district)",
                         f["district"], f["county_name"], f["share_of_county"] * 100, f["share_of_district"] * 100)
        for f in kept:
            cid = by_name.get(f["county_name"].lower())
            if not cid:
                unmatched.add(f["county_name"])
                continue
            rows.append({"county_id": cid, "chamber": chamber, "district": f["district"],
                         "share_of_county": round(f["share_of_county"], 6),
                         "share_of_district": round(f["share_of_district"], 6)})
    if unmatched:
        log.error("Counties in the Census file with no match in the database: %s", sorted(unmatched))

    names = {c["id"]: c["name"] for c in counties}
    for chamber, _, _ in SOURCES:
        log.info("--- %s districts by county ---", chamber)
        per: dict[str, list[int]] = {}
        for r in rows:
            if r["chamber"] == chamber:
                per.setdefault(names[r["county_id"]], []).append(r["district"])
        for name in sorted(per):
            log.info("    %-14s %s", name, sorted(per[name]))
    log.info("%d rows to save (%d counties)", len(rows), len({r["county_id"] for r in rows}))

    if unmatched:
        return 1
    if args.dry_run:
        log.info("=== dry run, nothing written ===")
        return 0
    ids = [c["id"] for c in counties]
    sb.table("county_districts").delete().in_("county_id", ids).execute()
    for i in range(0, len(rows), 200):
        sb.table("county_districts").insert(rows[i:i + 200]).execute()
    log.info("=== saved %d rows ===", len(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
