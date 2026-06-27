"""
Generic serving layer for the supplementary ("diverse") corruption datasets.

Any dataset registered in config.OPTIONAL_DATASETS (lobbying, legislators,
prosecutions, ...) is exposed here without bespoke code:

  GET /api/datasets            -> list every dataset + load status + schema
  GET /api/datasets/{name}     -> paginated rows, with light filtering

This keeps the API self-describing: an agent can discover what data exists,
inspect each dataset's columns, then page through it — no prior knowledge of
the specific schema required.
"""
from __future__ import annotations

import math
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query

from .. import config
from ..data import store
from ..schemas import DatasetPage, DatasetStatus

router = APIRouter(prefix="/api/datasets", tags=["datasets"])


def _statuses() -> List[DatasetStatus]:
    return [DatasetStatus(**store.dataset_status[name]) for name in config.OPTIONAL_DATASETS]


@router.get(
    "",
    response_model=List[DatasetStatus],
    summary="List supplementary datasets",
    description="Every optional dataset the server knows about, whether it is loaded, and its columns.",
)
def list_datasets() -> List[DatasetStatus]:
    return _statuses()


@router.get(
    "/{name}",
    response_model=DatasetPage,
    summary="Read a dataset (paginated + filterable)",
    description=(
        "Paginated rows of a single supplementary dataset. Optional `column`+`contains` "
        "do a case-insensitive substring filter; `column` alone with `equals` does an "
        "exact match. Use GET /api/datasets to discover valid dataset names and columns."
    ),
    responses={404: {"description": "Unknown or unloaded dataset"}},
)
def read_dataset(
    name: str,
    column: Optional[str] = Query(None, description="Column to filter on (must exist in the dataset)."),
    contains: Optional[str] = Query(None, description="Case-insensitive substring to match within `column`."),
    equals: Optional[str] = Query(None, description="Exact (case-insensitive) value to match within `column`."),
    page: int = Query(1, ge=1),
    page_size: int = Query(config.DEFAULT_PAGE_SIZE, ge=1, le=config.MAX_PAGE_SIZE),
) -> DatasetPage:
    if name not in config.OPTIONAL_DATASETS:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown dataset {name!r}. Known: {list(config.OPTIONAL_DATASETS)}",
        )
    df = store.get_optional(name)
    if df is None:
        status = store.dataset_status.get(name, {})
        raise HTTPException(
            status_code=404,
            detail=f"Dataset {name!r} is not loaded ({status.get('error', 'unavailable')}).",
        )

    meta = config.OPTIONAL_DATASETS[name]

    # Optional filtering.
    if column is not None:
        if column not in df.columns:
            raise HTTPException(
                status_code=400,
                detail=f"Column {column!r} not in dataset {name!r}. Columns: {list(df.columns)}",
            )
        if equals is not None:
            df = df[df[column].astype(str).str.casefold() == equals.casefold()]
        elif contains is not None:
            df = df[df[column].astype(str).str.casefold().str.contains(contains.casefold(), na=False)]
    elif contains is not None or equals is not None:
        raise HTTPException(
            status_code=400,
            detail="`contains`/`equals` require `column` to be specified.",
        )

    total = int(len(df))
    total_pages = max(1, math.ceil(total / page_size)) if total else 0
    start = (page - 1) * page_size
    page_df = df.iloc[start:start + page_size]

    # NaN -> None for clean JSON.
    items = [
        {k: (None if (isinstance(v, float) and math.isnan(v)) else v) for k, v in rec.items()}
        for rec in page_df.to_dict("records")
    ]

    return DatasetPage(
        dataset=name,
        title=meta.get("title", name),
        source=meta.get("source", ""),
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        columns=list(df.columns),
        items=items,
    )
