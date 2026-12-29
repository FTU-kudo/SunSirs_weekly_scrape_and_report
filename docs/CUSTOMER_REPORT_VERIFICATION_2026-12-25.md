# Customer report verification — data through 2026-12-25

Verified 2026-12-29 against live sunsirs.com. **Do not send the old
screenshot file** (`image-4.png`, rows 2026-12-07..24): it was produced by
the pre-fix pipeline and contains two known bugs:

1. **Urea averaged with Thiourea** (fuzzy name match + `pivot_table(mean)`):
   2026-12-07 shows 5,673.75 = mean(Urea 1,747.50, Thiourea 9,600).
2. **One mixed Phosphoric acid column** alternating between the two real
   products (plain prodetail-709 and wet-process prodetail-1367):
   8,250.00 / 7,716.67 / 8,237.50 …

The corrected report has **7 commodity columns** — Urea, Phosphorus yellow,
Wet Process Phosphoric Acid, Phosphoric Acid, Hydrochloric acid, Sulfuric
acid, White granulated sugar — using each product's **Current day price**,
with dates = SunSirs assessment dates (Asia/Ho_Chi_Minh).

## Verified values (rows 2026-12-07 .. 2026-12-25, no missing cells)

| Date | Urea | Phosphorus yellow | Wet Process Phosphoric Acid | Phosphoric Acid | Hydrochloric acid | Sulfuric acid | White granulated sugar |
|---|---|---|---|---|---|---|---|
| 2026-12-07 | 1,747.50 | 28,263.00 | 7,716.67 | 8,250.00 | 185.71 | 1,232.50 | 5,176.67 |
| 2026-12-08 | 1,745.00 | 28,263.00 | 7,716.67 | 8,237.50 | 191.43 | 1,220.00 | 5,176.67 |
| 2026-12-09 | 1,747.50 | 28,263.00 | 7,616.67 | 8,237.50 | 191.43 | 1,220.00 | 5,143.33 |
| 2026-12-10 | 1,752.50 | 28,313.00 | 7,616.67 | 8,237.50 | 191.43 | 1,220.00 | 5,110.00 |
| 2026-12-11 | 1,752.50 | 28,263.00 | 7,616.67 | 8,237.50 | 174.29 | 1,150.00 | 5,113.33 |
| 2026-12-14 | 1,750.00 | 28,263.00 | 7,616.67 | 8,237.50 | 172.86 | 1,150.00 | 5,113.33 |
| 2026-12-15 | 1,755.00 | 28,263.00 | 7,616.67 | 8,237.50 | 172.86 | 1,150.00 | 5,120.00 |
| 2026-12-16 | 1,762.50 | 28,229.67 | 7,616.67 | 8,237.50 | 177.14 | 1,137.50 | 5,120.00 |
| 2026-12-17 | 1,762.50 | 28,192.67 | 7,616.67 | 8,212.50 | 177.14 | 1,112.50 | 5,120.00 |
| 2026-12-18 | 1,767.50 | 28,192.67 | 7,616.67 | 8,212.50 | 177.14 | 1,112.50 | 5,093.33 |
| 2026-12-21 | 1,770.00 | 28,159.33 | 7,616.67 | 8,187.50 | 182.86 | 1,077.50 | 5,093.33 |
| 2026-12-22 | 1,780.00 | 28,159.33 | 7,616.67 | 8,187.50 | 182.86 | 1,065.00 | 5,086.67 |
| 2026-12-23 | 1,807.50 | 28,159.33 | 7,650.00 | 8,150.00 | 182.86 | 1,065.00 | 5,086.67 |
| 2026-12-24 | 1,822.50 | 28,192.67 | 7,650.00 | 8,150.00 | 182.86 | 987.50 | 5,086.67 |
| 2026-12-25 | 1,827.50 | 28,192.67 | 7,650.00 | 8,150.00 | 175.71 | 987.50 | 5,056.67 |

## How it was verified

- **Phosphoric acids**: read by verified prodetail ID from SunSirs daily
  pages `sdetail-day-2026-{1204,1207,1208,1209,1210,1211,1214,1215,1216,1217,1221,1223}.html`
  (URL date = previous trading day; heading/right column = assessment day).
  Consecutive pages chain (previous column of page N+1 = current of page N),
  and both products are listed separately on every page. Applied to the
  parquet via `scripts/apply_verified_seeds_dec2026.py` (idempotent, backup
  kept). Assessments 12-24/12-25 were already seeded during migration.
- **Urea regression anchors** (matched): 12-24 = 1,822.50; 12-25 = 1,827.50.
- **Phosphorus yellow 12-24 correction**: SunSirs revised the 12-24 value
  after first publication — `prodetail-708` history and the 25/12 daily
  page both give **28,192.67**, while the archived 24/12 page still shows
  the pre-revision 28,159.33. The dataset now holds the revised value.
  Caveat: a future lookback re-scrape of the archived 24/12 page would
  re-read the stale value; if that happens, re-apply the seed script.
- **Other five products**: spot-checked cell-by-cell against live daily
  pages (e.g. 18/12 and 22/12 match the dataset exactly, including Sulfuric
  acid 1,232.50 on 07/12 and Hydrochloric acid 185.71 on 07/12).

## Action for sending

- Attach the regenerated `SunSirs_Commodity_Prices_2026-12-25.xlsx`
  (7 columns, cutoff 2026-12-25) instead of the old screenshot file.
- The Phosphorus-yellow 12-24 figure changed (28,159.33 → 28,192.67);
  the screenshot already sent internally had the old column values.

## Addendum 2026-12-29 — Dec-29 run incident & corrected file (cutoff 2026-12-29)

The first manual run of the new scraper emailed a corrupt file: rows from
2026-12-14 onward carried neighbouring commodities' prices (see
`DATA_QUALITY_AUDIT.md` → "Incident 2026-12-29"). Root cause fixed
(single-pass row parsing + ID/name mismatch guard + extreme-jump warning).
The run's bot commit also landed the corrupted parquet on `main`; it was
repaired the same day (5,222 shifted rows removed, verified seeds
re-applied — see audit doc). Final dataset re-verified: Dec 07–29 grid
complete, zero missing, zero ID/name mismatches. **Do not forward the Dec-29 attachment
or the Dec-27 file** (the latter is pre-fix output: Urea ≈ 5,675 averaged
with Thiourea, one mixed phosphoric column).

Corrected file: cutoff **2026-12-29**, 17 trading days 07–29/12, zero
missing cells. New verified rows (live prodetail histories, 2026-12-29):

| Date | Urea | Phosphorus yellow | Wet Process Phosphoric Acid | Phosphoric Acid | Hydrochloric acid | Sulfuric acid | White granulated sugar |
|---|---|---|---|---|---|---|---|
| 2026-12-28 | 1,820.00 | 28,192.67 | 7,650.00 | 8,150.00 | 175.71 | 962.50 | 5,063.33 |
| 2026-12-29 | 1,820.00 | 28,192.67 | 7,650.00 | 8,150.00 | 175.71 | 962.50 | 5,060.00 |

Sat/Sun 26–27/12 have no daily assessment (detail pages show prices
unchanged from Friday: Urea 1,827.50, Sulfuric 987.50, Sugar 5,056.67, …);
the report keeps trading-day rows only, as in previous December files.
Early-history phosphoric cells are blank by design: legacy rows lost their
product IDs and honestly cannot be split (2,380 rows excluded, flagged).
