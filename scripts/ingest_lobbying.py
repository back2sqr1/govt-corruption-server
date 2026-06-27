#!/usr/bin/env python3
"""
Ingest REAL federal lobbying disclosures from the U.S. Senate Lobbying Disclosure
Act (LDA) REST API and write them to ``data/real/lobbying.csv``.

Why lobbying?
-------------
Reported lobbying income/expenses is the closest *legal, public* proxy for the
flow of money/influence into Washington. Each filing names a registrant (the
lobbying firm or in-house lobbyist), a client (who is paying), the dollar amount,
and one or more lobbying activities (issue area + the government bodies lobbied).
We flatten to ONE ROW PER ACTIVITY and map each row to one of the server's eight
canonical industry codes (which the conflict detector maps to stock tickers).

Source
------
Base:    https://lda.senate.gov/api/v1/
Filings: https://lda.senate.gov/api/v1/filings/   (paginated, NO API KEY required)

Sampling strategy
-----------------
Breadth of clients/issues matters more than exhaustiveness, so we sweep the four
quarterly *report* filing types (Q1..Q4) across the two most recent complete years
(2024, 2023). We deliberately skip Registration / Amendment / Termination and the
``*Y`` "No Activity" types because those carry no dollar amount and/or no activity.
We stop once accumulated ACTIVITY ROWS reach ``--target-rows`` (default 4000).

Idempotency / politeness
------------------------
Every raw page JSON is cached under ``data/real/.cache/lda/`` keyed by
``filings_{year}_{type}_p{page}.json``. A re-run reads the cache and makes ZERO
new HTTP calls for anything already fetched. We set a descriptive User-Agent,
sleep ~0.6s between live calls, and on HTTP 429 back off a bounded number of
times before stopping (we then ship whatever we have, labeled in provenance).

Honest provenance
------------------
``data/real/lobbying_provenance.json`` records the live-vs-cache split, whether the
run was cut short by rate limiting, how many filings had no usable amount (dropped),
and the industry-mapping coverage. The API was actually called; if it had been
unreachable this file would say so.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional

import httpx

# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
BASE_DIR = Path(__file__).resolve().parent.parent
OUT_DIR = BASE_DIR / "data" / "real"
OUT_CSV = OUT_DIR / "lobbying.csv"
PROVENANCE_JSON = OUT_DIR / "lobbying_provenance.json"
CACHE_DIR = OUT_DIR / ".cache" / "lda"

API_BASE = "https://lda.senate.gov/api/v1"
FILINGS_URL = f"{API_BASE}/filings/"
USER_AGENT = (
    "govt-corruption-research/1.0 (conflict-of-interest analysis; "
    "contact theredhairedyonko@gmail.com)"
)

CSV_COLUMNS = [
    "filing_year",
    "filing_period",
    "dt_posted",
    "registrant",
    "client",
    "client_description",
    "amount",
    "amount_type",
    "issue_code",
    "issue_description",
    "government_entities",
    "industry_category_code",
]

# Quarterly report filing types only (these carry income/expenses + activities).
REPORT_TYPES = ["Q1", "Q2", "Q3", "Q4"]
YEARS = [2024, 2023]

# --------------------------------------------------------------------------- #
# Industry mapping
# --------------------------------------------------------------------------- #
# Eight canonical industry codes the server maps to stock tickers.
CANONICAL = {
    "Technology",
    "Real Estate",
    "Finance",
    "Healthcare",
    "Energy",
    "Defense",
    "Consumer Goods",
    "Telecom",
}

# PRIMARY signal: LDA general issue code -> canonical industry. Only the
# unambiguous, industry-bearing codes are mapped here. Generic codes (Budget,
# Government Issues, Taxation, Trade, Civil Rights, Law Enforcement, Foreign
# Relations, etc.) are intentionally absent so they fall through to the client
# keyword fallback, and otherwise stay blank.
ISSUE_CODE_TO_INDUSTRY: Dict[str, str] = {
    # Healthcare
    "HCR": "Healthcare",  # Health Issues
    "MED": "Healthcare",  # Medical/Disease Research/Clinical Labs
    "MMM": "Healthcare",  # Medicare/Medicaid
    "PHA": "Healthcare",  # Pharmacy
    # Defense
    "DEF": "Defense",  # Defense
    "AER": "Defense",  # Aerospace
    # Finance
    "BAN": "Finance",  # Banking
    "FIN": "Finance",  # Financial Institutions/Investments/Securities
    "INS": "Finance",  # Insurance
    "ACC": "Finance",  # Accounting
    "BNK": "Finance",  # Bankruptcy
    "CDT": "Finance",  # Commodities
    "RET": "Finance",  # Retirement
    # Energy
    "ENG": "Energy",  # Energy/Nuclear
    "FUE": "Energy",  # Fuel/Gas/Oil
    "UTI": "Energy",  # Utilities
    # Telecom
    "TEC": "Telecom",  # Telecommunications
    "COM": "Telecom",  # Communications/Broadcasting/Radio/TV
    # Real Estate
    "RES": "Real Estate",  # Real Estate/Land Use/Conservation
    "HOU": "Real Estate",  # Housing
    "URB": "Real Estate",  # Urban Development/Municipalities
    # Technology
    "CPI": "Technology",  # Computer Industry
    "SCI": "Technology",  # Science/Technology
    # Consumer Goods
    "FOO": "Consumer Goods",  # Food Industry
    "BEV": "Consumer Goods",  # Beverage Industry
    "TOB": "Consumer Goods",  # Tobacco
    "APP": "Consumer Goods",  # Apparel/Clothing/Textiles
}

# FALLBACK signal: keywords in client name + description. Ordered list of
# (keyword, industry). First match wins. Used only when the issue code did not
# yield a canonical industry.
CLIENT_KEYWORD_TO_INDUSTRY: List[tuple] = [
    # Technology FIRST: "cybersecurity" contains "securit" (a Finance keyword),
    # so disambiguate the cyber/data/software signals before generic Finance.
    ("cyber", "Technology"),
    ("software", "Technology"),
    ("semiconductor", "Technology"),
    ("data center", "Technology"),
    ("artificial intelligence", "Technology"),
    # Healthcare
    ("pharma", "Healthcare"),
    ("pharmaceutic", "Healthcare"),
    ("biotech", "Healthcare"),
    ("hospital", "Healthcare"),
    ("health", "Healthcare"),
    ("medic", "Healthcare"),
    ("medicaid", "Healthcare"),
    ("medicare", "Healthcare"),
    ("clinic", "Healthcare"),
    ("nurs", "Healthcare"),
    ("physician", "Healthcare"),
    ("drug", "Healthcare"),
    ("therapeutic", "Healthcare"),
    ("genetic", "Healthcare"),
    ("vaccine", "Healthcare"),
    # Defense
    ("defense", "Defense"),
    ("aerospace", "Defense"),
    ("missile", "Defense"),
    ("munition", "Defense"),
    ("lockheed", "Defense"),
    ("raytheon", "Defense"),
    ("northrop", "Defense"),
    ("boeing", "Defense"),
    ("weapon", "Defense"),
    ("warfare", "Defense"),
    # Finance
    ("bank", "Finance"),
    ("financ", "Finance"),
    ("securities", "Finance"),
    ("insur", "Finance"),
    ("capital", "Finance"),
    ("invest", "Finance"),
    ("asset manage", "Finance"),
    ("credit union", "Finance"),
    ("mortgage", "Finance"),
    ("hedge", "Finance"),
    ("private equity", "Finance"),
    ("brokerage", "Finance"),
    ("visa", "Finance"),
    ("mastercard", "Finance"),
    # Energy
    ("energy", "Energy"),
    ("nuclear", "Energy"),
    ("petroleum", "Energy"),
    ("oil", "Energy"),
    ("gas", "Energy"),
    ("solar", "Energy"),
    ("renewable", "Energy"),
    ("electric power", "Energy"),
    ("utility", "Energy"),
    ("utilities", "Energy"),
    ("coal", "Energy"),
    ("exxon", "Energy"),
    ("chevron", "Energy"),
    ("pipeline", "Energy"),
    # Telecom
    ("telecom", "Telecom"),
    ("wireless", "Telecom"),
    ("broadband", "Telecom"),
    ("cellular", "Telecom"),
    ("verizon", "Telecom"),
    ("at&t", "Telecom"),
    ("comcast", "Telecom"),
    ("t-mobile", "Telecom"),
    ("spectrum", "Telecom"),
    ("broadcast", "Telecom"),
    # Real Estate
    ("real estate", "Real Estate"),
    ("realt", "Real Estate"),
    ("housing", "Real Estate"),
    ("property", "Real Estate"),
    ("homebuilder", "Real Estate"),
    ("apartment", "Real Estate"),
    ("land use", "Real Estate"),
    ("development corp", "Real Estate"),
    # Technology
    ("technolog", "Technology"),
    ("software", "Technology"),
    ("internet", "Technology"),
    ("computer", "Technology"),
    ("semiconductor", "Technology"),
    ("data center", "Technology"),
    ("cyber", "Technology"),
    ("cloud", "Technology"),
    ("artificial intelligence", "Technology"),
    ("microsoft", "Technology"),
    ("google", "Technology"),
    ("amazon", "Technology"),
    ("apple", "Technology"),
    ("meta platform", "Technology"),
    ("nvidia", "Technology"),
    ("oracle", "Technology"),
    ("intel", "Technology"),
    # Consumer Goods
    ("food", "Consumer Goods"),
    ("beverage", "Consumer Goods"),
    ("tobacco", "Consumer Goods"),
    ("retail", "Consumer Goods"),
    ("apparel", "Consumer Goods"),
    ("grocery", "Consumer Goods"),
    ("restaurant", "Consumer Goods"),
    ("consumer product", "Consumer Goods"),
    ("brewers", "Consumer Goods"),
    ("distill", "Consumer Goods"),
    ("coca-cola", "Consumer Goods"),
    ("pepsi", "Consumer Goods"),
    ("walmart", "Consumer Goods"),
]


def map_industry(issue_code: str, client_name: str, client_desc: str) -> str:
    """Map a row to one canonical industry; '' if no confident match.

    Primary signal is the (high-precision) LDA issue code; client-name/description
    keywords are the fallback for generic issue codes.
    """
    if issue_code in ISSUE_CODE_TO_INDUSTRY:
        return ISSUE_CODE_TO_INDUSTRY[issue_code]
    haystack = f"{client_name} {client_desc}".lower()
    for keyword, industry in CLIENT_KEYWORD_TO_INDUSTRY:
        if keyword in haystack:
            return industry
    return ""


# --------------------------------------------------------------------------- #
# HTTP / cache
# --------------------------------------------------------------------------- #
class RateLimited(Exception):
    """Raised when the API returns 429 past our retry budget."""


def fetch_page(
    client: httpx.Client,
    year: int,
    filing_type: str,
    page: int,
    per_page: int,
    sleep: float,
    max_retries: int,
    stats: dict,
) -> Optional[dict]:
    """Return one page of filings JSON, using the on-disk cache when possible.

    Returns None if the cache miss could not be filled (rate-limited / network).
    """
    cache_path = CACHE_DIR / f"filings_{year}_{filing_type}_p{page}.json"
    if cache_path.exists():
        stats["cache_hits"] += 1
        with cache_path.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    params = {
        "filing_year": year,
        "filing_type": filing_type,
        "page": page,
        "page_size": per_page,
    }
    backoff = sleep
    for attempt in range(max_retries + 1):
        try:
            resp = client.get(FILINGS_URL, params=params, timeout=30.0)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            stats["network_errors"] += 1
            print(f"  ! network error {year}/{filing_type} p{page}: {exc!r}")
            time.sleep(backoff)
            backoff *= 2
            continue

        if resp.status_code == 429:
            stats["rate_limit_hits"] += 1
            retry_after = resp.headers.get("Retry-After")
            wait = float(retry_after) if retry_after and retry_after.isdigit() else backoff
            print(f"  ! 429 rate-limited {year}/{filing_type} p{page}; waiting {wait:.0f}s")
            time.sleep(wait)
            backoff *= 2
            continue

        if resp.status_code == 404:
            # Past the last page for this stream.
            return {"results": [], "next": None, "count": 0}

        resp.raise_for_status()
        data = resp.json()
        stats["live_calls"] += 1
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with cache_path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh)
        time.sleep(sleep)
        return data

    raise RateLimited(f"exhausted retries for {year}/{filing_type} p{page}")


# --------------------------------------------------------------------------- #
# Row extraction
# --------------------------------------------------------------------------- #
def filing_amount(filing: dict) -> tuple:
    """Return (amount: float|None, amount_type: str|None) for a filing.

    income (lobbying firm) is preferred; expenses (in-house) is the fallback.
    """
    income = filing.get("income")
    expenses = filing.get("expenses")
    if income not in (None, ""):
        try:
            return float(income), "income"
        except (TypeError, ValueError):
            pass
    if expenses not in (None, ""):
        try:
            return float(expenses), "expenses"
        except (TypeError, ValueError):
            pass
    return None, None


def rows_from_filing(filing: dict, mapping_stats: Counter) -> List[dict]:
    """Flatten one filing into one row per lobbying activity.

    Returns [] when the filing has no usable amount or no activities.
    """
    amount, amount_type = filing_amount(filing)
    if amount is None:
        return []

    activities = filing.get("lobbying_activities") or []
    if not activities:
        return []

    registrant = (filing.get("registrant") or {}).get("name", "") or ""
    client = filing.get("client") or {}
    client_name = client.get("name", "") or ""
    client_desc = client.get("general_description") or ""

    dt_posted = (filing.get("dt_posted") or "").split("T")[0]
    filing_year = filing.get("filing_year", "")
    filing_period = filing.get("filing_period_display") or filing.get("filing_period") or ""

    out: List[dict] = []
    for act in activities:
        issue_code_display = act.get("general_issue_code_display") or ""
        issue_code_short = act.get("general_issue_code") or ""
        issue_description = act.get("description") or ""
        entities = act.get("government_entities") or []
        entity_names = ";".join(
            (e.get("name") or "").strip() for e in entities if e.get("name")
        )
        industry = map_industry(issue_code_short, client_name, client_desc)
        mapping_stats[industry or "(blank)"] += 1

        out.append(
            {
                "filing_year": filing_year,
                "filing_period": filing_period,
                "dt_posted": dt_posted,
                "registrant": registrant,
                "client": client_name,
                "client_description": client_desc,
                "amount": f"{amount:.2f}",
                "amount_type": amount_type,
                "issue_code": issue_code_display,
                "issue_description": issue_description,
                "government_entities": entity_names,
                "industry_category_code": industry,
            }
        )
    return out


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-rows", type=int, default=4000,
                        help="stop once this many ACTIVITY rows are collected")
    parser.add_argument("--per-page", type=int, default=25)
    parser.add_argument("--sleep", type=float, default=0.6,
                        help="seconds to sleep between live calls")
    parser.add_argument("--max-retries", type=int, default=4,
                        help="429/network retries per page before giving up")
    parser.add_argument("--max-pages-per-stream", type=int, default=80,
                        help="safety cap on pages per (year,type) stream")
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    stats = {
        "live_calls": 0,
        "cache_hits": 0,
        "rate_limit_hits": 0,
        "network_errors": 0,
    }
    mapping_stats: Counter = Counter()

    all_rows: List[dict] = []
    distinct_filings = set()
    dropped_no_amount = 0
    dropped_no_activity = 0
    rate_limited_stop = False
    streams_done: List[str] = []

    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    with httpx.Client(headers=headers) as client:
        for year in YEARS:
            for ftype in REPORT_TYPES:
                if len(all_rows) >= args.target_rows:
                    break
                page = 1
                stream = f"{year}/{ftype}"
                while page <= args.max_pages_per_stream:
                    if len(all_rows) >= args.target_rows:
                        break
                    try:
                        data = fetch_page(
                            client, year, ftype, page,
                            args.per_page, args.sleep, args.max_retries, stats,
                        )
                    except RateLimited as exc:
                        print(f"  !! giving up (rate limited): {exc}")
                        rate_limited_stop = True
                        data = None
                    if data is None:
                        rate_limited_stop = True
                        break

                    results = data.get("results") or []
                    if not results:
                        break

                    for filing in results:
                        uuid = filing.get("filing_uuid")
                        amount, _ = filing_amount(filing)
                        if amount is None:
                            dropped_no_amount += 1
                            continue
                        if not (filing.get("lobbying_activities") or []):
                            dropped_no_activity += 1
                            continue
                        rows = rows_from_filing(filing, mapping_stats)
                        if rows:
                            all_rows.extend(rows)
                            if uuid:
                                distinct_filings.add(uuid)
                        if len(all_rows) >= args.target_rows:
                            break

                    print(f"  {stream} p{page}: +{len(results)} filings -> "
                          f"{len(all_rows)} activity rows total")
                    if not data.get("next"):
                        break
                    page += 1
                streams_done.append(stream)
                if rate_limited_stop:
                    break
            if len(all_rows) >= args.target_rows or rate_limited_stop:
                break

    # Trim to exactly the target (keeps output bounded/stable).
    if len(all_rows) > args.target_rows:
        all_rows = all_rows[: args.target_rows]

    # --- write CSV ---------------------------------------------------------- #
    with OUT_CSV.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(all_rows)

    # --- stats for provenance ---------------------------------------------- #
    distinct_registrants = len({r["registrant"] for r in all_rows})
    distinct_clients = len({r["client"] for r in all_rows})
    industry_dist = dict(Counter(r["industry_category_code"] or "(blank)" for r in all_rows))

    provenance = {
        "mode": "real_lda_api" if not rate_limited_stop else "real_lda_api_partial_rate_limited",
        "source": "U.S. Senate Lobbying Disclosure Act REST API",
        "endpoint": FILINGS_URL,
        "api_key_required": False,
        "fetched_years": YEARS,
        "fetched_report_types": REPORT_TYPES,
        "streams_attempted": streams_done,
        "target_rows": args.target_rows,
        "activity_rows_written": len(all_rows),
        "distinct_filings": len(distinct_filings),
        "distinct_registrants": distinct_registrants,
        "distinct_clients": distinct_clients,
        "filings_dropped_no_amount": dropped_no_amount,
        "filings_dropped_no_activity": dropped_no_activity,
        "rate_limited_stop": rate_limited_stop,
        "http_live_calls": stats["live_calls"],
        "http_cache_hits": stats["cache_hits"],
        "http_429_hits": stats["rate_limit_hits"],
        "http_network_errors": stats["network_errors"],
        "industry_distribution": industry_dist,
        "notes": (
            "One row per lobbying activity (lobbying_activities flattened). "
            "amount is the filing-level income (preferred) or expenses, repeated "
            "across that filing's activity rows; sum dollar stats over distinct "
            "filings, not rows, to avoid multi-activity double counting. Filings "
            "with no usable amount or no activities were dropped (numeric USD "
            "required). Industry mapping: high-precision LDA issue code first, "
            "client name/description keyword fallback, else blank (honest)."
        ),
    }
    with PROVENANCE_JSON.open("w", encoding="utf-8") as fh:
        json.dump(provenance, fh, indent=2)

    print("\n=== DONE ===")
    print(f"rows written: {len(all_rows)} -> {OUT_CSV}")
    print(f"distinct filings: {len(distinct_filings)}  "
          f"registrants: {distinct_registrants}  clients: {distinct_clients}")
    print(f"live calls: {stats['live_calls']}  cache hits: {stats['cache_hits']}  "
          f"429s: {stats['rate_limit_hits']}")
    print(f"industry distribution: {industry_dist}")
    print(f"provenance -> {PROVENANCE_JSON}")
    if rate_limited_stop:
        print("WARNING: run was cut short by rate limiting; shipped partial file.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
