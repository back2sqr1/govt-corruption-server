#!/usr/bin/env python3
"""
Incrementally GROW the lobbying and legislators datasets from online databases.

Designed to be run repeatedly (e.g. on a 1-minute loop). Each run does a small,
bounded amount of work and APPENDS only new, de-duplicated rows — so the datasets
grow over time without re-fetching what's already there.

    .venv/bin/python -m scripts.grow_data

What it does per run:
  * LOBBYING: fetch the next batch of filings from the U.S. Senate LDA API
    (https://lda.senate.gov/api/v1/filings/), walking across years/pages tracked in
    a small state file, flatten activities, map industries, and append new rows to
    data/real/lobbying.csv. Bounded by --max-pages. Backs off and stops on HTTP 429.
  * LEGISLATORS: pull any members from congress-legislators historical data not yet
    present in data/real/legislators.csv and append a bounded batch (extends coverage
    further back in time). This dataset saturates quickly — that's expected.
  * RELOAD: if the live server exposes /api/admin/reload and GOVT_ADMIN_TOKEN is set,
    ping it so the running demo reflects the new rows without a restart.

Everything is idempotent at the row level (dedup keys), so re-runs never duplicate.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import time
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
OUT_DIR = BASE_DIR / "data" / "real"
CACHE_DIR = OUT_DIR / ".cache"
STATE_FILE = CACHE_DIR / "grow_state.json"

LOBBYING_CSV = OUT_DIR / "lobbying.csv"
LEGISLATORS_CSV = OUT_DIR / "legislators.csv"

LOBBYING_COLUMNS = [
    "filing_year", "filing_period", "dt_posted", "registrant", "client",
    "client_description", "amount", "amount_type", "issue_code", "issue_description",
    "government_entities", "industry_category_code",
]
LEGISLATOR_COLUMNS = [
    "full_name", "first_name", "last_name", "party", "state", "chamber",
    "district", "in_office", "start_date", "committees",
]

LDA_FILINGS = "https://lda.senate.gov/api/v1/filings/"
# Years to walk, in priority order (fill recent gaps first, then go back).
LOBBYING_YEARS = [2023, 2025, 2022, 2021, 2020, 2019, 2018]
# Only quarterly REPORT filings carry income/expenses; registrations (RR/RA) don't.
REPORT_TYPES = ["Q1", "Q2", "Q3", "Q4"]

LEGIS_HISTORICAL = "https://unitedstates.github.io/congress-legislators/legislators-historical.json"

# --- industry mapping (kept in sync with scripts/ingest_lobbying.py intent) -------
CANONICAL = ["Technology", "Real Estate", "Finance", "Healthcare", "Energy",
             "Defense", "Consumer Goods", "Telecom"]
ISSUE_TO_INDUSTRY = {
    "health issues": "Healthcare", "medicare": "Healthcare", "pharmacy": "Healthcare",
    "defense": "Defense", "homeland security": "Defense",
    "banking": "Finance", "finance": "Finance", "securities": "Finance",
    "accounting": "Finance", "insurance": "Finance", "bankruptcy": "Finance",
    "energy": "Energy", "nuclear": "Energy", "fuel": "Energy", "clean air": "Energy",
    "telecommunications": "Telecom", "communications": "Telecom",
    "real estate": "Real Estate", "housing": "Real Estate",
    "computer": "Technology", "science": "Technology", "technology": "Technology",
    "food": "Consumer Goods", "beverage": "Consumer Goods", "tobacco": "Consumer Goods",
    "retail": "Consumer Goods", "alcohol": "Consumer Goods", "apparel": "Consumer Goods",
}
NAME_KEYWORDS = [
    ("Defense", ["lockheed", "raytheon", "northrop", "boeing", "defense", "aerospace"]),
    ("Healthcare", ["pfizer", "health", "pharma", "hospital", "biotech", "medical"]),
    ("Energy", ["exxon", "chevron", "energy", "oil", "gas", "petroleum", "solar"]),
    ("Technology", ["google", "microsoft", "apple", "amazon", "software", "cyber", "tech"]),
    ("Telecom", ["at&t", "verizon", "comcast", "telecom", "wireless", "broadband"]),
    ("Real Estate", ["real estate", "realty", "reit", "property", "housing"]),
    ("Finance", ["bank", "capital", "financial", "insurance", "securities", "invest"]),
    ("Consumer Goods", ["coca", "pepsi", "retail", "food", "beverage", "tobacco"]),
]


def classify(issue_code: str, client: str, desc: str) -> str:
    ic = (issue_code or "").strip().lower()
    if ic in ISSUE_TO_INDUSTRY:
        return ISSUE_TO_INDUSTRY[ic]
    for key, ind in ISSUE_TO_INDUSTRY.items():
        if key in ic:
            return ind
    text = f" {(client or '').lower()} {(desc or '').lower()} "
    for ind, kws in NAME_KEYWORDS:
        if any(k in text for k in kws):
            return ind
    return ""  # unknown -> blank (honest)


# --------------------------------------------------------------------------- #
# State
# --------------------------------------------------------------------------- #
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            pass
    return {"lobbying": {"year_idx": 0, "page": 1}, "legislators": {"done": False}}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2))


# --------------------------------------------------------------------------- #
# CSV helpers
# --------------------------------------------------------------------------- #
def read_rows(path: Path) -> List[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_rows(path: Path, columns: List[str], rows: List[dict]) -> None:
    exists = path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns)
        if not exists:
            w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in columns})


def lobbying_key(r: dict) -> Tuple:
    return (str(r.get("filing_year")), str(r.get("filing_period", "")),
            r.get("registrant", ""), r.get("client", ""),
            r.get("issue_code", ""), str(r.get("amount", "")))


# --------------------------------------------------------------------------- #
# Lobbying growth
# --------------------------------------------------------------------------- #
def grow_lobbying(client: httpx.Client, state: dict, max_pages: int) -> int:
    existing = read_rows(LOBBYING_CSV)
    seen: Set[Tuple] = {lobbying_key(r) for r in existing}
    new_rows: List[dict] = []

    # Targets are (year, report_type) pairs; only report filings carry amounts.
    targets = [(y, t) for y in LOBBYING_YEARS for t in REPORT_TYPES]
    st = state.setdefault("lobbying", {"target_idx": 0, "page": 1})
    if "target_idx" not in st:  # migrate from older state schema
        st.clear()
        st.update({"target_idx": 0, "page": 1})
    headers = {"User-Agent": "govt-corruption-server/grow", "Accept": "application/json"}

    pages_done = 0
    while pages_done < max_pages and st["target_idx"] < len(targets):
        year, ftype = targets[st["target_idx"]]
        params = {"filing_year": year, "filing_type": ftype, "page": st["page"], "page_size": 25}
        try:
            r = client.get(LDA_FILINGS, params=params, headers=headers, timeout=45.0)
        except Exception as exc:  # noqa: BLE001
            print(f"  [lobbying] network error: {exc}; stopping run")
            break
        if r.status_code == 429:
            print("  [lobbying] 429 rate limited; stopping run (will resume next time)")
            break
        if r.status_code != 200:
            print(f"  [lobbying] HTTP {r.status_code} for {year}/{ftype} p{st['page']}; next target")
            st["target_idx"] += 1
            st["page"] = 1
            continue
        data = r.json()
        results = data.get("results", [])
        if not results:
            # exhausted this (year, type) -> move on
            st["target_idx"] += 1
            st["page"] = 1
            continue

        for filing in results:
            fy = filing.get("filing_year")
            period = filing.get("filing_period_display") or filing.get("filing_period") or ""
            posted = (filing.get("dt_posted") or "")[:10]
            registrant = ((filing.get("registrant") or {}).get("name")) or ""
            client_obj = filing.get("client") or {}
            client_name = client_obj.get("name") or ""
            client_desc = client_obj.get("general_description") or ""
            income = filing.get("income")
            expenses = filing.get("expenses")
            amount, amount_type = (income, "income") if income else (expenses, "expenses")
            if not amount:
                continue
            for act in (filing.get("lobbying_activities") or []):
                issue = act.get("general_issue_code_display") or act.get("general_issue_code") or ""
                gov = ";".join(
                    g.get("name", "") for g in (act.get("government_entities") or []) if g.get("name")
                )
                row = {
                    "filing_year": fy, "filing_period": period, "dt_posted": posted,
                    "registrant": registrant, "client": client_name,
                    "client_description": client_desc, "amount": amount,
                    "amount_type": amount_type, "issue_code": issue,
                    "issue_description": (act.get("description") or "")[:300],
                    "government_entities": gov,
                    "industry_category_code": classify(issue, client_name, client_desc),
                }
                k = lobbying_key(row)
                if k not in seen:
                    seen.add(k)
                    new_rows.append(row)

        st["page"] += 1
        pages_done += 1
        if not data.get("next"):
            st["target_idx"] += 1
            st["page"] = 1
        time.sleep(0.5)

    if new_rows:
        append_rows(LOBBYING_CSV, LOBBYING_COLUMNS, new_rows)
    return len(new_rows)


# --------------------------------------------------------------------------- #
# Legislators growth (extend historical coverage)
# --------------------------------------------------------------------------- #
def _legis_party(p: str) -> str:
    return {"Democrat": "Democrat", "Democratic": "Democrat", "Republican": "Republican"}.get(
        p, p or ""
    )


def grow_legislators(client: httpx.Client, max_add: int) -> int:
    existing = read_rows(LEGISLATORS_CSV)
    seen = {(r.get("first_name", "").lower(), r.get("last_name", "").lower(),
             r.get("start_date", "")) for r in existing}

    cache = CACHE_DIR / "legislators_historical.json"
    if cache.exists():
        data = json.loads(cache.read_text())
    else:
        try:
            r = client.get(LEGIS_HISTORICAL, timeout=90.0,
                           headers={"User-Agent": "govt-corruption-server/grow"})
            if r.status_code != 200:
                print(f"  [legislators] HTTP {r.status_code}; skipping")
                return 0
            data = r.json()
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(data))
        except Exception as exc:  # noqa: BLE001
            print(f"  [legislators] error: {exc}; skipping")
            return 0

    new_rows: List[dict] = []
    for person in data:
        if len(new_rows) >= max_add:
            break
        name = person.get("name", {})
        terms = person.get("terms", []) or []
        if not terms:
            continue
        first = name.get("first", "")
        last = name.get("last", "")
        start = min((t.get("start", "") for t in terms if t.get("start")), default="")
        key = (first.lower(), last.lower(), start)
        if key in seen:
            continue
        last_term = terms[-1]
        chamber = "Senate" if last_term.get("type") == "sen" else "House"
        new_rows.append({
            "full_name": f"{first} {last}".strip(),
            "first_name": first, "last_name": last,
            "party": _legis_party(last_term.get("party", "")),
            "state": last_term.get("state", ""),
            "chamber": chamber,
            "district": last_term.get("district", "") if chamber == "House" else "",
            "in_office": False,
            "start_date": start,
            "committees": "",
        })
        seen.add(key)

    if new_rows:
        append_rows(LEGISLATORS_CSV, LEGISLATOR_COLUMNS, new_rows)
    return len(new_rows)


# --------------------------------------------------------------------------- #
# Reload the live server (optional)
# --------------------------------------------------------------------------- #
def _admin_token() -> Optional[str]:
    env = os.environ.get("GOVT_ADMIN_TOKEN")
    if env:
        return env
    tf = BASE_DIR / ".admin_token"
    return tf.read_text().strip() if tf.exists() else None


def reload_server(client: httpx.Client) -> Optional[dict]:
    token = _admin_token()
    base = os.environ.get("GOVT_SERVER_URL", "http://127.0.0.1:8000")
    if not token:
        return None
    try:
        r = client.post(f"{base}/api/admin/reload", params={"token": token}, timeout=30.0)
        if r.status_code == 200:
            return r.json()
        print(f"  [reload] HTTP {r.status_code}: {r.text[:120]}")
    except Exception as exc:  # noqa: BLE001
        print(f"  [reload] could not reach server: {exc}")
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--max-pages", type=int, default=6, help="LDA pages to fetch this run")
    ap.add_argument("--max-legislators", type=int, default=40, help="historical members to add this run")
    args = ap.parse_args()

    state = load_state()
    with httpx.Client() as client:
        lob_before = len(read_rows(LOBBYING_CSV))
        leg_before = len(read_rows(LEGISLATORS_CSV))

        added_lob = grow_lobbying(client, state, args.max_pages)
        added_leg = grow_legislators(client, args.max_legislators)
        save_state(state)

        print(f"lobbying:    +{added_lob:4d}  ({lob_before} -> {lob_before + added_lob})")
        print(f"legislators: +{added_leg:4d}  ({leg_before} -> {leg_before + added_leg})")

        if added_lob or added_leg:
            res = reload_server(client)
            if res:
                print(f"reloaded live server: trades={res['trades']} datasets={res['datasets']}")


if __name__ == "__main__":
    main()
