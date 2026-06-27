# Real Data Sources for Govt Corruption Server

**What this file is.** A sourcing note for extending the server beyond its two
current mock datasets (`congress_trades.csv`, `campaign_contributions.csv`) with
*real, public* US "money / influence / bribery" data. For each source below you
get: a one-line description, the access method (URL + whether a key /
registration / bulk download / license applies), data freshness, and how it maps
to corruption analytics (conflict of interest, suspicious timing, late
disclosure, influence / bribery proxies).

All URLs were checked on **2026-06-27** from this environment. See the
**Verification status** section at the bottom for exactly what was reached live
(HTTP code) vs. reported from knowledge. No URL here is invented — anything not
personally reached is flagged.

> **Headline finding:** the once-popular *House/Senate Stock Watcher* feeds are
> effectively dead — `housestockwatcher.com` / `senatestockwatcher.com` do not
> resolve (DNS `ENOTFOUND`), the S3 buckets 403, and the GitHub mirror is frozen
> at **2021-03-16**. For *current, free, authoritative* congressional-trade data
> use the upstream government origins the Stock Watcher merely scraped: the
> **House Clerk bulk ZIPs** and the **Senate EFD** portal (both verified live).

---

## 1. Trading (congressional stock disclosures)

| Source | Access | Auth / License | Freshness | Corruption-analytics mapping |
|---|---|---|---|---|
| **House Clerk – Financial Disclosures (origin)** | `https://disclosures-clerk.house.gov/` ; bulk annual ZIP e.g. `https://disclosures-clerk.house.gov/public_disc/financial-pdfs/2024FD.zip` (ZIP = index XML + PTR/FD PDFs) | No auth; US-gov public domain; **bulk download** | Updated continuously as members file; PTRs (periodic transaction reports) appear within ~30–45 days of a trade | Direct source for trade ticker/date + **disclosure date → late-disclosure (STOCK Act) detection**; PTR vs. transaction date = timing signal. Same fields the existing `congress_trades.csv` uses. |
| **Senate eFD (origin)** | `https://efdsearch.senate.gov/search/home/` | Public, but a **click-through agreement + anti-bot** gate (no clean bulk API) — automate carefully | Continuous as senators file | Senate side of the same trade/disclosure picture; covers `chamber=Senate` rows. |
| **Senate Stock Watcher (GitHub mirror)** | `https://raw.githubusercontent.com/timothycarambat/senate-stock-watcher-data/master/aggregate/all_transactions.json` | No auth; open repo | **STALE — frozen 2021-03-16.** 8,350 records, ends ~2021 | Historical backfill only. JSON keys (`transaction_date, ticker, asset_description, type, amount, senator, ptr_link`) map almost 1:1 to our trade schema, so it's a convenient *shape reference* even though the data is old. |
| ~~housestockwatcher.com / senatestockwatcher.com~~ | n/a | n/a | **Defunct** (DNS unreachable 2026-06-27) | Do not rely on. |
| **Capitol Trades** | `https://www.capitoltrades.com/` | Web UI; Cloudflare-protected (returned **429**); no documented free public API; ToS restricts scraping | Near-daily | Good human cross-check / enrichment (links member → trade → committee), but not a clean machine feed. |
| **Quiver Quantitative** | `https://api.quiverquant.com/` (host live) ; `https://www.quiverquant.com/congresstrading/` | **Commercial API key**, paid tiers | Daily | Cleaned `/congresstrading` endpoint; turnkey if you pay. Same conflict/timing analytics as our trades table. |
| **Unusual Whales** | `https://unusualwhales.com/` | **Commercial subscription** | Daily/intraday | Congress-trading + options-flow product; paid. |

## 2. Campaign Finance

| Source | Access | Auth / License | Freshness | Corruption-analytics mapping |
|---|---|---|---|---|
| **FEC REST API** | `https://api.open.fec.gov/v1/` (e.g. `/v1/candidates/`, `/v1/committees/`, `/v1/schedules/schedule_a/` for individual contributions) | **API key** via api.data.gov (free signup); `DEMO_KEY` works rate-limited | Updated ~daily as filings post; 88,931 committees, current cycle live | Authoritative donor → committee → candidate money flow. Feeds the existing "industries that fund them" conflict logic and enables **contribution-vs-trade timing**. |
| **FEC bulk data** | `https://www.fec.gov/data/browse-data/?tab=bulk-data` (per-cycle flat files: candidates, committees, individual contributions) | No key; US-gov public domain; **bulk download** | Per filing cycle, refreshed regularly | Bulk backfill of `campaign_contributions.csv`-style rows without per-request key limits. |
| **OpenSecrets API** | `https://www.opensecrets.org/api/` | **Free API key (registration)**; data **CC BY-NC-SA** (attribution, non-commercial) | Per election cycle | Best ready-made **industry / sector** classification of donors — directly populates our `industry_category_code` vocabulary. |
| **FollowTheMoney (NIMP)** | `https://www.followthemoney.org/developers` (redirect from `/developers/`) | **Free API key (registration)**; attribution | Per cycle | Adds **state-level** campaign finance (state legislators/officials) — extends beyond Congress. |

## 3. Lobbying (closest legal proxy for "money / influence")

| Source | Access | Auth / License | Freshness | Corruption-analytics mapping |
|---|---|---|---|---|
| **U.S. Senate LDA REST API** | `https://lda.senate.gov/api/v1/filings/` (filterable by `filing_year`, `registrant`, `client`, issue code) | **No key required** (registration optional for higher rate limits); US-gov public domain | Current — **96,871 filings for 2024**; updated as filings post | Registrant → **client** → issue codes → government entities lobbied. The single best free, structured "who is paying to influence what" feed; `income`/`expenses` give the dollar magnitude of influence. |
| **Senate LDA public search / bulk** | `https://lda.senate.gov/system/public/` | No auth; public domain | Current | Bulk/quarterly filing access behind the same dataset as the API. |
| **House Lobbying Disclosure** | `https://lobbyingdisclosure.house.gov/` (LD-1 registrations, LD-2 quarterly activity; XML bulk + search) | No auth; public domain; **bulk XML download** | Quarterly + continuous | House side of LDA; complements the Senate API for full coverage. |
| **OpenSecrets Lobbying** | `https://www.opensecrets.org/api/` (lobbying endpoints) | Free key; CC BY-NC-SA | Per cycle | Pre-aggregated spend per industry/client — easiest way to map a lobbying client to our 8-industry vocabulary. |

## 4. Prosecutions / Corruption

| Source | Access | Auth / License | Freshness | Corruption-analytics mapping |
|---|---|---|---|---|
| **DOJ Public Integrity Section – Annual Reports** | `https://www.justice.gov/criminal/criminal-pin/annual-reports` (PDFs, e.g. `/criminal/pin/docs/2013-Annual-Report.pdf`; pattern `…/{YEAR}-Annual-Report.pdf`) | No auth; public domain; **PDF download** | Reports lag ~1–2 yrs (page lists through the early-2020s) | "Federal Prosecutions of Corrupt Public Officials" statistics = a **base-rate / denominator** for corruption. Aggregate, not row-level joinable, so use as context (a benchmark endpoint), not a per-politician join. |
| **GovTrack** | `https://www.govtrack.us/` ; bulk data at `govtrack.us/data` | No auth; CC-BY for bulk; (legacy `api.govtrack.us` largely deprecated — prefer bulk) | Continuous (votes, bills) | Bill/vote/committee timing to correlate against trades and contributions. |
| **Congress.gov API** | `https://api.congress.gov/` | **Free API key** (api.data.gov signup); public domain | Continuous | Official member/bill/committee data; live replacement for the deprecated ProPublica API. |
| **ProPublica Congress API ("Represent")** | `https://projects.propublica.org/api-docs/congress-api/` (docs page live) | Was free key | **Deprecated (from knowledge)** — no longer issuing keys; use Congress.gov + GovTrack instead | Historically the convenient member/vote API; treat as legacy. |

## 5. Reference / Enrichment

| Source | Access | Auth / License | Freshness | Corruption-analytics mapping |
|---|---|---|---|---|
| **unitedstates/congress-legislators** | JSON `https://unitedstates.github.io/congress-legislators/legislators-current.json` ; CSV `…/legislators-current.csv` ; YAML `https://raw.githubusercontent.com/unitedstates/congress-legislators/main/legislators-current.yaml` | No auth; **public domain (CC0)** | Community-maintained, current | Canonical party / state / chamber / committee / bioguide_id keyed by member. **Fixes an existing weakness:** today `app/data.py` derives party/state/chamber *only from the trades CSV*. This is the highest-value, no-auth wire-in. |

---

## 3 best free, no-auth, machine-readable sources — how to pull

All three were reached **HTTP 200** on 2026-06-27.

### A. Senate LDA filings (no key, JSON) — best influence/lobbying feed
```bash
curl -s 'https://lda.senate.gov/api/v1/filings/?filing_year=2024&page_size=1' \
  | python -m json.tool
# -> {"count": 96871, "results": [ { "filing_uuid": ..., "filing_type_display": "Registration",
#      "registrant": {"name": "SMITH GARSON"}, "client": {"name": "E-COM 9-1-1 DISPATCH CENTER"},
#      "lobbying_activities": [{"general_issue_code_display": "Budget/Appropriations"}, ...] } ] }
```
Real record retrieved (trimmed): registrant **"SMITH GARSON"**, client
**"E-COM 9-1-1 DISPATCH CENTER"**, issues *Budget/Appropriations*,
*Disaster Planning/Emergencies*. Paginate with `&page=N`.

### B. congress-legislators (no key, JSON/CSV) — party/state/committee enrichment
```bash
curl -sL 'https://unitedstates.github.io/congress-legislators/legislators-current.csv' -o legislators-current.csv
# CSV with full_name, party, state, type (sen/rep), bioguide_id, ... (~180 KB)
```

### C. FEC API (DEMO_KEY works; free key recommended) — campaign money
```bash
curl -s 'https://api.open.fec.gov/v1/committees/?api_key=DEMO_KEY&per_page=1' | python -m json.tool
# -> {"pagination": {"count": 88931}, "results": [ {"committee_id": ..., "name": ...,
#      "committee_type_full": ..., "party_full": ..., "state": ...} ] }
```
`DEMO_KEY` is heavily rate-limited; grab a free key at api.data.gov for real use.

---

## Proposed extensions

These plug into the existing design (snake_case CSVs in `data/`, one Pydantic
model per entity in `app/schemas.py`, routers under `/api/...`). The **join key
that keeps everything consistent is the existing 8-industry vocabulary**
(`INDUSTRY_TICKER_MAP` keys in `app/config.py`): map every new record to one of
those industry codes and it slots straight into the current conflict logic.

### E1. `/api/anomalies/lobbying-conflicts` — triple-overlap influence flag
New file `data/real/lobbying_filings.csv` (sourced from the Senate LDA API):

| column | notes |
|---|---|
| `filing_uuid` | LDA primary key |
| `filing_year`, `filing_period` | reporting window |
| `filing_type` | Registration / Quarterly activity |
| `registrant_name` | the lobbying firm |
| `client_name` | who paid |
| `client_industry` | **mapped to the existing `industry_category_code` vocabulary** |
| `income`, `expenses` | dollar magnitude of influence |
| `issue_codes` | `;`-joined LDA issue codes |
| `government_entities` | `;`-joined bodies lobbied |
| `posted_date` | freshness |

Pydantic `LobbyingFiling` + `LobbyingConflict` models mirror the existing
`Trade` / `ConflictFlag` pattern. **Signal:** an industry that simultaneously
(a) **lobbies** (LDA `client_industry`), (b) **funds** a member
(`campaign_contributions.industry_category_code`), and (c) **is traded** by that
member (`congress_trades.ticker` → industry) = a strong, defensible
conflict-of-interest flag. This reuses `industry_for_ticker()` and the existing
`InfluenceProfile.potential_conflicts` machinery.

### E2. `legislators.csv` enrichment (congress-legislators)
Columns: `bioguide_id, full_name, party, state, chamber, committees (;-joined)`.
Lets `app/data.py` source party/state/chamber/committee from an authoritative
roster instead of inferring from the trades CSV — improves **existing**
endpoints immediately and unlocks **committee-jurisdiction** conflict checks
(e.g. an Armed Services member trading `Defense`).

### E3. `/api/anomalies/timing` — suspicious-timing detector
Buildable largely from data we already have: flag a trade whose
`transaction_date` falls within *N* days of (a) a large contribution
(`contribution_date`) from the same industry, or (b) — once E1/E2 land — a
relevant committee action or lobbying filing on the matching issue. Response
mirrors `LateDisclosure`: the row plus a computed `days_to_event` and a reason.

### E4. `/api/context/prosecution-stats` (DOJ PIN)
Small static table parsed from PIN annual-report PDFs (year → officials
charged/convicted). Aggregate only — serves as a **base-rate denominator** /
context endpoint, not a per-politician join.

---

## Verification status (checked 2026-06-27 from this environment)

**Verified LIVE — reached and content inspected:**
- `https://lda.senate.gov/api/v1/filings/?filing_year=2024&page_size=1` — **200**, JSON, real record pulled (count 96,871).
- `https://lda.senate.gov/system/public/` — **200**.
- `https://api.open.fec.gov/v1/committees/?api_key=DEMO_KEY&per_page=1` — **200**, JSON, count 88,931 (and `/v1/candidates/` 200).
- `https://www.fec.gov/data/browse-data/?tab=bulk-data` — **200**.
- `https://unitedstates.github.io/congress-legislators/legislators-current.json` — **200** (~1.4 MB); `.csv` **200**; raw `.yaml` on `main` **200**.
- `https://disclosures-clerk.house.gov/` — **200**; `…/public_disc/financial-pdfs/2024FD.zip` — **200** (application/zip).
- `https://efdsearch.senate.gov/search/home/` — **200** (`/search/` 302 → `/search/home/`).
- `https://lobbyingdisclosure.house.gov/` — **200**.
- `https://www.justice.gov/criminal/criminal-pin/annual-reports` — **200**, PDF links present (e.g. `/criminal/pin/docs/2013-Annual-Report.pdf`).
- `https://www.govtrack.us/` — **200**.
- `https://api.congress.gov/` — **200**.
- `https://www.opensecrets.org/api/` — **200**.
- `https://www.followthemoney.org/developers` — **200** (`/developers/` 302 → `/developers`).
- `https://raw.githubusercontent.com/timothycarambat/senate-stock-watcher-data/master/aggregate/all_transactions.json` — **200**, 8,350 records, **but repo `pushed_at` = 2021-03-16 (frozen/stale)**.

**Reached but NOT fully exercised (homepage/host only):**
- `https://www.capitoltrades.com/` — **429** (Cloudflare bot-protection; reached but body not retrieved; no public API documented).
- `https://api.quiverquant.com/` — host **200**; data API is paid/keyed, **not tested**.
- `https://unusualwhales.com/` — homepage **200**; product is paid subscription, **not tested**.
- `https://projects.propublica.org/api-docs/congress-api/` — docs page **200**.

**Verified NEGATIVE (unreachable as of 2026-06-27, from two network paths):**
- `housestockwatcher.com`, `senatestockwatcher.com` — DNS `ENOTFOUND`.
- `https://api.github.com/repos/timothycarambat/house-stock-watcher-data` — **404** (House mirror gone at that owner).
- House/Senate Stock Watcher S3 buckets (`*-stock-watcher-data.s3*.amazonaws.com`) — **403** AccessDenied.

**Reported FROM KNOWLEDGE (not independently verified here):**
- **ProPublica Congress API is deprecated** / no longer issuing keys — the docs page is live (200) but the deprecation status is from knowledge. Live replacements: Congress.gov API + GovTrack bulk data.
- Licensing notes (OpenSecrets **CC BY-NC-SA** non-commercial/attribution; congress-legislators **CC0/public domain**; FEC/LDA/House-Clerk/DOJ **US-gov public domain**) are from knowledge, not re-verified against each license page today.
- Freshness cadences described as "~daily / per-cycle / quarterly" are from knowledge except where a live count/date is quoted above.
