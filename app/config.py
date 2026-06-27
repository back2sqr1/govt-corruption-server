"""
Central configuration and domain reference data.

This module is the *single source of truth* for:
  - filesystem locations of the source CSVs,
  - tunable thresholds (e.g. the STOCK Act 45-day disclosure window),
  - the industry -> ticker mapping used for conflict-of-interest detection.

The mock-data generator (scripts/generate_mock_data.py) imports the industry
list and ticker map from here so the generated `industry_category_code` values
are guaranteed to match the keys used by the analytics layer. If these ever
drift apart, conflict detection silently returns nothing — so keep them here,
in one place.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List

# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
# BASE_DIR = the repository root (parent of the `app` package).
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Where the CSVs live. Override with the GOVT_DATA_DIR env var to point at a
# different dataset (e.g. real exports) without touching code.
DATA_DIR: Path = Path(os.environ.get("GOVT_DATA_DIR", BASE_DIR / "data"))

TRADES_CSV: Path = DATA_DIR / "congress_trades.csv"
CONTRIBUTIONS_CSV: Path = DATA_DIR / "campaign_contributions.csv"

# --------------------------------------------------------------------------- #
# Optional ("diverse") datasets
# --------------------------------------------------------------------------- #
# Beyond the two core CSVs, the server can serve any number of supplementary
# corruption/influence datasets. Each is OPTIONAL: if the file is absent the
# server still boots and simply reports the dataset as unavailable. They are
# exposed generically via /api/datasets and /api/datasets/{name}, which keeps
# the API self-describing and agent-friendly.
#
# Each entry: dataset key -> metadata. `filename` is resolved under DATA_DIR.
OPTIONAL_DATASETS: Dict[str, Dict[str, str]] = {
    "lobbying": {
        "filename": "lobbying.csv",
        "title": "Federal lobbying filings",
        "description": (
            "Lobbying registrations/reports (Senate LDA): who is paid how much to "
            "lobby on which issues. A legal proxy for influence spending."
        ),
        "source": "U.S. Senate Lobbying Disclosure Act (LDA) API — lda.senate.gov/api",
    },
    "legislators": {
        "filename": "legislators.csv",
        "title": "Member reference data",
        "description": (
            "Authoritative party / state / chamber / committee reference for members "
            "of Congress; used to enrich and cross-check the trades roster."
        ),
        "source": "unitedstates/congress-legislators (CC0)",
    },
    "prosecutions": {
        "filename": "prosecutions.csv",
        "title": "Public-corruption prosecutions",
        "description": (
            "Federal public-corruption prosecution/conviction statistics and notable "
            "cases — outcome context for the influence signals."
        ),
        "source": "DOJ Public Integrity Section annual reports",
    },
}

# --------------------------------------------------------------------------- #
# Domain thresholds
# --------------------------------------------------------------------------- #
# The STOCK Act requires disclosure of covered transactions within 45 days.
# A latency strictly greater than this is a late disclosure.
STOCK_ACT_LIMIT_DAYS: int = int(os.environ.get("STOCK_ACT_LIMIT_DAYS", 45))

# Pagination guards for /api/trades.
DEFAULT_PAGE_SIZE: int = 50
MAX_PAGE_SIZE: int = 500

# How many funding industries feed the "industries that fund them" conflict
# scan in the influence profile.
TOP_INDUSTRIES_FOR_PROFILE: int = 5

# --------------------------------------------------------------------------- #
# Industry -> representative tickers
# --------------------------------------------------------------------------- #
# A deliberately simple, hand-curated mapping. In production you would back this
# with a sector/GICS classification service; for analysis-flagging purposes a
# representative basket per industry is enough to surface "they trade what funds
# them" signals. KEYS here are the canonical `industry_category_code` values.
INDUSTRY_TICKER_MAP: Dict[str, List[str]] = {
    "Technology": ["AAPL", "MSFT", "GOOGL", "META", "NVDA", "AMZN", "ORCL", "CRM", "ADBE", "INTC"],
    "Real Estate": ["AMT", "PLD", "SPG", "O", "EQIX", "PSA", "CCI"],
    "Finance": ["JPM", "BAC", "GS", "WFC", "MS", "C", "BLK", "AXP"],
    "Healthcare": ["JNJ", "PFE", "UNH", "MRK", "ABBV", "LLY", "TMO"],
    "Energy": ["XOM", "CVX", "COP", "SLB", "EOG", "PSX"],
    "Defense": ["LMT", "RTX", "NOC", "GD", "BA", "LHX"],
    "Consumer Goods": ["PG", "KO", "PEP", "WMT", "MCD", "COST", "NKE"],
    "Telecom": ["T", "VZ", "TMUS"],
}

# Canonical list of industry codes (used by the generator and validators).
INDUSTRIES: List[str] = list(INDUSTRY_TICKER_MAP.keys())

# Reverse index: ticker -> industry. Built once at import time.
TICKER_INDUSTRY_MAP: Dict[str, str] = {
    ticker: industry
    for industry, tickers in INDUSTRY_TICKER_MAP.items()
    for ticker in tickers
}

# Keyword fallback for when a traded ticker is not in our basket but the asset
# description still hints at the industry (simple substring match, lower-cased).
INDUSTRY_KEYWORDS: Dict[str, List[str]] = {
    "Technology": ["tech", "software", "semiconductor", "cloud", "internet", "computer"],
    "Real Estate": ["real estate", "reit", "property", "realty", "homebuilder"],
    "Finance": ["bank", "financial", "capital", "insurance", "asset management"],
    "Healthcare": ["pharma", "health", "biotech", "medical", "therapeutic"],
    "Energy": ["energy", "oil", "gas", "petroleum", "renewable", "solar"],
    "Defense": ["defense", "aerospace", "aviation", "weapons", "military"],
    "Consumer Goods": ["consumer", "retail", "beverage", "food", "apparel"],
    "Telecom": ["telecom", "wireless", "communications", "broadband"],
}


def industry_for_ticker(ticker: str) -> str:
    """Return the industry for a ticker, or '' if unknown."""
    if not ticker:
        return ""
    return TICKER_INDUSTRY_MAP.get(ticker.strip().upper(), "")


def industry_for_description(description: str) -> str:
    """
    Best-effort keyword match of a free-text asset description to an industry.
    Returns the first industry whose keywords appear in the description, or ''.
    """
    if not description:
        return ""
    text = description.lower()
    for industry, keywords in INDUSTRY_KEYWORDS.items():
        if any(kw in text for kw in keywords):
            return industry
    return ""
