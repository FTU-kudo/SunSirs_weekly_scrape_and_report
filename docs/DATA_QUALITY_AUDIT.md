# SunSirs Data-Quality Audit — Root Causes & Fix Design (2026-12-29)

Repository: `FTU-kudo/SunSirs_weekly_scrape_and_report`
Baseline commit: `ab24906` ("Auto update SunSirs 2026-12-27"), dataset
`data/raw/commodities/sunsirs/sunsirs_raw.parquet` — 576,301 rows × 6 cols,
stored dates 2018-01-01 … 2026-12-24, 538 distinct display names.

Pipeline traced:
SunSirs daily page → `fetch_page` → `parse_prices` → `append_rows_to_parquet`
(dedup `(date, Commodity)`) → Parquet → fuzzy filter + `pivot_table(mean)` in
*both* `build_selected_csv` and `build_xlsx_bytes` → XLSX → Gmail SMTP.
Workflow: `workflow_dispatch` only (no `schedule:`), scrape job commits `data/`,
upload-artifact → email job `needs` scrape job.

All live-source facts below were verified against sunsirs.com on 2026-12-29
(daily pages `sdetail-day-2026-1223/1224/1225/1228`, detail pages
`prodetail-89/709/1367`, Chinese 100ppi pages `rawmex/709` and `rawmex/1367`).

---

## Issue 1 — Two phosphoric acids merged into one series

**What was wrong.** SunSirs lists **two distinct products** on every daily page,
both displayed in English as "Phosphoric acid":

| prodetail ID | Chinese name (100ppi) | Customer-facing name | 2026-12-25 price |
|---|---|---|---|
| 709 | 磷酸 (plain; thermal-process per SunSirs news) | Phosphoric Acid | 8,150.00 |
| 1367 | 磷酸(湿法) = wet-process | Wet Process Phosphoric Acid | 7,650.00 |

**Why it happened (exact functions).**
1. `parse_prices()` in `sunsirs_scraper.py` extracts only cell *text* and discards
   the `<a href="…/prodetail-<id>.html">` in the commodity cell — the only stable
   identity on the page.
2. `append_rows_to_parquet()` deduplicates by `(date, Commodity)`. Two rows with
   the same display name on the same day collide; `keep="last"` keeps whichever
   appears later in the daily table. Daily tables are sorted by % change, so the
   survivor flips between products depending on their relative daily moves.
3. `build_selected_csv()` / `build_xlsx_bytes()` fuzzy-match
   `search.lower() in name.lower()` and `pivot_table(aggfunc="mean")`, which
   would average the two products if both survived.

**Affected data.** All 2,380 legacy `Phosphoric acid` rows (2018-01-01 …
2026-12-24 stored dates) are a *mixture* of the two products. Examples from the
parquet: 2026-11-20 jumps to 8,275/8,250 (the 709 series; SunSirs news quotes
thermal ≈8,250 in late Nov 2026) amid 7,833.33 rows (the 1367 wet series;
Chinese SunSirs quotes wet = 7,833.33 on 2026-12-01); 2026-12-16 is 8,237.50/
8,212.50 amid 7,616.67 rows. The product switches sporadically and is
unrecoverable per-row because the ID was discarded at scrape time.

**Fix.** Extract `prodetail-<id>` from the commodity-cell link; resolve identity
by verified ID first (`src/common/products.py` registry), exact unambiguous
name second, otherwise **unresolved** (preserved, excluded from customer
series, counted). Pivot without averaging (duplicates with conflicting prices
are a fatal validation error). Legacy phosphoric rows cannot be reliably
separated → marked `UNRESOLVED / ambiguous_legacy_name`, **not** redistributed,
**not** published. Going forward both products are scraped separately; a
14-day lookback re-scrape populates verified history quickly.

**Backward compat.** Legacy rows keep original name/prices; new columns are
additive. The other five report commodities have a single ID per name in the
legacy data, so exact-name legacy resolution is unambiguous *within this
dataset* and is flagged `legacy_exact_name` (new rows use verified IDs).

## Issue 2 — Urea (and every) price is the *previous* day's price

**What was wrong.** Both report builders selected the price column with:

```python
next((c for c in raw.columns
      if any(k in c.lower() for k in ["current day price", "price"])), None)
```

`any(…)` is true for **"Previous day price"** (contains "price"), and that column
precedes "Current day price" in the parquet, so the expression always returns
"Previous day price". Reproduced on the real parquet: selection =
`Previous day price` for every commodity.

**Why it happened.** Keyword-list order does not create priority inside `any()`;
column order does. The bug was duplicated verbatim in `sunsirs_scraper.py`
(`build_selected_csv`) and `send_report.py` (`build_xlsx_bytes`).

**Secondary defects.** `parse_prices()` blindly renames header columns 2/3 to
"Previous/Current day price" (positional assumption; destroys the real MM-DD
source headers), and `clean_price()` regex-strips non-digits so `"12a34"` →
1234 silently.

**Urea anchor (verified).** Stored row 2026-12-24: Previous = 1,822.50,
Current = 1,827.50. `prodetail-89` history: 2026-12-24 = 1,822.50,
2026-12-25 = 1,827.50. The old report therefore showed 1,822.50 as the latest
Urea price — one trading day stale (and, combined with Issue 3, missing the
latest trading day entirely).

**Fix.** `select_current_price_column()` requires an *exact* normalised match
for "current day price" and raises `PriceColumnError` otherwise — no fallback
to any other price-ish column. The HTML parser identifies price columns from
the actual source headers (MM-DD dates matched against the embedded assessment
date, or literal previous/current headers) and raises if unidentifiable.
`clean_price_value()` validates the cleaned token against `^-?\d+(\.\d+)?$`;
missing/invalid → missing (NaN), never 0, never silently repaired.
Both CSV and XLSX now share one builder (`src/common/report_data.py`), so they
cannot diverge again.

**Historical validation.** Legacy Previous/Current *values* are kept verbatim;
only their date pairing is corrected (Issue 3). Urea previous↔current chaining
(next row's Previous == this row's Current) holds for 2,304/2,381 rows; the 77
breaks (mostly early-2018 Sunday pages) are flagged per-row
(`date_chain_verified`) in the migration report, not overwritten.

## Issue 3 — One-day date shift

**What was wrong.** The daily URL encodes the *previous trading day*:
`sdetail-day-2026-1223` shows assessment 24/12/2026 (columns 12-23 | 12-24);
`…-1224` → assessed 25/12; `…-1225` (Fri) → assessed Mon 28/12 (cols 12-25 |
12-28); weekend URLs return an empty chart. `parse_prices(html, d)` ignores the
embedded assessment date ("Price Chart - 25/12/2026", "assessed … on
25/12/2026") and the MM-DD column headers, labelling the record with the
*requested* URL date `d`. The "Current day price" (assessment-day) value is
therefore stored under the previous trading day.

**Interaction of Issues 2+3.** Because Issue 2 selected "Previous day price"
(the value that *does* belong to the stored date), dates and prices in the old
report were internally consistent — but the latest trading day's price never
appeared, and the email/Info sheet claimed data "through today" (Sunday) while
the newest stored row was Thursday/Friday. Fixing only one bug would have made
the other visible as a pure off-by-one.

**Timezone.** `date.today()` (module-level `TODAY`, email subject/filename,
Info sheet) uses the runner's implicit timezone (UTC on GitHub Ubuntu). A
Sunday 20:00 VN run is 13:00 UTC Sunday, so the calendar date happens to agree,
but a manual run near midnight VN can flip the date. Secondary to the
source-date bug, but fixed properly: all business dates use
`Asia/Ho_Chi_Minh` explicitly (`src/common/dates.py`, `zoneinfo`), and the
report cutoff is the **latest verified source (assessment) date in the data**,
not "today".

**Fix.** Parser extracts the embedded assessment date and the MM-DD column
headers (year-boundary and leap-year safe), stores `date` = assessment date,
plus `requested_date`, `previous_date`, `source_date`, `date_resolution`.
If the page provides no verifiable date, `date` falls back to the requested
date and `date_resolution="fallback_requested_date"` flags it. Incremental
scraping re-checks a configurable lookback window (default 14 days) and
deduplicates by `(assessment_date, sunsirs_product_id)`.

**Legacy migration.** For each legacy row, assessment date = next stored
(trading) date in the dataset — the same URL→assessment mapping verified live
above — with the original date preserved as `requested_date`. The final stored
date (2026-12-24) maps to assessment 2026-12-25, verified directly against the
live daily page `…-1224` and `prodetail-89/709/1367`. Chain checks flag rows
whose assessment derivation could not be corroborated; nothing is shifted by a
blind ±1 calendar day (Friday rows correctly map to Monday).

## Issue 4 (scheduling discrepancy)

README claims a Sunday 20:30 schedule; the workflow had **no `schedule:`**
trigger — only `workflow_dispatch`. No external scheduler is defined anywhere
in this repo (no other workflow, no scheduler code). Added
`schedule: cron "0 13 * * 0"` (Sunday 13:00 UTC = 20:00 Asia/Ho_Chi_Minh),
preserved manual dispatch, and added a concurrency group so a manual run and
the cron cannot double-send. **If an external scheduler exists outside this
repo, disable one of the two** — documented in README.

## Data-quality gate (new)

`validate_report_frame()` (`src/common/report_data.py`) runs before any SMTP
connection and aborts the email with a non-zero exit on fatal errors:
missing expected product (incl. either phosphoric acid) in the recent window,
conflicting duplicate (date, product) rows, non-positive/non-numeric included
prices, cutoff in the future (VN), unresolved phosphoric identity in recent
verified data, or a mis-identified price column. Legacy unresolved phosphoric
rows are *warnings* (counted, excluded) once verified recent data exists.
Raw data is always preserved; nothing is zero-filled or substituted.

## Files changed

| File | Change |
|---|---|
| `src/common/products.py` (new) | Product registry: internal IDs ↔ verified SunSirs prodetail IDs ↔ display names; identity resolution priority |
| `src/common/prices.py` (new) | Strict price parsing; exact current/previous column identification (no fuzzy fallback) |
| `src/common/dates.py` (new) | Asia/Ho_Chi_Minh handling; embedded assessment-date & MM-DD header parsing |
| `src/common/report_data.py` (new) | Single shared report-frame builder (no averaging) + validation gate |
| `src/common/migration.py` (new) | Pure legacy→new schema migration incl. verified seed rows |
| `src/commodities/sunsirs_scraper.py` | ID extraction, source-date parsing, VN today, lookback incremental scrape, ID-based dedup, shared CSV builder |
| `src/reports/send_report.py` | Shared builder + gate before SMTP, cutoff-based subject/filename/Info, 7 commodities |
| `scripts/migrate_legacy_parquet.py` (new) | Backup-then-migrate CLI for the real parquet |
| `.github/workflows/sunsirs_weekly.yml` | Sunday cron (13:00 UTC), TZ env, concurrency guard |
| `tests/`, `.github/workflows/tests.yml`, `requirements-dev.txt` (new) | Offline pytest suite + CI |
| `README.md`, `.gitignore` | Actual schedule/mechanism, 7 commodities, gate & migration notes |

## Migration actually executed (2026-12-29)

Command: `scripts/migrate_legacy_parquet.py --final-assessment-date 2026-12-25
--apply-verified-seeds` (backup written to `sunsirs_raw.parquet.legacy.bak`,
git-ignored; original also recoverable from git commit `ab24906`).

| Metric | Count |
|---|---|
| Legacy rows | 576,301 (2,381 stored dates, 2018-01-01…2026-12-24 requested) |
| Rows after migration | 576,305 (576,301 preserved verbatim + 4 verified seed rows) |
| **Corrected (date re-paired to assessment date)** | **576,301** — every row's Current price now sits on its assessment date; original requested date preserved in `requested_date` |
| Urea rows corrected | 2,381 (chain-verified 2,304; 77 flagged `date_chain_verified=false`, values untouched) |
| Legacy phosphoric-acid rows → **UNRESOLVED** | **2,380** (whole legacy range; excluded from report, not redistributed) |
| Other report commodities chain-verified | HCl 2,363/2,381 · Sulfuric 2,361/2,381 · Sugar 2,354/2,381 · P-yellow 2,218/2,380 |
| Unresolved-date rows | 0 (final stored date 2026-12-24 resolved to verified assessment 2026-12-25) |
| Verified seed rows added | 4 (709 & 1367 × assessments 2026-12-24/25, live-verified) |
| Invalid price cells after strict parsing | 0 |

Anchor verification on the migrated data (vs live `prodetail-89/709/1367` and
daily pages `…-1223/1224`): Urea 2026-12-24 = 1,822.50, 2026-12-25 = 1,827.50 ✓;
Wet Process (1367) = 7,650 on both days ✓; Phosphoric Acid (709) = 8,150 ✓;
Sulfuric 2026-12-24 = 987.50 ✓; HCl 2026-12-25 = 175.71 ✓.
Phosphoric-acid columns are populated only from 2026-12-24 (verified);
earlier cells are intentionally blank until lookback scrapes accumulate.
The January-2018 Sunday pages and other chain breaks are flagged, not edited.

**Deploy:** merge this branch → the next scheduled/manual run scrapes with
IDs + 14-day lookback (populating verified phosphoric history), commits the
parquet, and the email job's gate must pass before anything is sent.
If an external scheduler also dispatches this workflow, disable one trigger.

## Backward compatibility & safety

Secrets names, Gmail SMTP flow, manual dispatch, CSV format (`;`, utf-8-sig)
and parquet price columns are unchanged; schema evolution is additive.
The migration writes a `.bak` copy (git-ignored) before overwriting and the
original dataset remains recoverable from git commit `ab24906`.
Remaining risks: (1) legacy assessment derivation assumes stored dates are the
complete trading-URL sequence (corroborated by chaining; flagged per row);
(2) legacy phosphoric history is unpublished until lookback scrapes accumulate
verified rows — by design, not by omission; (3) SunSirs header/format changes
now fail loudly (price-column/date errors) instead of producing wrong reports.

## Incident 2026-12-29 — one-row ID shift in the new scraper

The first manual run of the rewritten scraper (2026-12-29, cutoff 2026-12-29)
emailed a corrupt report: from assessment 2026-12-14 onward every product
showed a neighbouring commodity's price (Wet Phosphoric = 8,900.00 = Cryolite,
Sugar = 434,700.00 = Raw silk, Urea = 600.00 = Caustic soda, Plain Phosphoric
= Wet's price). Assessments ≤ 2026-12-11 were correct because the 14-day
lookback window (URL 2026-12-11 → assessment 2026-12-14) had not re-scraped
them.

Root cause: `parse_prices` read the table twice — once for cell texts, once
for prodetail links — and `zip`ped them by position. The two passes detected
the header differently (first pass: rows with `<th>`; the live SunSirs header
row uses `<td>`), so the header leaked into the link list, every record
inherited the *previous* row's product ID, and `resolve_identity` trusted the
ID over the name. All unit fixtures used `<th>` headers, so tests passed.
The run's bot commit (`0172eb4` "Auto update SunSirs 2026-12-29") DID land
the corrupted parquet on `main` (581,485 rows). Repaired the same day
(PR #5): `scripts/repair_incident_2026_12_29.py` deleted all 5,222 shifted
rows (assessment ≥ 2026-12-14 carrying a prodetail ID) from main's parquet
and re-applied every verified seed record (phosphoric Dec 07–29, the five
other report products Dec 14–25, all seven Dec 28–29, PY 12-24 correction).
Legacy rows underneath were intact (non-report commodities were never
replaced — different dedup keys); a `.pre-repair-dec29.bak` backup of the
corrupted file was kept. Non-report commodities have no 26–29/12 rows until
the next fixed-parser run's lookback refills them.

Fixes:
1. `parse_prices` is now single-pass: each row's texts, cells and HTML
   element are kept together; the prodetail link is read from the same `<tr>`
   (commodity cell first). Header = first row containing "Commodity"
   (works for `<th>` and `<td>`); pre-header title rows are discarded.
2. `resolve_identity` demotes a registered ID paired with a foreign display
   name to UNRESOLVED (`id_name_mismatch`) — the shared ambiguous name
   "phosphoric acid" stays consistent with both twins.
3. The pre-email gate now warns on extreme day-over-day jumps (>4× / <0.25×)
   — a misalignment of this kind cannot pass silently again.
4. Regression tests: td-header fixture with blank-name row (exact incident
   shape), mismatch-guard tests, jump-warning test. Suite: 70 passing.

Note on the 2026-12-27 file: it was produced by the pre-fix pipeline
(PoC of the original three bugs — Urea ≈ 5,675 = mean(Urea, Thiourea),
single mixed phosphoric column, previous-day prices). It only *looks*
familiar; its values are wrong and it should be superseded by the
corrected 2026-12-29 file.
