"""Lobbying analytics: who is paying for influence and who is collecting it."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query

from .. import analytics, config
from ..data import store
from ..schemas import LobbyingFirm, LobbyingSpender

router = APIRouter(prefix="/api/lobbying", tags=["lobbying"])


def _require_lobbying():
    if store.get_optional("lobbying") is None:
        raise HTTPException(status_code=404, detail="Lobbying dataset not loaded.")


@router.get(
    "/top-spenders",
    response_model=List[LobbyingSpender],
    summary="Companies spending the most on lobbying",
    description=(
        "'What companies are giving what' — ranks client organizations by total "
        "lobbying spend (filing-level, de-duplicated), with the issues they lobby on "
        "and how many lobbying firms they hire. Optional `industry` filter."
    ),
)
def top_spenders(
    limit: int = Query(25, ge=1, le=200),
    industry: Optional[str] = Query(None, description=f"One of: {', '.join(config.INDUSTRIES)}"),
) -> List[LobbyingSpender]:
    _require_lobbying()
    return analytics.lobbying_top_spenders(limit=limit, industry=industry)


@router.get(
    "/top-firms",
    response_model=List[LobbyingFirm],
    summary="Lobbying firms collecting the most",
    description="Ranks registrants (lobbying firms) by total reported income/expenses handled.",
)
def top_firms(limit: int = Query(25, ge=1, le=200)) -> List[LobbyingFirm]:
    _require_lobbying()
    return analytics.lobbying_top_firms(limit=limit)
