"""
Admin endpoint: hot-reload the in-memory datasets from disk.

This lets a background job grow the CSVs on disk and then refresh the live server
without restarting the process (which would briefly drop the public tunnel).

Guarded by a shared token. Set GOVT_ADMIN_TOKEN in the server's environment; if it
is unset the endpoint is disabled (returns 404) so it can never be hit by accident
on an open demo.
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

from ..data import store

router = APIRouter(prefix="/api/admin", tags=["admin"])

_TOKEN_FILE = Path(__file__).resolve().parent.parent.parent / ".admin_token"


def _expected_token() -> str | None:
    """Token from env, else from a local .admin_token file (gitignored)."""
    env = os.environ.get("GOVT_ADMIN_TOKEN")
    if env:
        return env
    if _TOKEN_FILE.exists():
        return _TOKEN_FILE.read_text().strip() or None
    return None


@router.post("/reload", include_in_schema=False)
def reload_data(token: str = Query(...)) -> dict:
    expected = _expected_token()
    if not expected:
        raise HTTPException(status_code=404, detail="Admin endpoint disabled.")
    if token != expected:
        raise HTTPException(status_code=403, detail="Bad admin token.")
    store.load()
    return {
        "status": "reloaded",
        "trades": int(len(store.trades)),
        "contributions": int(len(store.contributions)),
        "datasets": {n: int(len(df)) for n, df in store.optional.items()},
    }
