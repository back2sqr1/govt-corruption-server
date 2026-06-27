---
name: monitor-corruption-server
description: Start, health-check, and monitor the Govt Corruption Server, and discover its API via /api/capabilities. Use when asked to launch the server, check if it's up, poll for new anomalies/alerts, or learn what endpoints exist.
---

# Monitor Corruption Server

Operate and watch the **Govt Corruption Server** — congressional trading &
campaign-finance conflict analytics.

## Base URL
Default `http://127.0.0.1:8000` (or `$GOVT_SERVER_URL`).

## Start the server (if not already running)
From the repo root (`/Users/ddz/Dev/govt-corruption-server`):
```bash
# one-time: create venv + install + generate mock data
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m scripts.generate_mock_data        # mock dataset, OR see "Real data" below

# run it
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```
To serve the REAL ingested datasets instead of mock data, point the data dir at
`data/real` (produced by the ingest scripts):
```bash
GOVT_DATA_DIR="$(pwd)/data/real" .venv/bin/uvicorn app.main:app --port 8000
```

## Discover the API — `GET /api/capabilities`
Machine-readable map of every endpoint, its params, and an example call, plus the
list of industries the conflict engine knows. Start here when exploring.
```bash
curl -s "$BASE/api/capabilities" | jq '{service, version, endpoints: [.endpoints[] | {method, path, example}], industries}'
```
Human docs: Swagger UI at `$BASE/docs`, raw schema at `$BASE/openapi.json`.

## Health — `GET /api/health`
```bash
curl -s "$BASE/api/health" | jq .
```
Returns `status` (`ok`/`degraded`), `data_loaded`, row counts, `politicians`,
`loaded_at` (freshness), and `stock_act_limit_days`.

## Aggregate stats — `GET /api/stats`
Totals plus breakdowns `by_party` / `by_chamber` / `by_state`, top contributing
industries, estimated total trade volume, and `late_disclosure_count`.

## Alerts digest — `GET /api/alerts` (poll this on a schedule)
One call rolls up the anomalies an analyst cares about:
```bash
curl -s "$BASE/api/alerts" | jq .
```
Fields: `late_disclosure_count`, `worst_late_disclosures[]`,
`potential_conflict_count`, `most_conflicted_politicians[]`, `generated_at`.

### Suggested monitoring loop
1. `GET /api/health` — confirm `status == "ok"` and data is loaded.
2. `GET /api/alerts` — capture the counts.
3. If `late_disclosure_count` or `potential_conflict_count` rose since last poll,
   drill in with `hunt-disclosure-anomalies` and `build-influence-profile`.
