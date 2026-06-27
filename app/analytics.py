"""
Analytics layer.

Pure functions that turn the in-memory DataFrames into the structured payloads
the API returns. Keeping these out of the routers means they're independently
testable and the HTTP layer stays thin.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timezone
from typing import Dict, List, Optional, Tuple

import pandas as pd

from . import config
from .data import store

# Public columns that map onto the Trade schema.
TRADE_FIELDS = [
    "politician_name", "chamber", "party", "state", "ticker", "asset_description",
    "transaction_date", "disclosure_date", "transaction_type",
    "amount_range_min", "amount_range_max",
]


# --------------------------------------------------------------------------- #
# Value cleaning helpers (pandas NaN/NaT -> JSON-friendly None / date)
# --------------------------------------------------------------------------- #
def _clean(value):
    if value is None:
        return None
    if isinstance(value, (pd.Timestamp,)):
        return None if pd.isna(value) else value.date()
    # Scalars: floats may be NaN.
    try:
        if isinstance(value, float) and math.isnan(value):
            return None
    except TypeError:
        pass
    return value


def _trade_records(df: pd.DataFrame, extra_fields: Optional[List[str]] = None) -> List[dict]:
    """Convert a trades DataFrame slice into cleaned dict records."""
    fields = TRADE_FIELDS + (extra_fields or [])
    fields = [f for f in fields if f in df.columns]
    if df.empty:
        return []
    return [{f: _clean(rec[f]) for f in fields} for rec in df[fields].to_dict("records")]


def _midpoint(df: pd.DataFrame) -> pd.Series:
    """Per-row midpoint estimate of the amount range (NaN-safe)."""
    lo = df["amount_range_min"].fillna(0)
    hi = df["amount_range_max"].fillna(df["amount_range_min"]).fillna(0)
    return (lo + hi) / 2.0


# --------------------------------------------------------------------------- #
# Politicians
# --------------------------------------------------------------------------- #
def list_politicians(
    party: Optional[str] = None,
    state: Optional[str] = None,
    chamber: Optional[str] = None,
) -> List[dict]:
    roster = store.politician_roster()
    if roster.empty:
        return []

    if party:
        roster = roster[roster["party"].astype(str).str.casefold() == party.casefold()]
    if state:
        roster = roster[roster["state"].astype(str).str.casefold() == state.casefold()]
    if chamber:
        roster = roster[roster["chamber"].astype(str).str.casefold() == chamber.casefold()]

    roster = roster.sort_values("politician_name")
    out = []
    for rec in roster.to_dict("records"):
        out.append(
            {
                "politician_name": rec["politician_name"],
                "chamber": _clean(rec["chamber"]),
                "party": _clean(rec["party"]),
                "state": _clean(rec["state"]),
                "trade_count": int(rec["trade_count"]),
            }
        )
    return out


# --------------------------------------------------------------------------- #
# Trades (paginated)
# --------------------------------------------------------------------------- #
def query_trades(
    ticker: Optional[str] = None,
    transaction_type: Optional[str] = None,
    min_amount: Optional[float] = None,
    page: int = 1,
    page_size: int = config.DEFAULT_PAGE_SIZE,
) -> dict:
    df = store.trades
    if not df.empty:
        if ticker:
            df = df[df["ticker"] == ticker.strip().upper()]
        if transaction_type:
            df = df[df["transaction_type"].str.casefold() == transaction_type.casefold()]
        if min_amount is not None:
            df = df[df["amount_range_min"].fillna(0) >= min_amount]

    total = int(len(df))
    total_pages = max(1, math.ceil(total / page_size)) if total else 0
    start = (page - 1) * page_size
    end = start + page_size

    # Stable, useful default ordering: most recent transactions first.
    if not df.empty:
        df = df.sort_values("transaction_date", ascending=False, na_position="last")

    page_df = df.iloc[start:end] if not df.empty else df
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "items": _trade_records(page_df),
    }


# --------------------------------------------------------------------------- #
# Anomaly: late disclosures
# --------------------------------------------------------------------------- #
def late_disclosures(limit_days: int = config.STOCK_ACT_LIMIT_DAYS) -> List[dict]:
    df = store.trades
    if df.empty:
        return []
    # Strictly greater than the limit; drop rows with unknown latency.
    mask = df["_latency_days"].notna() & (df["_latency_days"] > limit_days)
    late = df[mask].sort_values("_latency_days", ascending=False)

    records = _trade_records(late, extra_fields=["_latency_days"])
    out = []
    for rec in records:
        latency = int(rec.pop("_latency_days"))
        rec["disclosure_latency_days"] = latency
        rec["days_over_limit"] = latency - limit_days
        out.append(rec)
    return out


# --------------------------------------------------------------------------- #
# Influence profile
# --------------------------------------------------------------------------- #
def _volume_by_side(trades_df: pd.DataFrame) -> Dict[str, dict]:
    """Estimated traded volume split into Buy / Sell buckets."""
    buckets: Dict[str, dict] = {}
    for side in ("Buy", "Sell"):
        side_df = trades_df[trades_df["transaction_type"].str.casefold() == side.casefold()]
        if side_df.empty:
            buckets[side] = {
                "trade_count": 0, "estimated_total": 0.0, "min_total": 0.0, "max_total": 0.0,
            }
            continue
        buckets[side] = {
            "trade_count": int(len(side_df)),
            "estimated_total": round(float(_midpoint(side_df).sum()), 2),
            "min_total": round(float(side_df["amount_range_min"].fillna(0).sum()), 2),
            "max_total": round(
                float(side_df["amount_range_max"].fillna(side_df["amount_range_min"]).fillna(0).sum()),
                2,
            ),
        }
    return buckets


def _top_industries(contrib_df: pd.DataFrame, top_n: int) -> List[dict]:
    if contrib_df.empty:
        return []
    grouped = (
        contrib_df.groupby("industry_category_code")
        .agg(
            total_contributed=("contribution_amount", "sum"),
            contribution_count=("contribution_amount", "size"),
        )
        .reset_index()
        .sort_values("total_contributed", ascending=False)
        .head(top_n)
    )
    return [
        {
            "industry_category_code": rec["industry_category_code"],
            "total_contributed": round(float(rec["total_contributed"]), 2),
            "contribution_count": int(rec["contribution_count"]),
        }
        for rec in grouped.to_dict("records")
    ]


def _conflicts(trades_df: pd.DataFrame, funding_industries: set) -> List[dict]:
    """Flag trades whose industry overlaps the funding industries."""
    if trades_df.empty or not funding_industries:
        return []
    flags: List[dict] = []
    for rec in trades_df[
        ["ticker", "asset_description", "transaction_type", "transaction_date"]
    ].to_dict("records"):
        ticker = (rec.get("ticker") or "").strip().upper()
        matched_industry = config.industry_for_ticker(ticker)
        matched_via = "ticker"
        if not matched_industry:
            matched_industry = config.industry_for_description(str(rec.get("asset_description") or ""))
            matched_via = "keyword"
        if matched_industry and matched_industry in funding_industries:
            flags.append(
                {
                    "ticker": ticker or None,
                    "asset_description": _clean(rec.get("asset_description")),
                    "matched_industry": matched_industry,
                    "transaction_type": _clean(rec.get("transaction_type")),
                    "transaction_date": _clean(rec.get("transaction_date")),
                    "matched_via": matched_via,
                }
            )
    return flags


def influence_profile(name: str) -> Optional[dict]:
    """Consolidated profile, or None if the politician is unknown."""
    key = store.find_politician_key(name)
    if key is None:
        return None

    p_trades = store.trades[store.trades["_name_key"] == key]
    p_contribs = store.contributions[store.contributions["_name_key"] == key]

    # Attributes come from the trades roster; fall back to the raw name if the
    # person only appears in the contributions table.
    roster = store.politician_roster()
    roster_row = roster[roster["_name_key"] == key]
    if not roster_row.empty:
        r = roster_row.iloc[0]
        display_name, chamber, party, state = (
            r["politician_name"], _clean(r["chamber"]), _clean(r["party"]), _clean(r["state"]),
        )
    else:
        display_name = (
            p_contribs["politician_name"].iloc[0] if not p_contribs.empty else name
        )
        chamber = party = state = None

    top = _top_industries(p_contribs, config.TOP_INDUSTRIES_FOR_PROFILE)
    funding_industries = {row["industry_category_code"] for row in top}
    conflicts = _conflicts(p_trades, funding_industries)

    return {
        "politician_name": display_name,
        "chamber": chamber,
        "party": party,
        "state": state,
        "trading_volume": _volume_by_side(p_trades),
        "top_industries": top,
        "potential_conflicts": conflicts,
        "conflict_count": len(conflicts),
    }


# --------------------------------------------------------------------------- #
# Monitoring: stats & alerts
# --------------------------------------------------------------------------- #
def compute_stats() -> dict:
    roster = store.politician_roster()
    trades = store.trades
    contribs = store.contributions

    def _counts(col: str) -> Dict[str, int]:
        if roster.empty:
            return {}
        return {str(k): int(v) for k, v in roster[col].fillna("Unknown").value_counts().items()}

    est_volume = round(float(_midpoint(trades).sum()), 2) if not trades.empty else 0.0

    return {
        "politicians": int(len(roster)),
        "trades": int(len(trades)),
        "contributions": int(len(contribs)),
        "politician_breakdown": {
            "by_party": _counts("party"),
            "by_chamber": _counts("chamber"),
            "by_state": _counts("state"),
        },
        "top_contributing_industries": _top_industries(contribs, len(config.INDUSTRIES)),
        "estimated_total_trade_volume": est_volume,
        "late_disclosure_count": len(late_disclosures()),
    }


def lobbying_top_spenders(limit: int = 25, industry: Optional[str] = None) -> List[dict]:
    """
    'What companies are giving what' — aggregate lobbying spend by CLIENT (the
    company/organization paying for lobbying). Collapses multi-activity filings to
    one record before summing so a company isn't double-counted for filing several
    issues on one report.
    """
    df = store.get_optional("lobbying")
    if df is None or df.empty:
        return []
    d = df.copy()
    d["amount"] = pd.to_numeric(d["amount"], errors="coerce").fillna(0)
    if industry:
        d = d[d["industry_category_code"] == industry]
    if d.empty:
        return []

    # One filing can appear as several activity rows that all share the same amount.
    # Collapse to filing level for an honest per-company total.
    filings = d.drop_duplicates(
        subset=["filing_year", "filing_period", "registrant", "client", "amount"]
    )

    out: List[dict] = []
    for client, grp in filings.groupby("client"):
        acts = d[d["client"] == client]
        industries = [i for i in acts["industry_category_code"].dropna().unique() if str(i).strip()]
        top_issues = (
            acts["issue_code"].dropna().value_counts().head(3).index.tolist()
        )
        out.append({
            "client": str(client),
            "total_amount": round(float(grp["amount"].sum()), 2),
            "filing_count": int(len(grp)),
            "lobbying_firms": int(acts["registrant"].nunique()),
            "industry": (industries[0] if industries else None),
            "top_issues": top_issues,
        })
    out.sort(key=lambda r: r["total_amount"], reverse=True)
    return out[:limit]


def lobbying_top_firms(limit: int = 25) -> List[dict]:
    """Aggregate by REGISTRANT (the lobbying firm being paid) — who is collecting the money."""
    df = store.get_optional("lobbying")
    if df is None or df.empty:
        return []
    d = df.copy()
    d["amount"] = pd.to_numeric(d["amount"], errors="coerce").fillna(0)
    filings = d.drop_duplicates(
        subset=["filing_year", "filing_period", "registrant", "client", "amount"]
    )
    out: List[dict] = []
    for registrant, grp in filings.groupby("registrant"):
        out.append({
            "registrant": str(registrant),
            "total_amount": round(float(grp["amount"].sum()), 2),
            "filing_count": int(len(grp)),
            "clients": int(grp["client"].nunique()),
        })
    out.sort(key=lambda r: r["total_amount"], reverse=True)
    return out[:limit]


def compute_industry_pressure() -> List[dict]:
    """
    Cross-dataset 'follow the money' view: for each canonical industry, aggregate
    money flowing through all three channels we track —
      * estimated stock-trade volume (trades whose ticker maps to the industry),
      * campaign contributions tagged to the industry,
      * lobbying spend tagged to the industry (if the lobbying dataset is loaded).
    Sorted by total money across channels, descending. Degrades gracefully when the
    optional lobbying dataset is absent (lobbying_total = 0).
    """
    trades = store.trades
    contribs = store.contributions
    lobbying = store.get_optional("lobbying")

    # Pre-compute industry per trade row from the ticker.
    trade_industry = None
    trade_mid = None
    if not trades.empty:
        trade_industry = trades["ticker"].map(config.industry_for_ticker)
        trade_mid = _midpoint(trades)

    out: List[dict] = []
    for industry in config.INDUSTRIES:
        # Trades
        if trade_industry is not None:
            mask = trade_industry == industry
            t_vol = round(float(trade_mid[mask].sum()), 2)
            t_cnt = int(mask.sum())
        else:
            t_vol, t_cnt = 0.0, 0

        # Contributions
        if not contribs.empty:
            cmask = contribs["industry_category_code"] == industry
            c_total = round(float(contribs.loc[cmask, "contribution_amount"].fillna(0).sum()), 2)
            c_cnt = int(cmask.sum())
        else:
            c_total, c_cnt = 0.0, 0

        # Lobbying (optional)
        l_total, l_cnt = 0.0, 0
        if lobbying is not None and not lobbying.empty and "industry_category_code" in lobbying.columns:
            lmask = lobbying["industry_category_code"] == industry
            l_cnt = int(lmask.sum())
            if "amount" in lobbying.columns:
                l_total = round(float(pd.to_numeric(lobbying.loc[lmask, "amount"], errors="coerce").fillna(0).sum()), 2)

        out.append({
            "industry": industry,
            "trade_volume_estimate": t_vol,
            "trade_count": t_cnt,
            "contribution_total": c_total,
            "contribution_count": c_cnt,
            "lobbying_total": l_total,
            "lobbying_count": l_cnt,
            "total_money": round(t_vol + c_total + l_total, 2),
        })

    out.sort(key=lambda r: r["total_money"], reverse=True)
    return out


def compute_alerts() -> dict:
    """Rolled-up anomaly digest for scheduled agent polling."""
    late = late_disclosures()
    worst = [
        {
            "politician_name": d["politician_name"],
            "metric": float(d["disclosure_latency_days"]),
            "detail": f"{d.get('ticker') or 'n/a'} filed {d['disclosure_latency_days']}d after trade "
                      f"({d['days_over_limit']}d over limit)",
        }
        for d in late[:5]
    ]

    # Conflicts across the whole roster (datasets are small enough to scan).
    roster = store.politician_roster()
    conflict_counts: List[Tuple[str, int]] = []
    total_conflicts = 0
    for rec in roster.to_dict("records"):
        prof = influence_profile(rec["politician_name"])
        if not prof:
            continue
        c = prof["conflict_count"]
        total_conflicts += c
        if c > 0:
            conflict_counts.append((rec["politician_name"], c))

    conflict_counts.sort(key=lambda x: x[1], reverse=True)
    most_conflicted = [
        {"politician_name": n, "metric": float(c), "detail": f"{c} trade(s) in funding industries"}
        for n, c in conflict_counts[:5]
    ]

    return {
        "generated_at": datetime.now(timezone.utc),
        "late_disclosure_count": len(late),
        "worst_late_disclosures": worst,
        "potential_conflict_count": total_conflicts,
        "most_conflicted_politicians": most_conflicted,
        "stock_act_limit_days": config.STOCK_ACT_LIMIT_DAYS,
    }
