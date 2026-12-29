# 📊 SunSirs Commodity Price Tracker

Automated weekly pipeline that scrapes commodity prices from [SunSirs](https://sunsirs.com/uk/) and delivers a formatted Excel report every Sunday at 20:00 (Vietnam time, UTC+7).

---

## ✨ Features

- **Incremental scraping** — fetches new days since the last run and re-checks a 14-day lookback window (first run scrapes full history from 2018-01-01)
- **Fault-tolerant** — automatic retry with exponential backoff on network errors; failed days are logged to `failed_days.txt` and retried next run
- **Compact storage** — raw data stored as `.parquet` (~5× smaller than Excel)
- **Auto-delivery** — formatted `.xlsx` report emailed to recipients every Sunday at 20:00
- **Data-quality gate** — the email is only sent after validation passes (correct current-day price column, phosphoric acids distinguished by SunSirs product ID, cutoff = latest verified source date). On failure nothing is sent and the raw data is preserved for investigation. See [`docs/DATA_QUALITY_AUDIT.md`](docs/DATA_QUALITY_AUDIT.md).
- **Fully automated** — runs on GitHub Actions, no local machine required

---

## 🗂️ Project Structure

```
├── .github/
│   └── workflows/
│       ├── sunsirs_weekly.yml      # GitHub Actions: scrape + email (Sun 13:00 UTC)
│       └── tests.yml               # GitHub Actions: pytest
│
├── config/
│   ├── __init__.py
│   └── paths.py                    # Centralised path configuration
│
├── src/
│   ├── commodities/
│   │   ├── __init__.py
│   │   └── sunsirs_scraper.py      # Core scraper (incremental, batch mode)
│   ├── common/                     # Shared data-quality layer
│   │   ├── products.py             # Product registry (verified SunSirs IDs)
│   │   ├── prices.py               # Strict price parsing / column ID
│   │   ├── dates.py                # Asia/Ho_Chi_Minh + source-date parsing
│   │   ├── report_data.py          # Report builder (no averaging) + gate
│   │   └── migration.py            # Legacy parquet migration (pure logic)
│   └── reports/
│       ├── __init__.py
│       └── send_report.py          # Build XLSX + send via Gmail
│
├── scripts/
│   └── migrate_legacy_parquet.py   # One-time legacy → corrected schema
├── tests/                          # Offline pytest suite (mocked HTTP/SMTP)
├── docs/
│   └── DATA_QUALITY_AUDIT.md       # Root causes, fixes, migration notes
│
├── data/                           # Auto-created by workflow
│   ├── raw/commodities/sunsirs/
│   │   └── sunsirs_raw.parquet     # Master dataset (all commodities)
│   └── processed/commodities/
│       └── selected_commodity_prices.csv
│
├── .gitignore
├── requirements.txt
└── README.md
```

---

## 📦 Commodities Tracked

| Commodity | Unit |
|---|---|
| Urea | CNY/ton |
| Phosphorus yellow | CNY/ton |
| Wet Process Phosphoric Acid | CNY/ton |
| Phosphoric Acid | CNY/ton |
| Hydrochloric acid | CNY/ton |
| Sulfuric acid | CNY/ton |
| White granulated sugar | CNY/ton |

> **Wet Process Phosphoric Acid** (SunSirs `prodetail-1367`, 磷酸湿法) and
> **Phosphoric Acid** (`prodetail-709`) are two different products that
> SunSirs displays under the same English name. They are identified by
> product ID and reported in separate columns — never averaged together.
> Legacy rows (2018–2026) were scraped before the ID was captured, so those
> phosphoric-acid rows are marked unresolved and excluded from the report
> rather than guessed; verified history accumulates via the 14-day lookback
> re-scrape on each run. See the audit doc.

---

## ⚙️ How It Works

```
Every Sunday 20:00 (UTC+7)  [cron 13:00 UTC]
        │
        ▼
┌─────────────────────────────┐
│  Job 1: scrape-sunsirs      │
│  • Checkout repo            │
│  • Read existing parquet    │
│  • Scrape new days + 14-day │  ← lookback recheck, ID-based dedup
│    lookback recheck         │
│  • Commit data back to repo │
└─────────────────────────────┘
        │
        ▼ (on success)
┌─────────────────────────────┐
│  Job 2: send-email          │
│  • Download parquet         │
│  • Data-quality gate        │  ← fails loud, sends nothing
│  • Build formatted XLSX     │
│  • Send via Gmail SMTP      │
└─────────────────────────────┘
```

---

## 🚀 Setup

### 1. Fork or clone this repo

```bash
git clone https://github.com/your-username/sunsirs-scraping-weekly.git
```

### 2. Add GitHub Secrets

Go to **Settings → Secrets and variables → Actions** and add:

| Secret | Description |
|---|---|
| `GMAIL_USER` | Gmail address used to send reports |
| `GMAIL_APP_PASSWORD` | [Gmail App Password](https://myaccount.google.com/apppasswords) (16 characters) |
| `RECIPIENT_EMAILS` | Comma-separated list: `a@gmail.com,b@company.com` |

### 3. Enable GitHub Actions

Go to the **Actions** tab → enable workflows if prompted.

### 4. Test manually

Go to **Actions → SunSirs Weekly Scrape & Report → Run workflow**.

---

## 📋 Requirements

```
requests
beautifulsoup4
pandas
openpyxl
tqdm
lxml
pyarrow
```

---

## 📅 Schedule

The schedule lives **in this repo's workflow** (`.github/workflows/sunsirs_weekly.yml`):

| Time (UTC+7) | Time (UTC) | Job |
|---|---|---|
| Sunday 20:00 | Sunday 13:00 (`0 13 * * 0`) | Scrape new data + commit to repo, then validate + send Excel report |

GitHub Actions cron is always UTC; `13:00 UTC = 20:00 Asia/Ho_Chi_Minh`.
Manual runs remain available via **Actions → Run workflow** (`workflow_dispatch`),
and a concurrency group prevents a manual run and the cron from double-sending.

> ⚠ There is no other scheduler defined in this repository. **If you also run
> an external scheduler** (e.g. cron-job.org, a local task) that dispatches
> this workflow, disable one of the two mechanisms to avoid duplicate emails.

All business dates in the pipeline use the explicit `Asia/Ho_Chi_Minh`
timezone. The email subject, attachment filename and Excel Info sheet use the
**report cutoff** — the latest verified SunSirs source date actually present
in the data — not the run date, so the report never claims data it does not
contain.

## 📈 Dashboard (Vercel)

A static dashboard lives in [`dashboard/`](dashboard/) (`index.html` + generated
`data.json`, built by `scripts/build_dashboard_data.py` from the parquet —
every commodity name in the parquet is exported, including `Glass`; legacy
phosphoric-acid rows are shown as a flagged unresolved series alongside the
verified 709/1367 series). The *Dashboard Data & Vercel Deploy* workflow
(`.github/workflows/dashboard.yml`, Sundays 13:30 UTC + manual dispatch)
rebuilds `data.json`, commits it if changed, and deploys `dashboard/` to
Vercel production when the `VERCEL_TOKEN` / `VERCEL_ORG_ID` /
`VERCEL_PROJECT_ID` repo secrets are set — or simply connect this repo in
Vercel with Root Directory `dashboard/` (see `vercel.json`).

## 🧪 Tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests -q
```

The suite runs fully offline (saved SunSirs HTML fixtures + mocked SMTP) and
covers phosphoric-acid identification, current-day price selection, strict
price parsing, Vietnam-timezone/date handling, incremental dedup, the Excel
output and the "no email when validation fails" gate.

### GitHub-only testing (no email, ever)

`.github/workflows/sunsirs_test.yml` runs the full validation harness
(`scripts/github_test_run.py`) **directly on GitHub** — no local Python
needed. It is **manual-dispatch only**, has `permissions: contents: read`,
and references **no repository secrets**, so it structurally cannot send
email, push commits, or touch production data. All outputs go to
`test_output/` and are uploaded as a 14-day-retention artifact.

**Run it:** GitHub repo → **Actions** tab → **🧪 SunSirs TEST — no email,
artifacts only** → **Run workflow** → pick a mode:

| Mode | What it does |
|---|---|
| `full_test` | Everything below (offline suites + live fetch) |
| `historical_data_test` | Offline fixture suites for all three fixes + report generation |
| `report_generation_test` | Builds the Excel + email previews through the full production gate, on an isolated test dataset |
| `live_scraping_test` | Fetches public SunSirs pages, parses them, validates Urea + both phosphoric identities and dates against the live source |

**Download results:** open the finished run → **Artifacts** →
`sunsirs-test-<mode>-run<id>` (ZIP, 14 days). Inside:

- `summary.md` — overall PASS/FAIL; **any** failed check fails the run
  (skipped/incomplete is never counted as passed).
- `phosphoric_report.md` / `urea_report.md` / `datetime_report.md` —
  per-fix checklists (unique phosphoric identities, never averaged,
  ambiguous rows flagged; current-day Urea anchors 1,822.50 / 1,827.50 /
  1,820.00, strict parsing; Asia/Ho_Chi_Minh + UTC, assessment vs request
  dates, Sunday 20:00 VN schedule).
- `preview_report.xlsx` — Excel report preview from the isolated test dataset.
- `email_preview.html` — rendering of the production email's exact
  subject/body (preview only — **nothing is sent**).
- `live_report.md` + `live_parsed.csv` — live-source validation (live modes).
- `pytest_junit.xml`, `pytest.log`, `execution.log` — test-runner output.

If SunSirs is unreachable during a live run, the live suite reports FAIL
with the reason — it never invents data.

---

## ⚠️ Notes

- First run scrapes full history (~900+ days, ~1 hour). Subsequent runs take under 1 minute.
- SunSirs data covers Chinese commodity markets. Weekends and Chinese public holidays return no data (expected behaviour).
- Never commit `.env` or credential files — all secrets are managed via GitHub Secrets.

---

## 📄 Data Source

Data sourced from [SunSirs — China Commodity Data Group](https://sunsirs.com/).
