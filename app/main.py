"""
FastAPI application entrypoint.

Run with:
    uvicorn app.main:app --reload

Swagger UI is served at /docs, ReDoc at /redoc, the raw schema at /openapi.json,
and a machine-readable capability map at /api/capabilities.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse

from . import __version__, config
from .data import store
from .routers import (
    admin, anomalies, datasets, influence, lobbying, monitoring, politicians, trades,
)
from .schemas import Capabilities, DatasetStatus, EndpointDoc


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Load the datasets into memory once, at startup."""
    store.load()
    yield
    # Nothing to tear down — DataFrames are GC'd with the process.


app = FastAPI(
    title="Govt Corruption Server",
    version=__version__,
    description=(
        "Aggregates US congressional stock-trading disclosures and campaign-finance "
        "data so analysts (and agents) can flag conflicts of interest, suspicious "
        "timing, and late STOCK Act disclosures.\n\n"
        "Start at **/api/capabilities** for a machine-readable map of the API."
    ),
    lifespan=lifespan,
)


# --------------------------------------------------------------------------- #
# Validation errors -> 400 (the task asks for 400 on bad query parameters).
# Every endpoint is a parameter-only GET, so request-validation failures here
# are always malformed query/path params.
# --------------------------------------------------------------------------- #
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=400,
        content={"detail": exc.errors(), "message": "Invalid request parameters."},
    )


# --------------------------------------------------------------------------- #
# Routers
# --------------------------------------------------------------------------- #
app.include_router(politicians.router)
app.include_router(trades.router)
app.include_router(anomalies.router)
app.include_router(monitoring.router)
app.include_router(datasets.router)
app.include_router(influence.router)
app.include_router(lobbying.router)
app.include_router(admin.router)


# --------------------------------------------------------------------------- #
# Root + discovery
# --------------------------------------------------------------------------- #
@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/docs")


@app.get(
    "/api/capabilities",
    response_model=Capabilities,
    tags=["monitoring"],
    summary="Machine-readable API capability map",
)
def capabilities() -> Capabilities:
    endpoints = [
        EndpointDoc(
            method="GET", path="/api/politicians",
            summary="List politicians with optional party/state/chamber filters.",
            query_params=["party", "state", "chamber"],
            example="/api/politicians?party=Democrat&chamber=Senate",
        ),
        EndpointDoc(
            method="GET", path="/api/politicians/{name}/influence-profile",
            summary="Consolidated trading-volume + funding + conflict profile.",
            query_params=[],
            example="/api/politicians/Jane%20Smith/influence-profile",
        ),
        EndpointDoc(
            method="GET", path="/api/trades",
            summary="Paginated trades; filter by ticker, transaction_type, min_amount.",
            query_params=["ticker", "transaction_type", "min_amount", "page", "page_size"],
            example="/api/trades?ticker=AAPL&transaction_type=Buy&min_amount=50000&page=1",
        ),
        EndpointDoc(
            method="GET", path="/api/anomalies/late-disclosures",
            summary="Trades disclosed >45 days after the transaction, worst first.",
            query_params=["limit_days"],
            example="/api/anomalies/late-disclosures",
        ),
        EndpointDoc(
            method="GET", path="/api/health",
            summary="Liveness probe with row counts and load freshness.",
            query_params=[], example="/api/health",
        ),
        EndpointDoc(
            method="GET", path="/api/stats",
            summary="Aggregate dataset statistics and breakdowns.",
            query_params=[], example="/api/stats",
        ),
        EndpointDoc(
            method="GET", path="/api/alerts",
            summary="Rolled-up anomaly digest for scheduled polling.",
            query_params=[], example="/api/alerts",
        ),
        EndpointDoc(
            method="GET", path="/api/datasets",
            summary="List supplementary corruption datasets and their load status.",
            query_params=[], example="/api/datasets",
        ),
        EndpointDoc(
            method="GET", path="/api/datasets/{name}",
            summary="Paginated, filterable rows of one supplementary dataset.",
            query_params=["column", "contains", "equals", "page", "page_size"],
            example="/api/datasets/lobbying?column=industry_category_code&equals=Defense",
        ),
        EndpointDoc(
            method="GET", path="/api/influence/industries",
            summary="Money per industry across trades, contributions, and lobbying.",
            query_params=[], example="/api/influence/industries",
        ),
        EndpointDoc(
            method="GET", path="/api/lobbying/top-spenders",
            summary="Companies spending the most on lobbying, with issues & firms.",
            query_params=["limit", "industry"],
            example="/api/lobbying/top-spenders?limit=25&industry=Defense",
        ),
        EndpointDoc(
            method="GET", path="/api/lobbying/top-firms",
            summary="Lobbying firms collecting the most money.",
            query_params=["limit"], example="/api/lobbying/top-firms",
        ),
    ]
    return Capabilities(
        service="Govt Corruption Server",
        version=__version__,
        description="Congressional trading & campaign-finance conflict-of-interest analytics.",
        docs_url="/docs",
        openapi_url="/openapi.json",
        endpoints=endpoints,
        industries=config.INDUSTRIES,
        datasets=[DatasetStatus(**store.dataset_status[n]) for n in config.OPTIONAL_DATASETS],
    )
