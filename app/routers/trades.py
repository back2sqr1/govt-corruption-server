"""Paginated, filterable access to disclosed trades."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from .. import analytics, config
from ..schemas import TradesPage, TransactionType

router = APIRouter(prefix="/api/trades", tags=["trades"])


@router.get(
    "",
    response_model=TradesPage,
    summary="List trades (paginated)",
    description="Disclosed congressional trades with optional ticker / type / minimum-amount filters.",
)
def get_trades(
    ticker: Optional[str] = Query(None, description="Filter by ticker symbol, e.g. 'AAPL'."),
    transaction_type: Optional[TransactionType] = Query(None, description="Buy or Sell."),
    min_amount: Optional[float] = Query(
        None,
        ge=0,
        description="Only trades whose amount_range_min is >= this value.",
    ),
    page: int = Query(1, ge=1, description="1-based page number."),
    page_size: int = Query(
        config.DEFAULT_PAGE_SIZE,
        ge=1,
        le=config.MAX_PAGE_SIZE,
        description=f"Rows per page (max {config.MAX_PAGE_SIZE}).",
    ),
) -> TradesPage:
    tx = transaction_type.value if transaction_type else None
    return analytics.query_trades(
        ticker=ticker,
        transaction_type=tx,
        min_amount=min_amount,
        page=page,
        page_size=page_size,
    )
