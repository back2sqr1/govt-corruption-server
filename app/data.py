"""
In-memory data store.

Loads the two source CSVs into pandas DataFrames once at startup and exposes
them through a small singleton (`store`). Keeping the data in a single object
(rather than module-level globals) makes it trivial to reload, swap datasets in
tests, and reason about freshness via `loaded_at`.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

from . import config

# Columns we require in each file. Missing columns fail loudly at startup
# rather than producing confusing empty results at request time.
REQUIRED_TRADE_COLS = {
    "politician_name", "chamber", "party", "state", "ticker", "asset_description",
    "transaction_date", "disclosure_date", "transaction_type",
    "amount_range_min", "amount_range_max",
}
REQUIRED_CONTRIB_COLS = {
    "politician_name", "contributor_name", "contributor_organization",
    "industry_category_code", "contribution_amount", "contribution_date",
}


def _name_key(series: pd.Series) -> pd.Series:
    """Normalize a name column for case/whitespace-insensitive matching."""
    return series.fillna("").astype(str).str.strip().str.casefold()


# Name-suffix tokens dropped when extracting first/last names for cross-dataset joins.
_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def _simple_name_key(token: str) -> str:
    """Lowercase, strip non-alphanumerics — for exact name-part matching."""
    return "".join(ch for ch in str(token).lower() if ch.isalnum())


def _split_first_last(display_name: str) -> tuple:
    """Extract a normalized (first, last) pair from a messy display name like
    'David A Perdue , Jr' -> ('david', 'perdue'). Conservative: first token and
    last non-suffix token, used only to fill MISSING attributes."""
    cleaned = str(display_name).replace(",", " ")
    tokens = [t for t in cleaned.split() if t]
    tokens = [t for t in tokens if _simple_name_key(t) not in _NAME_SUFFIXES]
    # Drop trailing single-letter middle initials so a real surname remains last.
    while len(tokens) > 1 and len(_simple_name_key(tokens[-1])) == 1:
        tokens.pop()
    if not tokens:
        return ("", "")
    first = _simple_name_key(tokens[0])
    last = _simple_name_key(tokens[-1]) if len(tokens) > 1 else ""
    return (first, last)


class DataStore:
    """Holds the loaded datasets and derived lookups."""

    def __init__(self) -> None:
        self.trades: pd.DataFrame = pd.DataFrame()
        self.contributions: pd.DataFrame = pd.DataFrame()
        self.loaded_at: Optional[datetime] = None
        # Optional supplementary datasets, keyed by name (see config.OPTIONAL_DATASETS).
        self.optional: Dict[str, pd.DataFrame] = {}
        # Per-dataset status for /api/health and /api/datasets.
        self.dataset_status: Dict[str, dict] = {}
        # Cached, enriched politician roster (built lazily, invalidated on reload).
        self._roster_cache: Optional[pd.DataFrame] = None
        self.enrichment_stats: dict = {}

    # ------------------------------------------------------------------ #
    # Loading
    # ------------------------------------------------------------------ #
    def load(
        self,
        trades_csv: Optional[Path] = None,
        contributions_csv: Optional[Path] = None,
    ) -> None:
        """Load (or reload) both CSVs into memory."""
        trades_csv = trades_csv or config.TRADES_CSV
        contributions_csv = contributions_csv or config.CONTRIBUTIONS_CSV

        for path in (trades_csv, contributions_csv):
            if not Path(path).exists():
                raise RuntimeError(
                    f"Data file not found: {path}\n"
                    "Generate the mock dataset first:\n"
                    "    python -m scripts.generate_mock_data\n"
                    "or point GOVT_DATA_DIR at a directory containing the CSVs."
                )

        trades = pd.read_csv(trades_csv)
        contribs = pd.read_csv(contributions_csv)

        self._validate(trades, REQUIRED_TRADE_COLS, trades_csv)
        self._validate(contribs, REQUIRED_CONTRIB_COLS, contributions_csv)

        # --- Normalize trades --------------------------------------------------
        trades["transaction_date"] = pd.to_datetime(trades["transaction_date"], errors="coerce")
        trades["disclosure_date"] = pd.to_datetime(trades["disclosure_date"], errors="coerce")
        trades["ticker"] = trades["ticker"].fillna("").astype(str).str.strip().str.upper()
        trades["transaction_type"] = trades["transaction_type"].astype(str).str.strip().str.title()
        trades["amount_range_min"] = pd.to_numeric(trades["amount_range_min"], errors="coerce")
        trades["amount_range_max"] = pd.to_numeric(trades["amount_range_max"], errors="coerce")
        trades["_name_key"] = _name_key(trades["politician_name"])
        # Pre-compute disclosure latency once.
        trades["_latency_days"] = (
            trades["disclosure_date"] - trades["transaction_date"]
        ).dt.days

        # --- Normalize contributions ------------------------------------------
        contribs["contribution_date"] = pd.to_datetime(
            contribs["contribution_date"], errors="coerce"
        )
        contribs["contribution_amount"] = pd.to_numeric(
            contribs["contribution_amount"], errors="coerce"
        )
        contribs["industry_category_code"] = (
            contribs["industry_category_code"].fillna("").astype(str).str.strip()
        )
        contribs["_name_key"] = _name_key(contribs["politician_name"])

        self.trades = trades
        self.contributions = contribs
        self.loaded_at = datetime.now(timezone.utc)
        self._roster_cache = None  # invalidate any prior cache on reload

        # Optional datasets must never break startup.
        self._load_optional()

    def _load_optional(self) -> None:
        """
        Load each supplementary dataset listed in config.OPTIONAL_DATASETS.
        Missing files or parse errors are recorded in `dataset_status` rather than
        raised, so the core server stays up regardless of which extras are present.
        """
        self.optional = {}
        self.dataset_status = {}
        for name, meta in config.OPTIONAL_DATASETS.items():
            path = config.DATA_DIR / meta["filename"]
            status = {
                "name": name,
                "title": meta.get("title", name),
                "description": meta.get("description", ""),
                "source": meta.get("source", ""),
                "filename": meta["filename"],
                "loaded": False,
                "rows": 0,
                "columns": [],
                "loaded_at": None,
                "error": None,
            }
            if not path.exists():
                status["error"] = "file not present"
                self.dataset_status[name] = status
                continue
            try:
                df = pd.read_csv(path)
                self.optional[name] = df
                status.update(
                    loaded=True,
                    rows=int(len(df)),
                    columns=list(df.columns),
                    loaded_at=datetime.now(timezone.utc).isoformat(),
                    error=None,
                )
            except Exception as exc:  # noqa: BLE001 — never let an extra crash startup
                status["error"] = f"failed to load: {exc}"
            self.dataset_status[name] = status

    @staticmethod
    def _validate(df: pd.DataFrame, required: set, path: Path) -> None:
        missing = required - set(df.columns)
        if missing:
            raise RuntimeError(
                f"{path} is missing required columns: {sorted(missing)}"
            )

    # ------------------------------------------------------------------ #
    # Convenience accessors
    # ------------------------------------------------------------------ #
    @property
    def is_loaded(self) -> bool:
        return self.loaded_at is not None

    def politician_roster(self) -> pd.DataFrame:
        """
        Canonical roster: one row per politician with attributes and trade count.
        Built once at load time (and enriched from the legislators dataset where
        available) and cached.
        """
        if self._roster_cache is None:
            self._roster_cache = self._build_roster()
        return self._roster_cache

    def _build_roster(self) -> pd.DataFrame:
        """Derive the roster from trades, then fill null party/state/chamber from
        the legislators reference dataset via exact normalized-name match. Only
        *missing* values are filled — existing values are never overwritten."""
        if self.trades.empty:
            return pd.DataFrame(
                columns=["politician_name", "chamber", "party", "state", "trade_count", "_name_key"]
            )
        grouped = (
            self.trades.groupby("_name_key", as_index=False)
            .agg(
                politician_name=("politician_name", "first"),
                chamber=("chamber", "first"),
                party=("party", "first"),
                state=("state", "first"),
                trade_count=("politician_name", "size"),
            )
        )
        self.enrichment_stats = self._enrich_roster(grouped)
        grouped = self._add_current_legislators(grouped)
        return grouped

    def _add_current_legislators(self, roster: pd.DataFrame) -> pd.DataFrame:
        """
        Union in CURRENT members of Congress who have no trades on record, so
        /api/politicians reflects the whole sitting Congress (not only the traders).
        Non-traders get trade_count = 0. Matched on normalized (first, last) so we
        never duplicate a member who already appears via the trades data.
        """
        legis = self.optional.get("legislators")
        if legis is None or legis.empty:
            return roster

        trader_fl = {_split_first_last(n) for n in roster["politician_name"]}
        existing_keys = set(roster["_name_key"])

        def _is_current(v) -> bool:
            return str(v).strip().lower() in ("true", "1", "yes")

        new_rows = []
        for rec in legis.to_dict("records"):
            if "in_office" in rec and not _is_current(rec.get("in_office")):
                continue
            first = _simple_name_key(rec.get("first_name", ""))
            last = _simple_name_key(rec.get("last_name", ""))
            if (first, last) in trader_fl:
                continue  # already represented by a trader row
            full = str(rec.get("full_name") or f"{rec.get('first_name','')} {rec.get('last_name','')}").strip()
            key = full.casefold()
            if not full or key in existing_keys:
                continue
            existing_keys.add(key)
            new_rows.append({
                "politician_name": full,
                "chamber": rec.get("chamber") or None,
                "party": rec.get("party") or None,
                "state": rec.get("state") or None,
                "trade_count": 0,
                "_name_key": key,
            })

        if new_rows:
            roster = pd.concat([roster, pd.DataFrame(new_rows)], ignore_index=True)
        return roster

    def _enrich_roster(self, roster: pd.DataFrame) -> dict:
        """In-place fill of null party/state/chamber from legislators. Returns stats."""
        stats = {"party_filled": 0, "state_filled": 0, "chamber_filled": 0, "matched": 0}
        legis = self.optional.get("legislators")
        if legis is None or legis.empty:
            return stats

        # Build lookup: (first, last) normalized -> first non-null party/state/chamber.
        lookup: dict = {}
        for rec in legis.to_dict("records"):
            k = (_simple_name_key(rec.get("first_name", "")), _simple_name_key(rec.get("last_name", "")))
            if k == ("", ""):
                continue
            lookup.setdefault(k, rec)  # first wins (current members listed first upstream)

        for idx, row in roster.iterrows():
            first, last = _split_first_last(row["politician_name"])
            match = lookup.get((first, last))
            if not match:
                continue
            stats["matched"] += 1
            for col, src in (("party", "party"), ("state", "state"), ("chamber", "chamber")):
                cur = row.get(col)
                if (cur is None or (isinstance(cur, float) and pd.isna(cur)) or str(cur).strip() == "") \
                        and str(match.get(src, "")).strip():
                    roster.at[idx, col] = match[src]
                    stats[f"{col}_filled"] += 1
        return stats

    def get_optional(self, name: str) -> Optional[pd.DataFrame]:
        """Return a loaded optional dataset by name, or None if unavailable."""
        return self.optional.get(name)

    def find_politician_key(self, name: str) -> Optional[str]:
        """
        Resolve a (possibly messy) display name to its normalized key if the
        person appears in EITHER dataset. Returns None if unknown.
        """
        key = (name or "").strip().casefold()
        if not key:
            return None
        roster = self.politician_roster()
        known = set(self.trades["_name_key"]) | set(self.contributions["_name_key"])
        if not roster.empty:
            known |= set(roster["_name_key"])
        return key if key in known else None


# Module-level singleton used across the app.
store = DataStore()
