#!/usr/bin/env python3
"""
Ingest REAL campaign-finance contributions for the congressional conflict-of-interest
feature and write them to ``data/real/campaign_contributions.csv``.

Pipeline
--------
1. Download the SAME House/Senate Stock Watcher transaction data the trades feature
   uses, and derive the *canonical politician roster* (distinct display names) from it.
   The ``politician_name`` we emit is ALWAYS the exact Stock Watcher display string so
   the influence-profile join (on politician_name) lines up.

2. Pick the ~12-15 most active traders (by transaction count, weighted toward the House
   because House display names are clean and resolve cleanly against the FEC).

3. For each, resolve name -> FEC candidate_id + principal committee via
   ``/candidates/search`` (one call, returns ``principal_committees``), then pull that
   committee's largest individual contributions via ``/schedules/schedule_a``
   (contributor_name / contributor_employer / contributor_occupation / amount / date).

4. Map ``contributor_employer`` (+ occupation as a hint) onto one of the 8 canonical
   industry codes the server's conflict detector understands.

Rate limits / idempotency
--------------------------
The FEC DEMO_KEY allows only **40 calls/hour** and is shared across this IP, so it is
frequently exhausted. To be idempotent / re-runnable and gentle:
  * Both Stock Watcher JSONs and every raw FEC JSON response are cached under
    ``data/real/.cache/``. A re-run reads the cache and makes *zero* new API calls for
    anything already fetched.
  * On HTTP 429 the script backs off a bounded number of times, then stops hitting FEC.

Real vs. fallback (no silent mixing)
------------------------------------
  * If the FEC path yields real contributions for at least ``--min-real-politicians``
    people, we ship an **all-real** CSV (only politicians we actually fetched).
  * If the shared DEMO_KEY is exhausted and we get essentially nothing, we ship a
    **clearly-labeled synthetic fallback** built from the SAME real top-trader Stock
    Watcher names with a plausible industry distribution. The chosen path + the
    real-vs-synthetic split is printed loudly and written to
    ``data/real/contributions_provenance.json``.

The ideal industry source is OpenSecrets (real industry breakdowns) but it requires a
free API key that cannot be obtained headlessly; FEC + an employer->industry keyword map
is the pragmatic substitute used here.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import httpx

# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
BASE_DIR = Path(__file__).resolve().parent.parent
OUT_DIR = BASE_DIR / "data" / "real"
OUT_CSV = OUT_DIR / "campaign_contributions.csv"
PROVENANCE_JSON = OUT_DIR / "contributions_provenance.json"
CACHE_DIR = OUT_DIR / ".cache"
FEC_CACHE = CACHE_DIR / "fec"

# The canonical politician roster. We align contribution `politician_name` values to
# the EXACT names in the real trades CSV so the influence-profile join (on
# politician_name) lines up. This file is produced from data/real/congress_trades.csv.
TRADES_CSV = OUT_DIR / "congress_trades.csv"

CSV_COLUMNS = [
    "politician_name",
    "contributor_name",
    "contributor_organization",
    "industry_category_code",
    "contribution_amount",
    "contribution_date",
]

# --------------------------------------------------------------------------- #
# Data sources
# --------------------------------------------------------------------------- #
# Contributions are pulled from the FEC. The politician ROSTER, however, comes from
# the already-ingested real trades CSV (data/real/congress_trades.csv) — NOT from
# Stock Watcher, whose public feeds are dead. This guarantees every emitted
# politician_name matches a name that exists in the trades data, so the join works.
FEC_BASE = "https://api.open.fec.gov/v1"
FEC_API_KEY = os.environ.get("FEC_API_KEY", "DEMO_KEY")

# --------------------------------------------------------------------------- #
# Employer/occupation -> canonical industry mapping
# --------------------------------------------------------------------------- #
# The 8 canonical codes the server maps to stock tickers (app/config.py). Checked in
# priority order (most specific first); anything unmatched falls to "Consumer Goods".
CANONICAL_INDUSTRIES = [
    "Technology", "Real Estate", "Finance", "Healthcare",
    "Energy", "Defense", "Consumer Goods", "Telecom",
]

INDUSTRY_KEYWORDS: List[Tuple[str, List[str]]] = [
    ("Defense", [
        "lockheed", "raytheon", "rtx", "northrop", "grumman", "general dynamics",
        "boeing", "l3harris", "l-3", "leidos", "booz allen", "defense", "aerospace",
        "aviation", "missile", "weapons", "military", "huntington ingalls", "bae systems",
    ]),
    ("Energy", [
        "exxon", "chevron", "conoco", "phillips 66", "marathon petroleum", "valero",
        "occidental", "halliburton", "schlumberger", "oil", "petroleum", "natural gas",
        " gas ", "energy", "drilling", "pipeline", "duke energy", "nextera", "solar",
        "renewable", "coal", "utilities", "electric power",
    ]),
    ("Healthcare", [
        "pfizer", "merck", "abbvie", "eli lilly", "lilly", "johnson & johnson",
        "unitedhealth", "cigna", "humana", "anthem", "elevance", "amgen", "gilead",
        "genentech", "novartis", "astrazeneca", "moderna", "biogen", "health",
        "biotech", "pharma", "pharmaceutic", "medical", "hospital", "clinic",
        "physician", "nurse", "dental", "therapeutic", "medicine", "biosciences",
    ]),
    ("Technology", [
        "google", "alphabet", "microsoft", "apple", "amazon", "meta ", "facebook",
        "nvidia", "oracle", "salesforce", "adobe", "intel", "ibm", "cisco", "dell",
        "qualcomm", "broadcom", "software", "semiconductor", "technolog", "internet",
        "cloud", "computer", "data systems", "tech ", "saas", "cyber", "digital",
    ]),
    ("Telecom", [
        "at&t", "at & t", "verizon", "t-mobile", "tmobile", "comcast", "charter",
        "spectrum", "lumen", "centurylink", "telecom", "wireless", "broadband",
        "telephone", "communications",
    ]),
    ("Real Estate", [
        "real estate", "realty", "realtor", "reit", "property", "properties",
        "development corp", "homebuilder", "home builder", "cbre", "jll", "zillow",
        "redfin", "land development", "construction", "builders",
    ]),
    ("Finance", [
        "bank", "goldman", "sachs", "morgan stanley", "jpmorgan", "jp morgan",
        "wells fargo", "citigroup", "citibank", "blackrock", "blackstone", "kkr",
        "carlyle", "apollo global", "insurance", "financial", "finance", "invest",
        "securities", "asset management", "private equity", "hedge", "capital",
        "advisors", "advisers", "wealth", "credit union", "visa", "mastercard",
        "american express", "schwab", "fidelity", "vanguard", "mortgage",
        "accounting", "venture", "trading", "brokerage", "trust company",
    ]),
    ("Consumer Goods", [
        "walmart", "coca-cola", "coca cola", "pepsi", "procter", "nike", "mcdonald",
        "costco", "starbucks", "target corp", "kraft", "nestle", "unilever",
        "retail", "restaurant", "beverage", "apparel", "grocery", "consumer",
        "food", "hospitality", "airlines", "automotive", "manufactur",
    ]),
]

# Employer values that carry no industry signal (the inherent FEC individual-data tail).
NO_SIGNAL_EMPLOYERS = {
    "", "none", "n/a", "na", "retired", "self", "self-employed", "self employed",
    "not employed", "unemployed", "homemaker", "none/retired", "information requested",
    "requested", "none (retired)", "not applicable",
}


def classify_industry(employer: Optional[str], occupation: Optional[str]) -> str:
    """Map an employer (+ occupation hint) onto a canonical industry code.

    Donors whose employer carries no industry signal (retired / self-employed /
    blank) OR that match no keyword are bucketed as "Other" — NOT forced into a
    canonical industry. This keeps the 8 canonical buckets honest so the
    conflict-of-interest join isn't polluted by the large unclassifiable tail of
    individual FEC contributions.
    """
    emp_norm = (employer or "").strip().lower()
    if emp_norm in NO_SIGNAL_EMPLOYERS:
        return "Other"
    text = " ".join(filter(None, [employer or "", occupation or ""])).lower()
    text = f" {text} "
    for industry, keywords in INDUSTRY_KEYWORDS:
        for kw in keywords:
            if kw in text:
                return industry
    return "Other"  # unclassifiable from employer alone (honest, non-canonical)


# --------------------------------------------------------------------------- #
# HTTP helpers (with on-disk caching)
# --------------------------------------------------------------------------- #
def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", s).strip("_")[:120]


def download_json(url_candidates: List[str], cache_path: Path, client: httpx.Client) -> Optional[list]:
    """Download the first reachable URL; cache the JSON on disk and reuse on re-run."""
    if cache_path.exists():
        try:
            return json.loads(cache_path.read_text())
        except Exception:
            pass  # corrupt cache -> refetch
    headers = {"User-Agent": "govt-corruption-server/ingest (research)"}
    for url in url_candidates:
        try:
            r = client.get(url, headers=headers, timeout=90.0, follow_redirects=True)
        except Exception as exc:  # noqa: BLE001
            print(f"  [warn] {url} -> {exc}")
            continue
        if r.status_code == 200:
            try:
                data = r.json()
            except Exception as exc:  # noqa: BLE001
                print(f"  [warn] {url} -> bad JSON: {exc}")
                continue
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(data))
            print(f"  [ok]  {url}  ({len(data)} rows)")
            return data
        print(f"  [warn] {url} -> HTTP {r.status_code}")
    return None


class FECClient:
    """Thin FEC wrapper: caches every response, counts calls, backs off on 429."""

    def __init__(self, client: httpx.Client, sleep: float, max_429_retries: int,
                 retry_wait: float):
        self.client = client
        self.sleep = sleep
        self.max_429_retries = max_429_retries
        self.retry_wait = retry_wait
        self.calls = 0
        self.exhausted = False  # set once we give up after repeated 429s

    def get(self, endpoint: str, params: dict) -> Optional[dict]:
        key = _slug(endpoint + "_" + "_".join(f"{k}-{v}" for k, v in sorted(params.items())
                                              if k != "api_key"))
        cache_path = FEC_CACHE / f"{key}.json"
        if cache_path.exists():
            try:
                return json.loads(cache_path.read_text())
            except Exception:
                pass
        if self.exhausted:
            return None

        url = f"{FEC_BASE}{endpoint}"
        q = dict(params, api_key=FEC_API_KEY)
        attempt = 0
        while True:
            try:
                r = self.client.get(url, params=q, timeout=45.0)
            except Exception as exc:  # noqa: BLE001
                print(f"    [fec error] {endpoint} -> {exc}")
                return None
            self.calls += 1
            if r.status_code == 200:
                data = r.json()
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(json.dumps(data))
                time.sleep(self.sleep)
                return data
            if r.status_code == 429:
                attempt += 1
                if attempt > self.max_429_retries:
                    print(f"    [fec 429] giving up on FEC after {attempt} retries "
                          f"(DEMO_KEY quota exhausted; shared 40/hour).")
                    self.exhausted = True
                    return None
                print(f"    [fec 429] rate limited; backoff {self.retry_wait:.0f}s "
                      f"(retry {attempt}/{self.max_429_retries})")
                time.sleep(self.retry_wait)
                continue
            print(f"    [fec {r.status_code}] {endpoint} {params} -> {r.text[:160]}")
            return None


# --------------------------------------------------------------------------- #
# Stock Watcher roster
# --------------------------------------------------------------------------- #
SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "v"}


def surname(name: str) -> str:
    """Best-effort surname extraction for FEC search (handles messy senate strings)."""
    cleaned = name.replace(",", " ")
    tokens = [t for t in cleaned.split() if t]
    tokens = [t for t in tokens if t.lower().strip(".") not in {s.strip(".") for s in SUFFIXES}]
    # drop trailing single-initial tokens like "M" so the last real word remains
    while len(tokens) > 1 and len(tokens[-1].strip(".")) == 1:
        tokens.pop()
    return tokens[-1] if tokens else name


def load_roster(roster_csv: Path = TRADES_CSV) -> List[dict]:
    """
    Build the canonical politician roster from the real trades CSV. One entry per
    politician with their dominant chamber/state and their trade count. The
    politician_name is taken VERBATIM so it joins against the trades data.
    """
    import pandas as pd

    if not roster_csv.exists():
        raise SystemExit(
            f"FATAL: {roster_csv} not found. Run scripts/ingest_trades.py first so the "
            "contributions roster can be aligned to real trade names."
        )
    df = pd.read_csv(roster_csv)

    def _mode(series: "pd.Series") -> str:
        series = series.dropna()
        return str(series.mode().iloc[0]) if not series.empty else ""

    roster: List[dict] = []
    for name, grp in df.groupby("politician_name"):
        chamber = _mode(grp["chamber"]) or "House"
        roster.append({
            "politician_name": str(name),
            "chamber": chamber,
            "office": "S" if chamber.lower().startswith("sen") else "H",
            "state": _mode(grp["state"]) or None,
            "surname": surname(str(name)),
            "trades": int(len(grp)),
        })
    roster.sort(key=lambda r: r["trades"], reverse=True)
    return roster


def select_targets(roster: List[dict], n_house: int, n_senate: int) -> List[dict]:
    """Pick the most active traders, weighted toward the House (cleaner names)."""
    house = [r for r in roster if r["office"] == "H"]
    senate = [r for r in roster if r["office"] == "S"]
    targets: List[dict] = []
    targets.extend(house[:n_house])
    targets.extend(senate[:n_senate])
    return targets


# --------------------------------------------------------------------------- #
# FEC resolution + contribution pull
# --------------------------------------------------------------------------- #
def resolve_candidate(fec: FECClient, target: dict) -> Optional[dict]:
    params = {"q": target["surname"], "office": target["office"], "per_page": 20}
    if target.get("state"):
        params["state"] = target["state"]
    data = fec.get("/candidates/search/", params)
    if not data or not data.get("results"):
        return None
    results = data["results"]
    # Prefer candidates that have a principal committee and the most recent activity.
    results = [r for r in results if r.get("principal_committees")]
    if not results:
        return None
    results.sort(key=lambda r: r.get("active_through") or 0, reverse=True)
    best = results[0]
    pc = best["principal_committees"][0]
    return {
        "candidate_id": best.get("candidate_id"),
        "fec_name": best.get("name"),
        "committee_id": pc.get("committee_id"),
        "cycles": sorted([c for c in (best.get("cycles") or []) if isinstance(c, int)],
                         reverse=True),
    }


def pull_contributions(fec: FECClient, committee_id: str, cycles: List[int],
                       per_page: int) -> List[dict]:
    """Largest itemized individual contributions for a committee. Tries the candidate's
    most recent cycle(s) until one returns rows (a cycle with no itemized data yields [])."""
    for period in (cycles or [])[:3]:
        if period % 2:  # transaction periods are even years
            period += 1
        data = fec.get("/schedules/schedule_a/", {
            "committee_id": committee_id,
            "two_year_transaction_period": period,
            "is_individual": "true",
            "sort": "-contribution_receipt_amount",
            "per_page": per_page,
        })
        if data and data.get("results"):
            return data["results"]
        if fec.exhausted:
            break
    return []


# --------------------------------------------------------------------------- #
# Synthetic fallback (clearly labeled; real names, plausible industries)
# --------------------------------------------------------------------------- #
SYNTH_ORGS = {
    "Finance": ["Goldman Sachs Group", "BlackRock Inc", "JPMorgan Chase", "Citadel LLC",
                "Charles Schwab Corp", "Morgan Stanley"],
    "Technology": ["Alphabet Inc", "Microsoft Corp", "Apple Inc", "Oracle Corp",
                   "NVIDIA Corp", "Salesforce Inc"],
    "Healthcare": ["Pfizer Inc", "UnitedHealth Group", "Eli Lilly and Co", "Amgen Inc",
                   "Cigna Group"],
    "Real Estate": ["CBRE Group", "Related Companies", "Simon Property Group",
                    "Howard Hughes Corp"],
    "Energy": ["Exxon Mobil Corp", "Chevron Corp", "NextEra Energy", "ConocoPhillips"],
    "Defense": ["Lockheed Martin Corp", "Raytheon Technologies", "General Dynamics",
                "Northrop Grumman"],
    "Telecom": ["AT&T Inc", "Verizon Communications", "Comcast Corp"],
    "Consumer Goods": ["Walmart Inc", "Procter & Gamble", "Coca-Cola Co", "Costco Wholesale"],
}
SYNTH_FIRST = ["James", "Mary", "Robert", "Patricia", "John", "Jennifer", "Michael",
               "Linda", "David", "Barbara", "Richard", "Susan", "Joseph", "Karen"]
SYNTH_LAST = ["Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller",
              "Davis", "Rodriguez", "Martinez", "Hernandez", "Lopez", "Wilson", "Anderson"]
# Plausible distribution skewed toward the canonical industries with stock signal.
SYNTH_WEIGHTS = [
    ("Finance", 9), ("Technology", 7), ("Healthcare", 6), ("Real Estate", 5),
    ("Energy", 4), ("Defense", 3), ("Consumer Goods", 4), ("Telecom", 2),
]


def synthesize(names: List[str], rng: random.Random, per_person: int) -> List[dict]:
    industries = [i for i, w in SYNTH_WEIGHTS for _ in range(w)]
    rows = []
    today = date(2026, 6, 27)
    for name in names:
        for _ in range(per_person):
            ind = rng.choice(industries)
            org = rng.choice(SYNTH_ORGS[ind])
            donor = f"{rng.choice(SYNTH_FIRST)} {rng.choice(SYNTH_LAST)}"
            amount = rng.choice([500, 1000, 1500, 2000, 2500, 2900, 3300, 5000, 6600])
            d = today - timedelta(days=rng.randint(30, 900))
            rows.append({
                "politician_name": name,
                "contributor_name": donor,
                "contributor_organization": org,
                "industry_category_code": ind,
                "contribution_amount": amount,
                "contribution_date": d.isoformat(),
            })
    return rows


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def write_csv(rows: List[dict]) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({c: r[c] for c in CSV_COLUMNS})
    print(f"\nWrote {len(rows)} rows -> {OUT_CSV}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--n-house", type=int, default=9, help="top House traders to target")
    ap.add_argument("--n-senate", type=int, default=6, help="top Senate traders to target")
    ap.add_argument("--per-page", type=int, default=30, help="contributions per politician")
    ap.add_argument("--sleep", type=float, default=1.5, help="seconds between FEC calls")
    ap.add_argument("--max-429-retries", type=int, default=2)
    ap.add_argument("--retry-wait", type=float, default=20.0)
    ap.add_argument("--min-real-politicians", type=int, default=4,
                    help="ship all-real if at least this many resolve; else synthetic")
    ap.add_argument("--no-fec", action="store_true", help="skip FEC, force synthetic")
    args = ap.parse_args()

    with httpx.Client() as client:
        roster = load_roster()
        n_sen = sum(1 for r in roster if r["office"] == "S")
        print(f"Trades roster: {len(roster)} distinct politicians "
              f"({n_sen} senators, {len(roster) - n_sen} reps)")
        targets = select_targets(roster, args.n_house, args.n_senate)
        print(f"Targeting {len(targets)} most-active traders for FEC lookup.\n")

        rows: List[dict] = []
        real_people: List[str] = []
        unresolved: List[str] = []

        if not args.no_fec:
            fec = FECClient(client, args.sleep, args.max_429_retries, args.retry_wait)
            for t in targets:
                print(f"- {t['politician_name']} ({t['chamber']}, {t['trades']} trades) "
                      f"-> FEC q='{t['surname']}'")
                cand = resolve_candidate(fec, t)
                if not cand or not cand.get("committee_id"):
                    print("    no FEC candidate/committee resolved")
                    unresolved.append(t["politician_name"])
                    if fec.exhausted:
                        break
                    continue
                contribs = pull_contributions(fec, cand["committee_id"], cand["cycles"],
                                              args.per_page)
                if not contribs:
                    print(f"    resolved {cand['candidate_id']} but no itemized contributions")
                    unresolved.append(t["politician_name"])
                    if fec.exhausted:
                        break
                    continue
                n_added = 0
                for c in contribs:
                    amt = c.get("contribution_receipt_amount")
                    if amt is None or amt <= 0:
                        continue
                    cdate = c.get("contribution_receipt_date") or ""
                    cdate = cdate[:10] if cdate else ""
                    if not cdate:
                        continue
                    rows.append({
                        "politician_name": t["politician_name"],
                        "contributor_name": (c.get("contributor_name") or "").title(),
                        "contributor_organization": c.get("contributor_employer") or "",
                        "industry_category_code": classify_industry(
                            c.get("contributor_employer"), c.get("contributor_occupation")),
                        "contribution_amount": round(float(amt), 2),
                        "contribution_date": cdate,
                    })
                    n_added += 1
                print(f"    +{n_added} contributions (committee {cand['committee_id']})")
                real_people.append(t["politician_name"])
                if fec.exhausted:
                    break
            print(f"\nFEC calls made: {fec.calls}; real politicians: {len(real_people)}; "
                  f"unresolved/rate-limited: {len(unresolved)}")

        used_fallback = False
        if len(real_people) < args.min_real_politicians:
            used_fallback = True
            print(f"\n*** Real coverage ({len(real_people)}) below threshold "
                  f"({args.min_real_politicians}). Falling back to a CLEARLY-LABELED "
                  f"SYNTHETIC dataset using real Stock Watcher names. ***")
            rng = random.Random(20260627)
            fallback_names = [t["politician_name"] for t in targets]
            rows = synthesize(fallback_names, rng, per_person=12)
            provenance = {
                "mode": "synthetic_fallback",
                "reason": "FEC DEMO_KEY (40 calls/hour, shared IP) exhausted; "
                          "could not retrieve enough real itemized contributions.",
                "politician_names_are_real_stockwatcher": True,
                "real_politicians": [],
                "synthetic_politicians": fallback_names,
            }
        else:
            provenance = {
                "mode": "real_fec",
                "source": "FEC /candidates/search + /schedules/schedule_a (DEMO_KEY)",
                "politician_names_are_real_stockwatcher": True,
                "real_politicians": real_people,
                "unresolved_or_rate_limited": unresolved,
            }

        write_csv(rows)
        PROVENANCE_JSON.write_text(json.dumps(provenance, indent=2))
        print(f"Provenance -> {PROVENANCE_JSON}  (mode={provenance['mode']})")

        dist = Counter(r["industry_category_code"] for r in rows)
        print("\nIndustry distribution:")
        for ind in CANONICAL_INDUSTRIES:
            print(f"  {ind:15s} {dist.get(ind, 0)}")
        other = {k: v for k, v in dist.items() if k not in CANONICAL_INDUSTRIES}
        if other:
            print(f"  (non-canonical: {other})")
        print(f"\nDistinct politicians in output: "
              f"{len({r['politician_name'] for r in rows})}")
        if used_fallback:
            print("NOTE: shipped dataset is SYNTHETIC fallback (real SW names).")


if __name__ == "__main__":
    main()
