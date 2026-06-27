"""
Pydantic models for request validation and response serialization.

Every endpoint declares a `response_model` from this module so the OpenAPI /
Swagger schema is precise — which is what makes the API legible to both humans
and autonomous agents introspecting it.
"""
from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- #
# Controlled vocabularies (give clean dropdowns in Swagger + cheap validation)
# --------------------------------------------------------------------------- #
class Chamber(str, Enum):
    house = "House"
    senate = "Senate"


class TransactionType(str, Enum):
    buy = "Buy"
    sell = "Sell"


# --------------------------------------------------------------------------- #
# Core entities
# --------------------------------------------------------------------------- #
class Politician(BaseModel):
    politician_name: str = Field(..., examples=["Jane Smith"])
    chamber: Optional[str] = Field(None, examples=["House"])
    party: Optional[str] = Field(None, examples=["Democrat"])
    state: Optional[str] = Field(None, examples=["CA"])
    trade_count: int = Field(0, description="Number of disclosed trades on record.")


class Trade(BaseModel):
    politician_name: str
    chamber: Optional[str] = None
    party: Optional[str] = None
    state: Optional[str] = None
    ticker: Optional[str] = None
    asset_description: Optional[str] = None
    transaction_date: Optional[date] = None
    disclosure_date: Optional[date] = None
    transaction_type: Optional[str] = None
    amount_range_min: Optional[float] = None
    amount_range_max: Optional[float] = None


class TradesPage(BaseModel):
    """Paginated envelope for /api/trades."""
    total: int = Field(..., description="Total rows matching the filters (pre-pagination).")
    page: int
    page_size: int
    total_pages: int
    items: List[Trade]


class LateDisclosure(Trade):
    """A trade plus the computed disclosure latency."""
    disclosure_latency_days: int = Field(
        ..., description="disclosure_date - transaction_date, in days."
    )
    days_over_limit: int = Field(
        ..., description="How many days past the STOCK Act limit this filing was."
    )


# --------------------------------------------------------------------------- #
# Influence profile
# --------------------------------------------------------------------------- #
class VolumeBucket(BaseModel):
    """Estimated traded volume for one transaction side (Buy or Sell)."""
    trade_count: int
    estimated_total: float = Field(
        ..., description="Midpoint estimate: sum of (amount_range_min + amount_range_max) / 2."
    )
    min_total: float = Field(..., description="Lower bound: sum of amount_range_min.")
    max_total: float = Field(..., description="Upper bound: sum of amount_range_max.")


class IndustryContribution(BaseModel):
    industry_category_code: str
    total_contributed: float
    contribution_count: int


class ConflictFlag(BaseModel):
    """A traded ticker that falls in an industry which also funds the politician."""
    ticker: Optional[str] = None
    asset_description: Optional[str] = None
    matched_industry: str
    transaction_type: Optional[str] = None
    transaction_date: Optional[date] = None
    matched_via: str = Field(
        ..., description="'ticker' (basket match) or 'keyword' (description match)."
    )


class InfluenceProfile(BaseModel):
    politician_name: str
    chamber: Optional[str] = None
    party: Optional[str] = None
    state: Optional[str] = None

    trading_volume: Dict[str, VolumeBucket] = Field(
        ..., description="Estimated traded volume keyed by side: 'Buy' / 'Sell'."
    )
    top_industries: List[IndustryContribution] = Field(
        ..., description="Top industries funding this politician's campaign, by dollars."
    )
    potential_conflicts: List[ConflictFlag] = Field(
        ...,
        description="Trades whose industry overlaps the industries funding the campaign.",
    )
    conflict_count: int


# --------------------------------------------------------------------------- #
# Monitoring / discovery (agent-facing)
# --------------------------------------------------------------------------- #
class DatasetStatus(BaseModel):
    name: str
    title: str
    description: str
    source: str
    loaded: bool
    rows: int
    columns: List[str] = []
    loaded_at: Optional[str] = None
    error: Optional[str] = None


class HealthStatus(BaseModel):
    status: str = Field(..., examples=["ok"])
    data_loaded: bool
    trades_rows: int
    contributions_rows: int
    politicians: int
    loaded_at: Optional[datetime] = None
    stock_act_limit_days: int
    optional_datasets: Dict[str, bool] = Field(
        default_factory=dict,
        description="Map of supplementary dataset name -> whether it is currently loaded.",
    )


class DatasetPage(BaseModel):
    """Generic paginated envelope for an optional dataset's rows."""
    dataset: str
    title: str
    source: str
    total: int
    page: int
    page_size: int
    total_pages: int
    columns: List[str]
    items: List[Dict[str, Any]]


class PartyChamberBreakdown(BaseModel):
    by_party: Dict[str, int]
    by_chamber: Dict[str, int]
    by_state: Dict[str, int]


class Stats(BaseModel):
    politicians: int
    trades: int
    contributions: int
    politician_breakdown: PartyChamberBreakdown
    top_contributing_industries: List[IndustryContribution]
    estimated_total_trade_volume: float
    late_disclosure_count: int


class IndustryPressure(BaseModel):
    """Money flowing through one industry across all tracked channels."""
    industry: str
    trade_volume_estimate: float
    trade_count: int
    contribution_total: float
    contribution_count: int
    lobbying_total: float
    lobbying_count: int
    total_money: float


class LobbyingSpender(BaseModel):
    """A company/organization that paid for lobbying, with its total spend."""
    client: str
    total_amount: float
    filing_count: int
    lobbying_firms: int = Field(..., description="Distinct lobbying firms this client hired.")
    industry: Optional[str] = None
    top_issues: List[str] = Field(default_factory=list)


class LobbyingFirm(BaseModel):
    """A lobbying firm (registrant) and the money it collected."""
    registrant: str
    total_amount: float
    filing_count: int
    clients: int = Field(..., description="Distinct clients this firm represented.")


class Offender(BaseModel):
    politician_name: str
    metric: float = Field(..., description="The value that earned the ranking.")
    detail: Optional[str] = None


class AlertsSummary(BaseModel):
    """Rolled-up anomaly digest designed for an agent to poll on a schedule."""
    generated_at: datetime
    late_disclosure_count: int
    worst_late_disclosures: List[Offender]
    potential_conflict_count: int
    most_conflicted_politicians: List[Offender]
    stock_act_limit_days: int


class EndpointDoc(BaseModel):
    method: str
    path: str
    summary: str
    query_params: List[str] = []
    example: str


class Capabilities(BaseModel):
    """Machine-readable description of the API surface for agent discovery."""
    service: str
    version: str
    description: str
    docs_url: str
    openapi_url: str
    endpoints: List[EndpointDoc]
    industries: List[str]
    datasets: List[DatasetStatus] = Field(
        default_factory=list,
        description="Supplementary datasets available via /api/datasets, with load status.",
    )
