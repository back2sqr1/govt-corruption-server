---
name: hunt-disclosure-anomalies
description: Find STOCK Act late-disclosure violations on the Govt Corruption Server — trades disclosed more than 45 days after the transaction, ranked worst-first. Use when asked about late filings, disclosure violations, suspicious timing, or who broke the 45-day rule.
---

# Hunt Disclosure Anomalies

Surface trades that violate the STOCK Act's 45-day disclosure window using the
**Govt Corruption Server**.

## Base URL
Default `http://127.0.0.1:8000` (or `$GOVT_SERVER_URL`). Verify with
`curl -s $BASE/api/health | jq .` — note `stock_act_limit_days` (default 45).

## Primary endpoint — `GET /api/anomalies/late-disclosures`
Returns every trade where `disclosure_date - transaction_date` **strictly exceeds**
the limit, sorted by the longest delay first.
Optional query param `limit_days` overrides the threshold (default 45).

```bash
# Top 10 worst late disclosures
curl -s "$BASE/api/anomalies/late-disclosures" \
  | jq '[.[] | {politician_name, ticker, transaction_date, disclosure_date,
                disclosure_latency_days, days_over_limit}] | .[:10]'
```

Each row adds two computed fields to the standard trade:
- `disclosure_latency_days` — actual days between transaction and disclosure.
- `days_over_limit` — how many days past the limit (`latency - limit_days`).

## Workflow
1. Pull the list. An empty list means no violations in the loaded dataset (not an error).
2. To tighten or loosen scrutiny, adjust `limit_days` (e.g. `?limit_days=30`).
3. For a fast rollup instead of the full list, use `GET /api/alerts` (see
   `monitor-corruption-server`) — it returns `late_disclosure_count` and the worst offenders.
4. To investigate a flagged politician's broader conflicts, pass their name to
   `build-influence-profile`.

## Interpretation notes
- Late disclosure is a *timing* signal, not proof of wrongdoing — report it as "filed N days late," not as a crime.
- Very large `days_over_limit` (hundreds of days) are the strongest leads.
