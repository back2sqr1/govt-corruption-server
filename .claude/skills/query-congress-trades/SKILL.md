---
name: query-congress-trades
description: Query the Govt Corruption Server for congressional stock trades and politician rosters — filter by ticker, transaction type, amount, party, state, or chamber. Use when asked to look up who traded what, find trades in a stock, or list members of Congress.
---

# Query Congress Trades

Drive the **Govt Corruption Server** REST API to retrieve congressional stock-trading
disclosures and the politician roster.

## Base URL
Default: `http://127.0.0.1:8000`. Override with `$GOVT_SERVER_URL` if set.
Confirm it is up first: `curl -s $BASE/api/health | jq .status` should print `"ok"`.
If it is not running, see the `monitor-corruption-server` skill to start it.

## Endpoints

### List politicians — `GET /api/politicians`
Optional query filters (all case-insensitive): `party`, `state` (2-letter), `chamber` (`House`|`Senate`).
```bash
curl -s "$BASE/api/politicians?party=Democrat&chamber=Senate" | jq '.[].politician_name'
```
Each item: `politician_name, chamber, party, state, trade_count`.

### List trades (paginated) — `GET /api/trades`
Query params:
- `ticker` — e.g. `AAPL`
- `transaction_type` — `Buy` or `Sell` (exactly these; other values return **400**)
- `min_amount` — only trades whose `amount_range_min` ≥ this number (≥ 0)
- `page` (default 1), `page_size` (default 50, max 500)

```bash
# Largest Apple buys, first page
curl -s "$BASE/api/trades?ticker=AAPL&transaction_type=Buy&min_amount=100000&page=1&page_size=25" \
  | jq '{total, total_pages, items: [.items[] | {politician_name, transaction_date, amount_range_min, amount_range_max}]}'
```
Response envelope: `{ total, page, page_size, total_pages, items: [...] }`. Items are sorted most-recent first. To page through everything, loop `page` from 1 to `total_pages`.

## Tips for agents
- Amounts are **ranges** (`amount_range_min`/`amount_range_max`), never exact — report them as ranges or use the midpoint.
- A `400` means a bad parameter (e.g. `transaction_type=Hold`); fix the value, don't retry verbatim.
- To go from "who trades stock X" to a conflict analysis, hand the politician name to the `build-influence-profile` skill.
