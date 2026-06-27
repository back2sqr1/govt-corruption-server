"""Cross-dataset influence analytics that combine trades, contributions, and lobbying."""
from __future__ import annotations

from typing import List

from fastapi import APIRouter

from .. import analytics
from ..schemas import IndustryPressure

router = APIRouter(prefix="/api/influence", tags=["influence"])


@router.get(
    "/industries",
    response_model=List[IndustryPressure],
    summary="Money-per-industry across trades, contributions, and lobbying",
    description=(
        "A 'follow the money' rollup: for each industry, the estimated congressional "
        "stock-trade volume, campaign contributions, and lobbying spend tracked by the "
        "server, sorted by total money. Lobbying figures are included when the optional "
        "lobbying dataset is loaded (0 otherwise)."
    ),
)
def industry_pressure() -> List[IndustryPressure]:
    return analytics.compute_industry_pressure()
