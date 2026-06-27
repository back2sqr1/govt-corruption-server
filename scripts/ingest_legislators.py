#!/usr/bin/env python3
"""Ingest a real legislator reference dataset.

Source: unitedstates/congress-legislators (CC0, no auth).
  - https://unitedstates.github.io/congress-legislators/legislators-current.json
  - https://unitedstates.github.io/congress-legislators/legislators-historical.json
  - https://unitedstates.github.io/congress-legislators/committee-membership-current.json
  - https://unitedstates.github.io/congress-legislators/committees-current.json

Produces data/real/legislators.csv with columns:
  full_name,first_name,last_name,party,state,chamber,district,
  in_office,start_date,committees

Idempotent / re-runnable: downloads fresh source JSON into a cache dir and
overwrites the output CSV each run. Historical legislators are truncated to
those active since 2012 (the trades data starts 2012) plus all current members.
"""

import csv
import json
import os
import sys
import urllib.request

BASE = "https://unitedstates.github.io/congress-legislators"
URLS = {
    "current": f"{BASE}/legislators-current.json",
    "historical": f"{BASE}/legislators-historical.json",
    "committee_membership": f"{BASE}/committee-membership-current.json",
    "committees": f"{BASE}/committees-current.json",
}

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATA_DIR = os.path.join(ROOT, "data", "real")
CACHE_DIR = os.path.join(DATA_DIR, "_cache_legislators")
OUT_CSV = os.path.join(DATA_DIR, "legislators.csv")

# Keep historical members whose service overlaps the trades window (>= 2012).
MIN_ACTIVE_YEAR = 2012

COLUMNS = [
    "full_name", "first_name", "last_name", "party", "state", "chamber",
    "district", "in_office", "start_date", "committees",
]


def fetch(name, url):
    """Download url to cache, return parsed JSON. Re-runnable (overwrites)."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, f"{name}.json")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "govt-corruption-server/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
        with open(path, "wb") as fh:
            fh.write(raw)
        print(f"  fetched {url} ({len(raw)} bytes)")
    except Exception as exc:  # noqa: BLE001 - fall back to cache if present
        if os.path.exists(path):
            print(f"  WARN fetch failed ({exc}); using cached {path}")
        else:
            raise
    with open(path, "rb") as fh:
        return json.loads(fh.read())


def normalize_party(party):
    if not party:
        return ""
    p = party.strip()
    if p == "Democratic":
        return "Democrat"
    return p


def chamber_for(term_type):
    return {"rep": "House", "sen": "Senate"}.get(term_type, "")


def term_year(term, key):
    val = term.get(key, "")
    if val and len(val) >= 4:
        try:
            return int(val[:4])
        except ValueError:
            return None
    return None


def build_committee_index(membership, committees):
    """Map bioguide -> sorted list of full committee names (no subcommittees).

    committee-membership keys are committee thomas_ids; subcommittee entries
    are keyed parent_id + subcommittee_id (e.g. 'SSAF13'), so only the bare
    top-level thomas_id maps to a committee name in committees-current.
    """
    name_by_thomas = {}
    for c in committees:
        tid = c.get("thomas_id")
        if tid:
            name_by_thomas[tid] = c.get("name", tid)

    index = {}
    for thomas_id, members in membership.items():
        # Only top-level committees have an entry in committees-current.
        cname = name_by_thomas.get(thomas_id)
        if not cname:
            continue
        for m in members:
            bid = m.get("bioguide")
            if not bid:
                continue
            index.setdefault(bid, set()).add(cname)
    return {bid: sorted(names) for bid, names in index.items()}


def row_for(legislator, in_office, committee_index):
    name = legislator.get("name", {})
    first = name.get("first", "").strip()
    last = name.get("last", "").strip()
    official = name.get("official_full", "").strip()
    full_name = official if official else f"{first} {last}".strip()

    terms = legislator.get("terms", []) or []
    if not terms:
        return None

    # Most recent term defines chamber / state / district / party display.
    last_term = terms[-1]
    chamber = chamber_for(last_term.get("type"))
    state = last_term.get("state", "")
    party = normalize_party(last_term.get("party"))
    district = last_term.get("district", "")
    if chamber == "Senate":
        district = ""
    district = "" if district in (None, "") else str(district)

    # Earliest term start.
    starts = [t.get("start") for t in terms if t.get("start")]
    start_date = min(starts) if starts else ""

    bioguide = legislator.get("id", {}).get("bioguide", "")
    committees = "; ".join(committee_index.get(bioguide, [])) if in_office else ""

    return {
        "full_name": full_name,
        "first_name": first,
        "last_name": last,
        "party": party,
        "state": state,
        "chamber": chamber,
        "district": district,
        "in_office": "true" if in_office else "false",
        "start_date": start_date,
        "committees": committees,
    }


def active_since(legislator, year):
    for t in legislator.get("terms", []) or []:
        end_y = term_year(t, "end")
        start_y = term_year(t, "start")
        # Term overlaps [year, +inf) if it ends in/after `year` (or has no end).
        if end_y is None and start_y is not None:
            return True
        if end_y is not None and end_y >= year:
            return True
    return False


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    print("Fetching source data...")
    current = fetch("current", URLS["current"])
    historical = fetch("historical", URLS["historical"])
    membership = fetch("committee_membership", URLS["committee_membership"])
    committees = fetch("committees", URLS["committees"])

    committee_index = build_committee_index(membership, committees)

    rows = []
    seen = set()  # bioguide ids already emitted (current wins over historical)

    for leg in current:
        bid = leg.get("id", {}).get("bioguide", "")
        row = row_for(leg, in_office=True, committee_index=committee_index)
        if row is None:
            continue
        rows.append(row)
        if bid:
            seen.add(bid)

    kept_hist = 0
    for leg in historical:
        bid = leg.get("id", {}).get("bioguide", "")
        if bid and bid in seen:
            continue
        if not active_since(leg, MIN_ACTIVE_YEAR):
            continue
        row = row_for(leg, in_office=False, committee_index=committee_index)
        if row is None:
            continue
        rows.append(row)
        kept_hist += 1
        if bid:
            seen.add(bid)

    with open(OUT_CSV, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    in_office = sum(1 for r in rows if r["in_office"] == "true")
    print(f"Wrote {OUT_CSV}")
    print(f"  total rows: {len(rows)}")
    print(f"  in_office (current): {in_office}")
    print(f"  historical (active since {MIN_ACTIVE_YEAR}): {kept_hist}")
    house = sum(1 for r in rows if r["chamber"] == "House")
    senate = sum(1 for r in rows if r["chamber"] == "Senate")
    print(f"  chamber: House={house} Senate={senate}")


if __name__ == "__main__":
    sys.exit(main())
