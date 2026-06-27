---
name: build-influence-profile
description: Build a consolidated conflict-of-interest profile for a member of Congress from the Govt Corruption Server — trading volume, top campaign-funding industries, and trades that overlap those industries. Use when asked whether a politician trades stocks in the industries that fund them, or for a conflict-of-interest summary.
---

# Build Influence Profile

Cross-reference a politician's disclosed trading against the industries funding
their campaign to surface potential conflicts of interest.

## Base URL
Default `http://127.0.0.1:8000` (or `$GOVT_SERVER_URL`).

## Endpoint — `GET /api/politicians/{name}/influence-profile`
`{name}` is the full name, case-insensitive, URL-encoded.

```bash
NAME="Jane Smith"
curl -s "$BASE/api/politicians/$(python3 -c "import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1]))" "$NAME")/influence-profile" | jq .
```

A `404` means the name isn't in the dataset — list valid names first with the
`query-congress-trades` skill (`GET /api/politicians`) and match exactly.

## Response shape
```jsonc
{
  "politician_name": "...", "chamber": "...", "party": "...", "state": "...",
  "trading_volume": {                       // estimates from amount RANGES
    "Buy":  {"trade_count": N, "estimated_total": ..., "min_total": ..., "max_total": ...},
    "Sell": {"trade_count": N, "estimated_total": ..., "min_total": ..., "max_total": ...}
  },
  "top_industries": [                        // top 5 campaign funders by $
    {"industry_category_code": "Defense", "total_contributed": ..., "contribution_count": ...}
  ],
  "potential_conflicts": [                    // trades whose industry funds them
    {"ticker": "LMT", "matched_industry": "Defense", "transaction_type": "Buy",
     "transaction_date": "...", "matched_via": "ticker"}
  ],
  "conflict_count": N
}
```

## How to read it
- **The core signal:** `potential_conflicts` lists trades whose sector overlaps an
  industry in `top_industries` — i.e. the member traded stock in an industry that
  funds their campaign. `conflict_count` is the headline number.
- `matched_via` is `"ticker"` (the symbol is in that industry's basket) or
  `"keyword"` (matched on the asset description) — `ticker` matches are stronger.
- `trading_volume` totals are **estimates** (midpoint of disclosure ranges) with
  `min_total`/`max_total` bounds. Never present them as exact dollar figures.

## Typical agent flow
1. `GET /api/alerts` → `most_conflicted_politicians` to pick whom to profile.
2. Build the profile for each flagged name.
3. Summarize: "Member X received $Y from the Z industry and made N Z-sector trades."
