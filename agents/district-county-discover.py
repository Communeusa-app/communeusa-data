#!/usr/bin/env python3
"""
district-county-discover.py

Read-only. Looks for the Census Bureau's relationship files that say which congressional (119th) and state
legislative (2024 upper and lower) districts overlap which counties, and prints what Washington looks like in
each. Writes nothing. Used to build the real sync from verified file names and columns.

Usage:  python agents/district-county-discover.py
"""

from __future__ import annotations

import csv
import io
import logging
import sys

import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(message)s")
log = logging.getLogger(__name__)

DIRS = [
    "https://www2.census.gov/geo/docs/maps-data/data/rel2020/cd-sld/",
    "https://www2.census.gov/geo/docs/maps-data/data/rel2020/cd118-sld/",
]
FILES = {
    "congress (119th)": ["tab20_cd11920_county20_natl.txt"],
    "state senate (SLDU 2024)": ["tab20_sldu202420_county20_natl.txt", "tab20_sldu2024_county20_natl.txt"],
    "state house (SLDL 2024)": ["tab20_sldl202420_county20_natl.txt", "tab20_sldl2024_county20_natl.txt"],
}


def fetch(url: str) -> str | None:
    try:
        r = requests.get(url, timeout=120)
    except requests.RequestException as exc:
        log.warning("    %s -> %s", url, exc)
        return None
    log.info("    %s -> HTTP %d (%d bytes)", url, r.status_code, len(r.content))
    return r.content.decode("utf-8-sig", errors="replace") if r.status_code == 200 else None


def main() -> int:
    found = 0
    for label, names in FILES.items():
        log.info("=== %s ===", label)
        text = None
        for d in DIRS:
            for n in names:
                text = fetch(d + n)
                if text:
                    break
            if text:
                break
        if not text:
            log.warning("No file found for %s", label)
            continue
        found += 1
        reader = csv.DictReader(io.StringIO(text), delimiter="|")
        log.info("columns: %s", reader.fieldnames)
        rows = [r for r in reader]
        county_col = next((c for c in reader.fieldnames if c.startswith("GEOID_COUNTY")), None)
        wa = [r for r in rows if county_col and (r.get(county_col) or "").startswith("53")]
        log.info("%d rows nationally, %d in Washington (county id starts with 53)", len(rows), len(wa))
        for r in wa[:40]:
            log.info("    %s", {k: v for k, v in r.items() if k.startswith(("GEOID", "NAMELSAD", "AREALAND"))})
    log.info("=== discovery done, nothing written (%d of 3 files found) ===", found)
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())
