"""
Generate deterministic mock datasets for local development.

    python -m scripts.generate_mock_data

Writes data/congress_trades.csv and data/campaign_contributions.csv.

Design goals (so the headline features actually have something to show):
  * ONE shared politician roster feeds both files, so the influence-profile join
    is populated (not empty).
  * `industry_category_code` values come straight from app.config.INDUSTRIES, so
    they always match the keys used for conflict detection.
  * Each politician has an "affinity" industry that both funds them heavily AND
    that they trade into — guaranteeing real conflict flags.
  * A deliberate fraction of trades are disclosed late (>45 days) so the anomaly
    endpoint returns results.
"""
from __future__ import annotations

import csv
import random
from datetime import date, timedelta
from pathlib import Path

from app import config

# Deterministic output across runs.
RNG = random.Random(42)

# Anchor to a fixed date so generated dates are stable (no dependence on "today").
END_DATE = date(2026, 6, 1)
START_OFFSET_DAYS = 730  # trades span ~2 years before END_DATE

# Standard congressional disclosure amount brackets.
AMOUNT_BRACKETS = [
    (1001, 15000),
    (15001, 50000),
    (50001, 100000),
    (100001, 250000),
    (250001, 500000),
    (500001, 1000000),
    (1000001, 5000000),
]

FIRST_NAMES = [
    "Jane", "Robert", "Maria", "James", "Linda", "Michael", "Patricia", "David",
    "Susan", "Richard", "Karen", "Thomas", "Nancy", "Charles", "Betty", "Daniel",
    "Helen", "Mark", "Sandra", "Paul",
]
LAST_NAMES = [
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller", "Davis",
    "Rodriguez", "Martinez", "Hernandez", "Lopez", "Gonzalez", "Wilson", "Anderson",
    "Thomas", "Taylor", "Moore", "Jackson", "Martin",
]
PARTIES = ["Democrat", "Republican", "Independent"]
CHAMBERS = ["House", "Senate"]
STATES = ["CA", "TX", "NY", "FL", "PA", "OH", "IL", "GA", "NC", "MI", "WA", "AZ"]

CONTRIBUTOR_ORGS = [
    "Acme Capital", "Beacon Partners", "Cardinal Holdings", "Delta Industries",
    "Everest Group", "Frontier LLC", "Granite Advisors", "Horizon PAC",
]


def _random_date(end: date, span_days: int) -> date:
    return end - timedelta(days=RNG.randint(0, span_days))


def build_roster(n: int = 20):
    """Create n unique politicians, each with an affinity industry."""
    roster = []
    used = set()
    while len(roster) < n:
        name = f"{RNG.choice(FIRST_NAMES)} {RNG.choice(LAST_NAMES)}"
        if name in used:
            continue
        used.add(name)
        roster.append(
            {
                "politician_name": name,
                "chamber": RNG.choice(CHAMBERS),
                "party": RNG.choice(PARTIES),
                "state": RNG.choice(STATES),
                "affinity_industry": RNG.choice(config.INDUSTRIES),
            }
        )
    return roster


def build_trades(roster):
    rows = []
    for p in roster:
        n_trades = RNG.randint(4, 12)
        for _ in range(n_trades):
            # ~45% of trades land in the politician's funding (affinity) industry
            # to create genuine conflicts; the rest are spread across industries.
            if RNG.random() < 0.45:
                industry = p["affinity_industry"]
            else:
                industry = RNG.choice(config.INDUSTRIES)
            ticker = RNG.choice(config.INDUSTRY_TICKER_MAP[industry])

            tx_date = _random_date(END_DATE, START_OFFSET_DAYS)

            # Disclosure latency: mostly on-time, ~25% late (some egregiously so).
            if RNG.random() < 0.25:
                latency = RNG.randint(46, 400)  # late
            else:
                latency = RNG.randint(1, 45)    # compliant
            disclosure_date = tx_date + timedelta(days=latency)

            lo, hi = RNG.choice(AMOUNT_BRACKETS)
            rows.append(
                {
                    "politician_name": p["politician_name"],
                    "chamber": p["chamber"],
                    "party": p["party"],
                    "state": p["state"],
                    "ticker": ticker,
                    "asset_description": f"{ticker} - {industry} sector holding",
                    "transaction_date": tx_date.isoformat(),
                    "disclosure_date": disclosure_date.isoformat(),
                    "transaction_type": RNG.choice(["Buy", "Sell"]),
                    "amount_range_min": lo,
                    "amount_range_max": hi,
                }
            )
    RNG.shuffle(rows)
    return rows


def build_contributions(roster):
    rows = []
    for p in roster:
        n_contribs = RNG.randint(8, 20)
        for _ in range(n_contribs):
            # Heavily weight contributions toward the affinity industry so it
            # reliably ranks in the politician's top-5 funders.
            if RNG.random() < 0.5:
                industry = p["affinity_industry"]
            else:
                industry = RNG.choice(config.INDUSTRIES)
            org = RNG.choice(CONTRIBUTOR_ORGS)
            rows.append(
                {
                    "politician_name": p["politician_name"],
                    "contributor_name": f"{RNG.choice(FIRST_NAMES)} {RNG.choice(LAST_NAMES)}",
                    "contributor_organization": org,
                    "industry_category_code": industry,
                    "contribution_amount": RNG.choice([250, 500, 1000, 2500, 5000, 10000]),
                    "contribution_date": _random_date(END_DATE, START_OFFSET_DAYS).isoformat(),
                }
            )
    RNG.shuffle(rows)
    return rows


def _write_csv(path: Path, rows, fieldnames):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    roster = build_roster()
    trades = build_trades(roster)
    contributions = build_contributions(roster)

    _write_csv(
        config.TRADES_CSV,
        trades,
        [
            "politician_name", "chamber", "party", "state", "ticker",
            "asset_description", "transaction_date", "disclosure_date",
            "transaction_type", "amount_range_min", "amount_range_max",
        ],
    )
    _write_csv(
        config.CONTRIBUTIONS_CSV,
        contributions,
        [
            "politician_name", "contributor_name", "contributor_organization",
            "industry_category_code", "contribution_amount", "contribution_date",
        ],
    )

    late = sum(
        1 for r in trades
        if (date.fromisoformat(r["disclosure_date"]) - date.fromisoformat(r["transaction_date"])).days > 45
    )
    print(f"Wrote {len(trades)} trades -> {config.TRADES_CSV}")
    print(f"Wrote {len(contributions)} contributions -> {config.CONTRIBUTIONS_CSV}")
    print(f"  politicians: {len(roster)}   late disclosures (>45d): {late}")


if __name__ == "__main__":
    main()
