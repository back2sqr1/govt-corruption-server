"""
Agent-facing monitoring endpoints.

These are designed to be cheap to poll on a schedule: a health probe, aggregate
stats, and a rolled-up anomaly digest. Together with /api/capabilities (defined
in main.py) they let an autonomous agent understand and watch the service
without scraping the human docs.
"""
from __future__ import annotations

from fastapi import APIRouter

from .. import analytics, config
from ..data import store
from ..schemas import AlertsSummary, HealthStatus, Stats

router = APIRouter(prefix="/api", tags=["monitoring"])


@router.get(
    "/health",
    response_model=HealthStatus,
    summary="Liveness & data-freshness probe",
)
def health() -> HealthStatus:
    roster = store.politician_roster()
    return HealthStatus(
        status="ok" if store.is_loaded else "degraded",
        data_loaded=store.is_loaded,
        trades_rows=int(len(store.trades)),
        contributions_rows=int(len(store.contributions)),
        politicians=int(len(roster)),
        loaded_at=store.loaded_at,
        stock_act_limit_days=config.STOCK_ACT_LIMIT_DAYS,
        optional_datasets={
            name: bool(st.get("loaded")) for name, st in store.dataset_status.items()
        },
    )


@router.get(
    "/stats",
    response_model=Stats,
    summary="Aggregate dataset statistics",
)
def stats() -> Stats:
    return analytics.compute_stats()


@router.get(
    "/alerts",
    response_model=AlertsSummary,
    summary="Rolled-up anomaly digest (pollable)",
    description="A single call that summarizes late disclosures and potential conflicts.",
)
def alerts() -> AlertsSummary:
    return analytics.compute_alerts()
