---
name: explore-corruption-datasets
description: Discover and query the diverse supplementary corruption datasets on the Govt Corruption Server — lobbying filings, legislator reference data, and public-corruption prosecutions — via the generic /api/datasets endpoints. Use when asked about lobbying, who lobbies on what, committee assignments, party/state of a member, or corruption convictions.
---

# Explore Corruption Datasets

Beyond trades and contributions, the **Govt Corruption Server** serves a growing set
of supplementary datasets through one generic, self-describing interface. You do not
need to know a dataset's schema in advance — discover it at runtime.

## Base URL
Default `http://127.0.0.1:8000` (or `$GOVT_SERVER_URL`).

## 1. Discover what exists — `GET /api/datasets`
```bash
curl -s "$BASE/api/datasets" | jq '.[] | {name, title, loaded, rows, columns, source}'
```
Each entry reports `loaded` (is the file present), `rows`, `columns`, `source`, and any
`error`. Only `loaded: true` datasets can be read. Typical datasets:
- **`lobbying`** — federal lobbying filings (Senate LDA): registrant, client, amount,
  issue, lobbied government entities, mapped `industry_category_code`.
- **`legislators`** — authoritative party / state / chamber / committee reference
  (unitedstates/congress-legislators).
- **`prosecutions`** — public-corruption prosecution stats + notable convicted-official
  cases (DOJ Public Integrity Section + public record).

(The exact set is whatever `/api/datasets` reports — always check, don't assume.)

## 2. Read a dataset — `GET /api/datasets/{name}`
Paginated, with optional filtering. First inspect `columns`, then filter on one.
```bash
# Page through lobbying filings
curl -s "$BASE/api/datasets/lobbying?page=1&page_size=25" | jq '{total, total_pages, items: .items[:3]}'

# Filter: exact match on a column (case-insensitive)
curl -s "$BASE/api/datasets/lobbying?column=industry_category_code&equals=Defense" | jq '.total'

# Filter: substring match on a column
curl -s "$BASE/api/datasets/legislators?column=committees&contains=Armed%20Services" | jq '[.items[].full_name]'

# Look up a member's party/state/committees
curl -s "$BASE/api/datasets/legislators?column=last_name&equals=Pelosi" | jq '.items'
```
Filter rules: `column` must be a real column (else `400`); pair it with `equals`
(exact) **or** `contains` (substring). `contains`/`equals` without `column` → `400`.
Unknown or unloaded dataset → `404`.

## Cross-dataset analysis (combine with the other skills)
- Tie lobbying to trades: lobbying rows carry `industry_category_code` from the same
  vocabulary as the conflict engine (`GET /api/capabilities → industries`). Find the
  most-lobbied industries, then use `query-congress-trades` to see who trades them.
- Enrich a politician: get their party/state/committees from `legislators`, then build
  their `build-influence-profile`. A member on a committee that oversees an industry
  that funds and lobbies them is the strongest conflict signal.
- Outcomes context: cross-reference flagged names against `prosecutions` (`record_type=case`).

## Notes
- These datasets are **optional**: if a file isn't present, `/api/datasets` shows
  `loaded: false` and reading it returns `404` — the rest of the server is unaffected.
- `legislators` data also auto-fills missing party/state on `/api/politicians`.
