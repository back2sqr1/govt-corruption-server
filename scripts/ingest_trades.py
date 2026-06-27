#!/usr/bin/env python3
"""
Ingest REAL US congressional stock-trading disclosures into the project's
canonical trades CSV.

Output (overwritten on every run -- idempotent / deterministic):
    data/real/congress_trades.csv

Schema (exactly these columns, in this order):
    politician_name, chamber, party, state, ticker, asset_description,
    transaction_date, disclosure_date, transaction_type,
    amount_range_min, amount_range_max

Sources (verified live 2026-06-27; the historical S3 buckets named in the
project brief are now locked -- HTTP 403 -- so we read the GitHub mirrors):

  * House  -- https://raw.githubusercontent.com/TattooedHead/house-stock-watcher-data/main/data/all_transactions.json
             (PTRs scraped from disclosures-clerk.house.gov; includes
              disclosure_date AND transaction_date)
  * Senate -- https://raw.githubusercontent.com/timothycarambat/senate-stock-watcher-data/master/aggregate/all_transactions.json
             (PTRs from efdsearch.senate.gov; NOTE: this aggregate file has
              NO disclosure_date field -- Senate rows get a blank disclosure_date)

Party / state enrichment:
  * https://unitedstates.github.io/congress-legislators/legislators-current.csv
  * https://unitedstates.github.io/congress-legislators/legislators-historical.csv
    (theunitedstates.io/... CSV URLs from the brief now return HTTP 410)

This script only READS the network and WRITES the one output CSV. It imports
nothing from the `app` package, so it is safe to run standalone:

    .venv/bin/python scripts/ingest_trades.py
"""
from __future__ import annotations

import csv
import io
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    import httpx  # preferred (already installed)
    _HTTP = "httpx"
except Exception:  # pragma: no cover - fallback if httpx missing
    import urllib.request
    _HTTP = "urllib"


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = REPO_ROOT / "data" / "real" / "congress_trades.csv"

COLUMNS = [
    "politician_name", "chamber", "party", "state", "ticker", "asset_description",
    "transaction_date", "disclosure_date", "transaction_type",
    "amount_range_min", "amount_range_max",
]

# Candidate URLs are tried in order; the first that yields parseable data wins.
HOUSE_JSON_URLS = [
    "https://raw.githubusercontent.com/TattooedHead/house-stock-watcher-data/main/data/all_transactions.json",
    "https://house-stock-watcher-data.s3-us-west-2.amazonaws.com/data/all_transactions.json",
]
SENATE_JSON_URLS = [
    "https://raw.githubusercontent.com/timothycarambat/senate-stock-watcher-data/master/aggregate/all_transactions.json",
    "https://senate-stock-watcher-data.s3-us-west-2.amazonaws.com/aggregate/all_transactions.json",
]
LEGISLATORS_CSV_URLS = [
    "https://unitedstates.github.io/congress-legislators/legislators-current.csv",
    "https://unitedstates.github.io/congress-legislators/legislators-historical.csv",
    # original brief URLs (now 410, kept as last-ditch fallbacks):
    "https://theunitedstates.io/congress-legislators/legislators-current.csv",
    "https://theunitedstates.io/congress-legislators/legislators-historical.csv",
]

# Keep the dataset to a sane recency window if it ever explodes past this.
MAX_ROWS = 50_000
RECENT_KEEP = 5_000

# Garbled-date guard. Scraped PTR data contains mangled years (the House repo
# even ships a fix_garbled_years.py). A year outside this window almost always
# means a parse error, and would otherwise manufacture fake multi-year "late
# disclosures" -- the exact feature this dataset exists to demo. Blank such
# dates so they drop out of the latency calculation instead of polluting it.
MIN_YEAR = 2012
MAX_YEAR = 2027

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL",
    "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT",
    "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI",
    "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
    "DC", "PR", "GU", "VI", "AS", "MP",
}

HONORIFICS = {"honorable", "hon", "hon.", "mr", "mr.", "mrs", "mrs.", "ms", "ms.",
              "dr", "dr.", "rep", "rep.", "sen", "sen.", "senator", "representative"}
SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "v"}


# --------------------------------------------------------------------------- #
# Networking
# --------------------------------------------------------------------------- #
def _get(url: str, timeout: float = 120.0) -> bytes:
    if _HTTP == "httpx":
        with httpx.Client(follow_redirects=True, timeout=timeout,
                          headers={"User-Agent": "govt-corruption-ingest/1.0"}) as client:
            r = client.get(url)
            r.raise_for_status()
            return r.content
    else:  # pragma: no cover
        req = urllib.request.Request(url, headers={"User-Agent": "govt-corruption-ingest/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()


def fetch_json(urls: List[str], label: str) -> List[dict]:
    import json
    last_err: Optional[Exception] = None
    for url in urls:
        try:
            print(f"[{label}] fetching {url}", file=sys.stderr)
            data = json.loads(_get(url))
            if isinstance(data, dict):  # some mirrors wrap in {"data": [...]}
                data = data.get("data") or data.get("transactions") or []
            if isinstance(data, list) and data:
                print(f"[{label}] ok: {len(data)} records", file=sys.stderr)
                return data
            print(f"[{label}] empty/unexpected payload, trying next", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            print(f"[{label}] FAILED: {exc}", file=sys.stderr)
    print(f"[{label}] all sources failed ({last_err})", file=sys.stderr)
    return []


def fetch_csv_rows(urls: List[str], label: str) -> List[dict]:
    last_err: Optional[Exception] = None
    for url in urls:
        try:
            print(f"[{label}] fetching {url}", file=sys.stderr)
            text = _get(url).decode("utf-8", errors="replace")
            rows = list(csv.DictReader(io.StringIO(text)))
            if rows:
                print(f"[{label}] ok: {len(rows)} rows", file=sys.stderr)
                return rows
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            print(f"[{label}] FAILED: {exc}", file=sys.stderr)
    print(f"[{label}] all sources failed ({last_err})", file=sys.stderr)
    return []


# --------------------------------------------------------------------------- #
# Field parsing / cleaning
# --------------------------------------------------------------------------- #
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_WS_RE = re.compile(r"\s+")


def clean_text(value: Optional[str]) -> str:
    if not value:
        return ""
    text = _CTRL_RE.sub(" ", str(value))
    return _WS_RE.sub(" ", text).strip()


def clean_ticker(value: Optional[str]) -> str:
    t = clean_text(value).upper()
    if t in ("", "--", "N/A", "NA", "NONE", "<NA>"):
        return ""
    return t


def parse_date(value: Optional[str]) -> str:
    """MM/DD/YYYY (or similar) -> YYYY-MM-DD, bounded to a sane year window.

    Returns "" for missing/unparseable/out-of-window dates so they drop out of
    the disclosure-latency calculation rather than poisoning it.
    """
    raw = clean_text(value)
    if not raw or raw.upper() in ("N/A", "NA", "NONE"):
        return ""
    # Common explicit formats first.
    m = re.match(r"^(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})$", raw)
    year = month = day = None
    if m:
        month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if year < 100:
            year += 2000 if year < 50 else 1900
    else:
        m2 = re.match(r"^(\d{4})[/\-](\d{1,2})[/\-](\d{1,2})$", raw)  # ISO-ish
        if m2:
            year, month, day = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
    if year is None or month is None or day is None:
        return ""
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return ""
    if not (MIN_YEAR <= year <= MAX_YEAR):
        return ""
    try:
        from datetime import date
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def parse_amount(value: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    raw = clean_text(value)
    if not raw or raw.lower() in ("unknown", "--", "n/a", "na", "none"):
        return (None, None)
    nums = []
    for token in _NUM_RE.findall(raw):
        token = token.replace(",", "")
        try:
            nums.append(int(round(float(token))))
        except ValueError:
            continue
    if not nums:
        return (None, None)
    if len(nums) == 1:
        return (nums[0], nums[0])  # "Over $X", "$X +", "$X -", or an exact value
    lo, hi = nums[0], nums[-1]
    return (min(lo, hi), max(lo, hi))


def normalize_type(value: Optional[str]) -> Optional[str]:
    """Purchase -> Buy; Sale / Sale (Full) / Sale (Partial) -> Sell; else None."""
    t = clean_text(value).lower()
    if not t:
        return None
    if t.startswith("purchase") or t == "buy" or t == "p":
        return "Buy"
    if t.startswith("sale") or t == "sell" or t == "s":
        return "Sell"
    return None  # Exchange, Receive, N/A, etc. -> skipped by caller


def clean_name(value: Optional[str]) -> str:
    """Faithful display name with light honorific cleanup."""
    text = clean_text(value)
    if not text:
        return ""
    tokens = [tok for tok in text.split(" ") if tok.lower().strip(".") not in
              {h.strip(".") for h in HONORIFICS}]
    return " ".join(tokens).strip()


def name_first_last(name: str) -> Tuple[str, str]:
    tokens = [t for t in clean_name(name).split(" ") if t]
    if not tokens:
        return ("", "")
    # Drop trailing generational suffix for last-name detection.
    core = [t for t in tokens if t.lower().strip(".") not in {s.strip(".") for s in SUFFIXES}]
    if not core:
        core = tokens
    first = core[0]
    last = core[-1]
    return (first.casefold().strip(".,"), last.casefold().strip(".,"))


# --------------------------------------------------------------------------- #
# Legislator enrichment
# --------------------------------------------------------------------------- #
def build_legislator_lookup() -> Tuple[Dict[Tuple[str, str], Tuple[str, str]],
                                       Dict[str, Tuple[str, str]]]:
    """Return (first_last -> (party, state), unique_last -> (party, state))."""
    by_first_last: Dict[Tuple[str, str], Tuple[str, str]] = {}
    last_counts: Dict[str, set] = {}

    # Load historical first, then current, so current overrides on conflict.
    historical = fetch_csv_rows(LEGISLATORS_CSV_URLS[1:2] + LEGISLATORS_CSV_URLS[3:4],
                                "legislators-historical")
    current = fetch_csv_rows(LEGISLATORS_CSV_URLS[0:1] + LEGISLATORS_CSV_URLS[2:3],
                             "legislators-current")

    def ingest(rows: List[dict]) -> None:
        for r in rows:
            party = clean_text(r.get("party"))
            state = clean_text(r.get("state")).upper()
            first = clean_text(r.get("first_name")).casefold()
            last = clean_text(r.get("last_name")).casefold()
            nick = clean_text(r.get("nickname")).casefold()
            if not (last and (party or state)):
                continue
            val = (party, state)
            if first:
                by_first_last[(first, last)] = val
            if nick:
                by_first_last[(nick, last)] = val
            last_counts.setdefault(last, set()).add(val)

    ingest(historical)
    ingest(current)  # current wins on duplicate keys

    unique_last = {last: next(iter(vals)) for last, vals in last_counts.items()
                   if len(vals) == 1}
    print(f"[enrich] {len(by_first_last)} first+last keys, "
          f"{len(unique_last)} unambiguous last names", file=sys.stderr)
    return by_first_last, unique_last


def enrich(name: str,
           by_first_last: Dict[Tuple[str, str], Tuple[str, str]],
           unique_last: Dict[str, Tuple[str, str]]) -> Tuple[str, str]:
    first, last = name_first_last(name)
    if (first, last) in by_first_last:
        return by_first_last[(first, last)]
    if last in unique_last:
        return unique_last[last]
    return ("", "")


# --------------------------------------------------------------------------- #
# Transformation
# --------------------------------------------------------------------------- #
def transform(records: List[dict], chamber: str, name_field: str,
              by_first_last, unique_last) -> List[List]:
    rows: List[List] = []
    for rec in records:
        ttype = normalize_type(rec.get("type"))
        if ttype is None:
            continue  # skip Exchange / N/A / other
        name = clean_name(rec.get(name_field))
        if not name:
            continue
        party, state = enrich(name, by_first_last, unique_last)

        # House records carry a district like "TN07" -> reliable state code.
        district = clean_text(rec.get("district")).upper()
        if district[:2] in US_STATES:
            state = district[:2]

        amount_min, amount_max = parse_amount(rec.get("amount"))
        rows.append([
            name,
            chamber,
            party,
            state,
            clean_ticker(rec.get("ticker")),
            clean_text(rec.get("asset_description")),
            parse_date(rec.get("transaction_date")),
            parse_date(rec.get("disclosure_date")),  # blank for Senate (no field)
            ttype,
            "" if amount_min is None else amount_min,
            "" if amount_max is None else amount_max,
        ])
    return rows


def _sort_key(row: List):
    # Sort by transaction_date descending (blank dates last), then name/ticker.
    return (row[6] or "", row[0], row[4])


def cap_size(rows: List[List]) -> List[List]:
    if len(rows) <= MAX_ROWS:
        return rows
    print(f"[size] {len(rows)} rows > {MAX_ROWS}; keeping {RECENT_KEEP} most recent "
          f"+ all distinct politicians", file=sys.stderr)
    ordered = sorted(rows, key=_sort_key, reverse=True)
    kept = ordered[:RECENT_KEEP]
    have = {r[0] for r in kept}
    for r in ordered[RECENT_KEEP:]:
        if r[0] not in have:
            kept.append(r)
            have.add(r[0])
    return kept


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> int:
    by_first_last, unique_last = build_legislator_lookup()

    house = fetch_json(HOUSE_JSON_URLS, "house")
    senate = fetch_json(SENATE_JSON_URLS, "senate")

    if not house and not senate:
        print("FATAL: no trade data could be fetched from any source.", file=sys.stderr)
        return 1

    rows: List[List] = []
    rows += transform(house, "House", "representative", by_first_last, unique_last)
    rows += transform(senate, "Senate", "senator", by_first_last, unique_last)

    # Deterministic de-duplication of identical disclosed transactions.
    seen = set()
    deduped: List[List] = []
    for r in rows:
        key = tuple(r)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(r)

    deduped = cap_size(deduped)
    deduped.sort(key=_sort_key, reverse=True)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUT_PATH.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(COLUMNS)
        writer.writerows(deduped)

    distinct = len({r[0] for r in deduped})
    print(f"[done] wrote {len(deduped)} rows ({distinct} distinct politicians) "
          f"-> {OUT_PATH}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
