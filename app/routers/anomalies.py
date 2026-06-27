"""Anomaly-detection endpoints."""
from __future__ import annotations

from typing import List

from fastapi import APIRouter, Query

from .. import analytics, config
from ..schemas import LateDisclosure

router = APIRouter(prefix="/api/anomalies", tags=["anomalies"])


@router.get(
    "/late-disclosures",
    response_model=List[LateDisclosure],
    summary="Late STOCK Act disclosures",
    description=(
        "Trades whose disclosure latency (disclosure_date - transaction_date) "
        "strictly exceeds the STOCK Act limit (default 45 days), sorted by the "
        "longest delay first."
    ),
)
def get_late_disclosures(
    limit_days: int = Query(
        config.STOCK_ACT_LIMIT_DAYS,
        ge=0,
        description="Override the disclosure-window threshold in days.",
    ),
) -> List[LateDisclosure]:
    return analytics.late_disclosures(limit_days=limit_days)
