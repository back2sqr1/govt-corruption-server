# Govt Corruption Server

A clean, modular **FastAPI** service that aggregates US congressional **stock-trading
disclosures** and **campaign-finance** data so analysts — and autonomous agents — can
flag conflicts of interest, suspicious timing, and late STOCK Act disclosures.

It is built to be **agent-friendly**: every response is a typed Pydantic schema, the
API self-describes at `/api/capabilities`, monitoring endpoints (`/api/health`,
`/api/stats`, `/api/alerts`) are cheap to poll, and `.claude/skills/` ships Claude Code
skills that teach an agent how to drive and monitor it.

## Quick start

```bash
cd govt-corruption-server

# 1. Environment
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. Data — generate the deterministic mock dataset...
.venv/bin/python -m scripts.generate_mock_data
#    ...or use a real ingested dataset (see "Data sources" below) under data/real/

# 3. Run
.venv/bin/uvicorn app.main:app --reload --port 8000
```

Then open:
- **Swagger UI:** http://127.0.0.1:8000/docs
- **ReDoc:** http://127.0.0.1:8000/redoc
- **Capability map (agents start here):** http://127.0.0.1:8000/api/capabilities

## Endpoints

| Method & path | Purpose |
| --- | --- |
| `GET /api/politicians` | List politicians; filter by `party`, `state`, `chamber`. |
| `GET /api/politicians/{name}/influence-profile` | Trading volume + top funding industries + trades that overlap those industries (conflicts). |
| `GET /api/trades` | Paginated trades; filter by `ticker`, `transaction_type`, `min_amount`. |
| `GET /api/anomalies/late-disclosures` | Trades disclosed >45 days after the transaction (STOCK Act), worst first. |
| `GET /api/datasets` | List the supplementary corruption datasets + load status + schema. |
| `GET /api/datasets/{name}` | Paginated, filterable rows of one supplementary dataset. |
| `GET /api/health` | Liveness + row counts + data freshness + which datasets are loaded. |
| `GET /api/stats` | Aggregate stats and breakdowns. |
| `GET /api/alerts` | Rolled-up anomaly digest for scheduled polling. |
| `GET /api/capabilities` | Machine-readable map of the whole API (endpoints + datasets). |

**Error handling:** unknown politician → `404`; malformed query/path parameters
(bad enum, negative `min_amount`, `page < 1`, …) → `400`.

## Project layout

```
app/
  main.py        FastAPI app: lifespan data load, routers, 400 handler, /api/capabilities
  config.py      Single source of truth: data paths, STOCK Act limit, industry→ticker map
  data.py        In-memory DataStore (loads & normalizes the two CSVs at startup)
  analytics.py   Pure query/aggregation functions (testable, HTTP-free)
  schemas.py     Pydantic request/response models + enums
  routers/       politicians · trades · anomalies · monitoring · datasets
scripts/
  generate_mock_data.py   Deterministic mock CSV generator (shares config's roster/industries)
  ingest_trades.py        Real congressional-trade ingestion (House Clerk / Senate EFD)
  ingest_contributions.py Real campaign-finance ingestion (FEC)
  ingest_legislators.py   Member reference data (congress-legislators)
  ingest_lobbying.py      Federal lobbying filings (Senate LDA API)
  ingest_prosecutions.py  Public-corruption prosecutions (DOJ PIN + public record)
data/
  congress_trades.csv  campaign_contributions.csv     (mock, generated)
  real/   congress_trades.csv · campaign_contributions.csv · legislators.csv ·
          lobbying.csv · prosecutions.csv · SOURCES.md · *_provenance.json
.claude/skills/   Claude Code skills: query trades, hunt anomalies, build influence
                  profiles, monitor the server, and explore the diverse datasets
```

## Data

### Schema
- **`congress_trades`**: `politician_name, chamber, party, state, ticker,
  asset_description, transaction_date, disclosure_date, transaction_type,
  amount_range_min, amount_range_max`
- **`campaign_contributions`**: `politician_name, contributor_name,
  contributor_organization, industry_category_code, contribution_amount,
  contribution_date`

The two files join on `politician_name`. `industry_category_code` values should match
the keys in `app/config.py::INDUSTRY_TICKER_MAP` so conflict detection has signal.

### Pointing at your own / real data
The data directory is configurable via the **`GOVT_DATA_DIR`** environment variable
(default: `./data`). Drop a `congress_trades.csv` and `campaign_contributions.csv`
into any directory and point at it:

```bash
GOVT_DATA_DIR="$(pwd)/data/real" .venv/bin/uvicorn app.main:app --port 8000
```

### Diverse / supplementary datasets
Beyond the two core CSVs, the server serves any number of supplementary corruption
datasets through one generic, self-describing interface — `GET /api/datasets` (list +
schema + load status) and `GET /api/datasets/{name}` (paginated, filterable rows).
Each is **optional**: if the file is absent the server still boots and reports it as
`loaded: false`. Registered datasets (see `app/config.py::OPTIONAL_DATASETS`):

| Dataset | Source | Powers |
| --- | --- | --- |
| `lobbying` | U.S. Senate LDA API (`lda.senate.gov/api`, no key) | Who is paid to lobby on which issues; `industry_category_code`-tagged. |
| `legislators` | unitedstates/congress-legislators (CC0) | Party/state/chamber/committee reference; auto-fills missing party/state on `/api/politicians`. |
| `prosecutions` | DOJ Public Integrity Section + public record | Federal corruption prosecution stats and notable convicted-official cases. |

### Data sources & ingestion
Real data is fetched by re-runnable, idempotent scripts into `data/real/`:

| Script | Produces | Source |
| --- | --- | --- |
| `scripts/ingest_trades.py` | `congress_trades.csv` (~30k real trades, 313 members) | Stock Watcher GitHub mirrors¹ of official House Clerk + Senate eFD STOCK Act disclosures |
| `scripts/ingest_contributions.py` | `campaign_contributions.csv` | FEC API (see key note below) |
| `scripts/ingest_legislators.py` | `legislators.csv` | unitedstates/congress-legislators |
| `scripts/ingest_lobbying.py` | `lobbying.csv` | U.S. Senate LDA API |
| `scripts/ingest_prosecutions.py` | `prosecutions.csv` | DOJ PIN + public record |

All ingest scripts derive their politician roster from `data/real/congress_trades.csv`,
so every dataset's `politician_name` aligns to the trades data and the joins work.

> ¹ **Trades provenance caveat.** The official Stock Watcher S3 buckets are now dead
> (HTTP 403); the data is pulled from the community GitHub mirrors
> (`TattooedHead/house-stock-watcher-data`, `timothycarambat/senate-stock-watcher-data`),
> which mirror the official House Clerk and Senate eFD filings. The **House** mirror is
> current (through 2026); the **Senate** mirror is frozen ~early 2021, so Senate trades
> effectively stop in 2020. For up-to-date Senate data, wire in a live Senate eFD source.

> **FEC API key:** `scripts/ingest_contributions.py` uses the FEC `DEMO_KEY` by default,
> which is shared per-IP and aggressively rate-limited (≈40 calls/hour). When it is
> exhausted the script ships a **clearly-labeled synthetic** contributions file using
> the **real** politician roster (recorded in `data/real/contributions_provenance.json`)
> so the influence-profile feature stays demonstrable. For real contribution rows, get a
> free key at https://api.open.fec.gov/developers/ and run:
> `FEC_API_KEY=yourkey .venv/bin/python -m scripts.ingest_contributions`

See **`data/real/SOURCES.md`** for the full catalog of real corruption/finance datasets
(trading, campaign finance, lobbying, prosecutions, reference) and how each maps to the
analytics, with a per-URL verification-status note.

## For agents

Start at `GET /api/capabilities`, poll `GET /api/health` + `GET /api/alerts`, then drill
in. The bundled skills in `.claude/skills/` encode these workflows:
`query-congress-trades`, `hunt-disclosure-anomalies`, `build-influence-profile`,
`monitor-corruption-server`, and `explore-corruption-datasets`.

## Notes & caveats
- Trade amounts are disclosed as **ranges**; volume totals are midpoint **estimates**
  with min/max bounds, never exact figures.
- A late disclosure or an industry overlap is a *signal for review*, not proof of
  wrongdoing — present findings accordingly.
