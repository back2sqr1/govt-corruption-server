"""Endpoints for politicians and their consolidated influence profile."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, HTTPException, Path, Query

from .. import analytics
from ..schemas import Chamber, InfluenceProfile, Politician

router = APIRouter(prefix="/api/politicians", tags=["politicians"])


@router.get(
    "",
    response_model=List[Politician],
    summary="List politicians",
    description="All politicians on record, with optional filters for party, state, and chamber.",
)
def get_politicians(
    party: Optional[str] = Query(None, description="Filter by party, e.g. 'Democrat'."),
    state: Optional[str] = Query(None, description="Two-letter state code, e.g. 'CA'."),
    chamber: Optional[Chamber] = Query(None, description="House or Senate."),
) -> List[Politician]:
    chamber_val = chamber.value if chamber else None
    return analytics.list_politicians(party=party, state=state, chamber=chamber_val)


@router.get(
    "/{name}/influence-profile",
    response_model=InfluenceProfile,
    summary="Consolidated influence profile",
    description=(
        "Cross-references a politician's disclosed trading volume against the "
        "industries funding their campaign and flags trades that overlap those "
        "industries as potential conflicts of interest."
    ),
    responses={404: {"description": "Politician not found"}},
)
def get_influence_profile(
    name: str = Path(..., description="Politician's full name (case-insensitive)."),
) -> InfluenceProfile:
    profile = analytics.influence_profile(name)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"Politician not found: {name!r}")
    return profile
