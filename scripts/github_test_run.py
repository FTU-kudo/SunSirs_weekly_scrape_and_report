"""
GitHub-only test harness for the three SunSirs data-quality fixes.

Run by .github/workflows/sunsirs_test.yml (manual dispatch only). Safety
properties are structural, not flag-based:

* This script never invokes the production email delivery function and
  contains no mail-transport code at all; the workflow file references no
  repository secrets, so no credentials are even present in the
  environment. The email *preview* is rendered from the same pure
  content builder production uses (build_email_content) — nothing is sent.
* All outputs go to the chosen output directory (default: test_output/),
  which the harness refuses to place inside the production data/ tree.
  The production parquet is never read for writing and never modified;
  offline suites build a small isolated test parquet from the saved
  fixture page (tests/fixtures/daily_2026-12-25.html).
* Exit code is non-zero when any check FAILs. Unavailable live source is
  reported as FAIL — data is never fabricated to fill a gap.

Modes:
  historical_data_test    offline fixture suites (phosphoric / urea / dates)
                          + report generation, no network.
  report_generation_test  XLSX + email preview through the full gate,
                          on the isolated test dataset.
  live_scraping_test      fetch public SunSirs daily pages, parse, validate
                          Urea + both phosphoric identities and dates.
  full_test               all of the above.
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import sys
import traceback
from datetime import date, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_HTML = REPO_ROOT / "tests" / "fixtures" / "daily_2026-12-25.html"
PROD_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "sunsirs_weekly.yml"
TEST_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "sunsirs_test.yml"

from src.commodities.sunsirs_scraper import (  # noqa: E402
    append_rows_to_parquet,
    build_url,
    fetch_page,
    parse_prices,
)
from src.common.dates import now_vn, parse_assessment_date, resolve_mmdd_header, today_vn  # noqa: E402
from src.common.prices import clean_price_value  # noqa: E402
from src.common.products import REPORT_DISPLAY_NAMES, resolve_identity  # noqa: E402
from src.common.report_data import (  # noqa: E402
    DataQualityError,
    build_report_frame,
    build_validated_report_frame,
)
from src.reports.send_report import build_email_content, build_report  # noqa: E402

TEST_TODAY = date(2026, 12, 29)  # deterministic "today" for fixture suites


# ── check collection ────────────────────────────────────────────────────────
class Suite:
    def __init__(self, key: str, title: str):
        self.key = key
        self.title = title
        self.checks: list[dict] = []

    def check(self, label: str, ok: bool, detail: str = "") -> bool:
        status = "PASS" if ok else "FAIL"
        self.checks.append({"label": label, "status": status, "detail": detail})
        line = f"  [{status}] {label}" + (f" — {detail}" if detail else "")
        print(line, flush=True)
        return ok

    @property
    def passed(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "PASS")

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "FAIL")

    @property
    def ok(self) -> bool:
        return self.failed == 0 and len(self.checks) > 0

    def to_markdown(self) -> str:
        rows = "\n".join(
            f"| {c['status']} | {c['label']} | {c['detail']} |" for c in self.checks
        )
        verdict = "PASS" if self.ok else "FAIL"
        return (
            f"# {self.title}\n\n"
            f"**Result: {verdict}** ({self.passed} passed, {self.failed} failed)\n\n"
            f"| Status | Check | Detail |\n|---|---|---|\n{rows}\n"
        )

    def to_json(self) -> dict:
        return {
            "title": self.title,
            "passed": self.passed,
            "failed": self.failed,
            "checks": self.checks,
        }


def assert_safe_outdir(outdir: Path) -> Path:
    """Refuse any output location inside the production data/ tree."""
    resolved = outdir.resolve()
    data_dir = (REPO_ROOT / "data").resolve()
    if resolved == data_dir or data_dir in resolved.parents:
        raise SystemExit(
            f"Refusing to write test output inside production data/: {resolved}"
        )
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


# ── isolated test dataset ───────────────────────────────────────────────────
def build_test_dataset(out_parquet: Path) -> dict:
    """
    Small deterministic parquet under test_output/ (never production data):

    * 2026-12-25 rows parsed from the saved real-page fixture (verified IDs,
      current-day=values of 25/12, previous=values of 24/12).
    * 2026-12-24 rows synthesized from the fixture's previous-day column
      (the historical screenshot anchors: Urea 1,822.50 etc.).
    * 2026-12-28/29 rows: Urea anchored at 1,820.00 (screenshot Dec 28–29);
      other products carry their 25/12 currents (synthetic carry-forward,
      clearly a test fixture — never written to production data).
    * Thiourea decoy rows (9,600.00) that must never pollute Urea.
    * One legacy ambiguous phosphoric row (no ID) that must be excluded
      and flagged unresolved.
    """
    fixture_html = FIXTURE_HTML.read_text(encoding="utf-8")
    fixture_records = parse_prices(fixture_html, date(2026, 12, 24))
    if not fixture_records:
        raise RuntimeError(f"Fixture produced no records: {FIXTURE_HTML}")

    records = list(fixture_records)
    for r in fixture_records:  # 2026-12-24 from previous-day column
        if r["Previous day price"]:
            records.append({
                **r, "date": "2026-12-24", "requested_date": "2026-12-23",
                "previous_date": "2026-12-23", "source_date": "2026-12-24",
                "Previous day price": "", "Current day price": r["Previous day price"],
                "Change": "",
            })

    prev_map = {r["sunsirs_product_id"]: r["Current day price"] for r in fixture_records}
    for assess, req in [("2026-12-28", "2026-12-25"), ("2026-12-29", "2026-12-28")]:
        for r in fixture_records:
            sid = r["sunsirs_product_id"]
            curr = "1,820.00" if sid == "89" else prev_map[sid]
            records.append({
                **r, "date": assess, "requested_date": req, "previous_date": req,
                "source_date": assess, "Previous day price": prev_map[sid],
                "Current day price": curr, "Change": "",
            })
            prev_map[sid] = curr

    for assess, req in [("2026-12-24", "2026-12-23"), ("2026-12-25", "2026-12-24"),
                        ("2026-12-28", "2026-12-25"), ("2026-12-29", "2026-12-28")]:
        records.append({
            "date": assess, "requested_date": req, "previous_date": req,
            "source_date": assess, "date_resolution": "source_embedded",
            "Commodity": "Thiourea", "Sectors": "Chemical",
            "Previous day price": "9,600.00", "Current day price": "9,600.00",
            "Change": "0.00%", "sunsirs_product_id": "1497",
            "product_url": "https://sunsirs.com/uk/prodetail-1497.html",
            "product_id": "", "identity_resolution": "not_registered",
            "date_chain_verified": True,
        })

    records.append({  # legacy ambiguous phosphoric — must stay excluded
        "date": "2026-12-25", "requested_date": "2026-12-24",
        "previous_date": "2026-12-24", "source_date": "2026-12-25",
        "date_resolution": "derived_next_trading_day",
        "Commodity": "Phosphoric acid", "Sectors": "Chemical",
        "Previous day price": "8,000.00", "Current day price": "8,000.00",
        "Change": "0.00%", "sunsirs_product_id": "", "product_url": "",
        "product_id": "UNRESOLVED", "identity_resolution": "ambiguous_legacy_name",
        "date_chain_verified": False,
    })

    out_parquet.parent.mkdir(parents=True, exist_ok=True)
    if out_parquet.exists():
        out_parquet.unlink()
    combined = append_rows_to_parquet(records, out_parquet)
    return {"rows": len(combined), "fixture_records": len(fixture_records)}


def _frame_row(frame: pd.DataFrame, iso_date: str) -> pd.Series:
    dates = pd.to_datetime(frame["date"])
    return frame[dates == pd.Timestamp(iso_date)].iloc[0]


# ── Suite A: phosphoric acid identity ───────────────────────────────────────
def suite_phosphoric(raw: pd.DataFrame, frame: pd.DataFrame, meta, outdir: Path) -> Suite:
    s = Suite("phosphoric", "Phosphoric Acid identification (Fix 1)")
    pid709, res709 = resolve_identity("Phosphoric acid", "709")
    pid1367, res1367 = resolve_identity("Phosphoric acid", "1367")
    s.check("prodetail-709 → PHOSPHORIC_ACID (verified_id)",
            pid709 == "PHOSPHORIC_ACID" and res709 == "verified_id", f"got {(pid709, res709)}")
    s.check("prodetail-1367 → WET_PROCESS_PHOSPHORIC_ACID (verified_id)",
            pid1367 == "WET_PROCESS_PHOSPHORIC_ACID" and res1367 == "verified_id",
            f"got {(pid1367, res1367)}")
    s.check("The two phosphoric products have unique internal identities",
            pid709 != pid1367, f"{pid709} ≠ {pid1367}")

    row25 = _frame_row(frame, "2026-12-25")
    s.check("Wet Process Phosphoric Acid column exists separately",
            "Wet Process Phosphoric Acid" in frame.columns)
    s.check("Phosphoric Acid column exists separately",
            "Phosphoric Acid" in frame.columns)
    s.check("Prices never averaged (25/12: wet=7,650.00, plain=8,150.00)",
            float(row25["Wet Process Phosphoric Acid"]) == 7650.0
            and float(row25["Phosphoric Acid"]) == 8150.0,
            f"wet={row25['Wet Process Phosphoric Acid']}, plain={row25['Phosphoric Acid']}")

    pid_amb, _ = resolve_identity("Phosphoric acid", "")
    s.check("Ambiguous name without ID → UNRESOLVED",
            pid_amb == "UNRESOLVED", f"got {pid_amb}")
    s.check("Ambiguous historical records flagged & excluded (legacy 8,000.00 row absent)",
            meta.unresolved_rows >= 1
            and float(row25["Phosphoric Acid"]) == 8150.0
            and float(row25["Wet Process Phosphoric Acid"]) == 7650.0,
            f"unresolved_rows={meta.unresolved_rows}")

    pid_mm, res_mm = resolve_identity("Cryolite", "1367")
    s.check("ID/name mismatch (row-drift guard) → UNRESOLVED, never trusted",
            pid_mm == "UNRESOLVED" and res_mm == "id_name_mismatch",
            f"got {(pid_mm, res_mm)}")
    return s


# ── Suite B: Urea current-day price ─────────────────────────────────────────
def suite_urea(raw: pd.DataFrame, frame: pd.DataFrame, meta, outdir: Path) -> Suite:
    s = Suite("urea", "Urea current-day price (Fix 2)")
    fixture_html = FIXTURE_HTML.read_text(encoding="utf-8")
    recs = parse_prices(fixture_html, date(2026, 12, 24))
    urea = [r for r in recs if r["sunsirs_product_id"] == "89"]
    s.check("Fixture parse: Urea identity by prodetail-89",
            len(urea) == 1 and urea[0]["product_id"] == "UREA",
            f"rows={len(urea)}")
    if urea:
        s.check("Fixture parse: Current=1,827.50, Previous=1,822.50 (25/12 page)",
                urea[0]["Current day price"] == "1,827.50"
                and urea[0]["Previous day price"] == "1,822.50",
                f"curr={urea[0]['Current day price']}, prev={urea[0]['Previous day price']}")

    for iso, expected in [("2026-12-24", 1822.50), ("2026-12-25", 1827.50),
                          ("2026-12-28", 1820.00), ("2026-12-29", 1820.00)]:
        got = float(_frame_row(frame, iso)["Urea"])
        s.check(f"Frame Urea {iso} == current-day {expected:,.2f}",
                got == expected, f"got {got}")
    s.check("Previous-day price not selected (25/12 ≠ 1,822.50)",
            float(_frame_row(frame, "2026-12-25")["Urea"]) != 1822.50)
    thiourea_in_raw = ((raw["Commodity"] == "Thiourea")).any()
    s.check("Thiourea decoy present in raw but never averaged into Urea",
            bool(thiourea_in_raw)
            and float(_frame_row(frame, "2026-12-25")["Urea"]) == 1827.50,
            "raw contains Thiourea 9,600.00 rows; Urea stays 1,827.50")

    s.check("Strict parse: '1,827.50' → 1827.5",
            clean_price_value("1,827.50") == 1827.5)
    for token in ["", "-", "abc", "1.2.3"]:
        v = clean_price_value(token)
        s.check(f"Strict parse: {token!r} → missing (None, never 0)",
                v is None, f"got {v!r}")

    bad = raw.copy()
    mask = (bad["date"] == "2026-12-25") & (bad["product_id"] == "UREA")
    bad.loc[mask, "Current day price"] = "abc"
    frame_bad, meta_bad = build_report_frame(bad)
    val = _frame_row(frame_bad, "2026-12-25")["Urea"]
    s.check("Malformed price flagged invalid and left missing (not 0)",
            meta_bad.invalid_price_cells >= 1 and pd.isna(val),
            f"invalid_cells={meta_bad.invalid_price_cells}, cell={val!r}")
    return s


# ── Suite C: dates, timezone, workflow safety ───────────────────────────────
def suite_datetime(raw: pd.DataFrame, frame: pd.DataFrame, meta, outdir: Path) -> Suite:
    s = Suite("datetime", "Dates, timezone & workflow safety (Fix 3 + guards)")
    now = now_vn()
    s.check("Runtime clock is Asia/Ho_Chi_Minh (UTC+7)",
            now.utcoffset() == timedelta(hours=7), f"offset={now.utcoffset()}, tz={now.tzinfo}")
    s.check("today_vn() equals the VN calendar date of now_vn()",
            today_vn() == now.date(), f"today_vn={today_vn()}, now.date={now.date()}")
    s.check("UTC conversion: VN instant minus 7h equals the UTC instant",
            now.astimezone(timezone.utc) == now.replace(tzinfo=timezone.utc) - timedelta(hours=7),
            f"utc={now.astimezone(timezone.utc).isoformat()}")

    fixture_html = FIXTURE_HTML.read_text(encoding="utf-8")
    s.check("Embedded assessment date parsed from page text (25/12/2026)",
            parse_assessment_date(fixture_html) == date(2026, 12, 25),
            f"got {parse_assessment_date(fixture_html)}")
    recs = parse_prices(fixture_html, date(2026, 12, 24))
    s.check("Source (assessment) date distinguished from URL/requested date",
            bool(recs) and recs[0]["date"] == "2026-12-25"
            and recs[0]["requested_date"] == "2026-12-24"
            and recs[0]["previous_date"] == "2026-12-24",
            f"date={recs[0]['date'] if recs else None}, "
            f"requested={recs[0]['requested_date'] if recs else None}")
    s.check("MM-DD header year boundary: '12-31' near 2027-01-01 → 2026-12-31",
            resolve_mmdd_header("12-31", date(2027, 1, 1)) == date(2026, 12, 31))
    s.check("MM-DD header same-day: '01-01' near 2027-01-01 → 2027-01-01",
            resolve_mmdd_header("01-01", date(2027, 1, 1)) == date(2027, 1, 1))
    s.check("Report cutoff = latest verified assessment date (2026-12-29), "
            "not the generation date",
            pd.Timestamp(meta.cutoff).date() == date(2026, 12, 29),
            f"cutoff={meta.cutoff}")

    prod_text = PROD_WORKFLOW.read_text(encoding="utf-8")
    s.check("Production workflow stays Sunday 13:00 UTC (= 20:00 VN)",
            "0 13 * * 0" in prod_text)
    s.check("Production workflow pins TZ=Asia/Ho_Chi_Minh",
            "TZ: Asia/Ho_Chi_Minh" in prod_text)
    test_text = TEST_WORKFLOW.read_text(encoding="utf-8")
    low = test_text.lower()
    s.check("Test workflow is manual-dispatch only (workflow_dispatch present)",
            "workflow_dispatch" in test_text)
    s.check("Test workflow has NO schedule trigger", "schedule:" not in low)
    s.check("Test workflow references NO repository secrets ('secrets.' absent)",
            "secrets." not in low)
    s.check("Test workflow is read-only (permissions: contents: read)",
            "contents: read" in low)
    s.check("Test workflow uploads artifacts with 14-day retention",
            "upload-artifact" in low and "retention-days: 14" in low)
    src_text = Path(__file__).read_text(encoding="utf-8")
    # Tokens built by concatenation so this check does not match itself.
    forbidden = ["send_" + "email(", "smtp" + "lib", "SMTP" + "_SSL"]
    s.check("Harness contains no mail-transport code (no delivery invocation)",
            all(tok not in src_text for tok in forbidden))
    return s


# ── Suite R: report generation (XLSX + email preview through the gate) ──────
def suite_report_generation(raw: pd.DataFrame, frame: pd.DataFrame, meta, outdir: Path,
                            test_parquet: Path) -> Suite:
    s = Suite("report", "Report generation: XLSX + email preview")
    try:
        xlsx_bytes, built_frame, built_meta, _w = build_report(test_parquet)
        s.check("Full gate passes on the isolated test dataset", True,
                f"cutoff={built_meta.cutoff}, rows={len(built_frame)}")
    except Exception as e:  # noqa: BLE001
        s.check("Full gate passes on the isolated test dataset", False, repr(e))
        return s

    xlsx_path = outdir / "preview_report.xlsx"
    xlsx_path.write_bytes(xlsx_bytes)
    from openpyxl import load_workbook
    wb = load_workbook(xlsx_path)
    s.check("XLSX sheets: 'Commodity Prices' + 'Info'",
            "Commodity Prices" in wb.sheetnames and "Info" in wb.sheetnames,
            f"sheets={wb.sheetnames}")
    ws = wb["Commodity Prices"]
    headers = [c.value for c in ws[1]][:8]
    s.check("XLSX header row = Date + 7 commodities (both phosphoric separate)",
            headers == ["Date"] + REPORT_DISPLAY_NAMES, f"headers={headers}")
    date_col = {str(ws.cell(row=r, column=1).value): r for r in range(2, ws.max_row + 1)}
    col_of = {h: i + 1 for i, h in enumerate(headers)}
    def cell(iso, label):
        return ws.cell(row=date_col[iso], column=col_of[label]).value
    s.check("XLSX Urea 24/12 = 1,822.50 and 25/12 = 1,827.50 (screenshot anchors)",
            cell("2026-12-24", "Urea") == 1822.50 and cell("2026-12-25", "Urea") == 1827.50)
    s.check("XLSX phosphoric split 25/12: Wet=7,650.00, Plain=8,150.00",
            cell("2026-12-25", "Wet Process Phosphoric Acid") == 7650.0
            and cell("2026-12-25", "Phosphoric Acid") == 8150.0)
    info = wb["Info"]
    info_values = [c.value for row in info.iter_rows(min_col=2, max_col=2) for c in row]
    s.check("XLSX Info sheet cutoff = 2026-12-29 (source date, consistent with sheet)",
            "2026-12-29" in info_values and "2026-12-29" in date_col,
            f"max sheet date={max(date_col)}")

    subject, body, filename = build_email_content(built_meta)
    s.check("Email subject uses source cutoff date (29/12/2026), not run date",
            "29/12/2026" in subject, subject)
    s.check("Attachment filename uses cutoff date",
            filename == "SunSirs_Commodity_Prices_2026-12-29.xlsx", filename)
    s.check("Email body lists BOTH phosphoric products as separate items",
            "Wet Process Phosphoric Acid" in body and "Phosphoric Acid" in body
            and "hai cột riêng biệt" in body)
    preview = (
        "<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
        "<title>Email preview (TEST)</title></head><body>\n"
        "<div style=\"background:#fff3cd;border:1px solid #d6a600;padding:10px\">"
        "<strong>TEST PREVIEW — rendered by the GitHub test workflow. "
        "No email was sent; there are no recipients and no mail credentials "
        "in this environment.</strong></div>\n"
        f"<h2>{html_lib.escape(subject)}</h2>\n"
        f"<pre>{html_lib.escape(body)}</pre>\n"
        f"<p>Attachment (preview only, NOT sent): {html_lib.escape(filename)}</p>\n"
        "</body></html>\n"
    )
    (outdir / "email_preview.html").write_text(preview, encoding="utf-8")
    s.check("Email HTML preview written (test_output/email_preview.html)", True)

    bad = raw.copy()
    pa_mask = bad["sunsirs_product_id"].isin(["709", "1367"])
    bad.loc[pa_mask, ["sunsirs_product_id", "product_id", "identity_resolution"]] = \
        ["", "UNRESOLVED", "unresolved"]
    try:
        build_validated_report_frame(bad, today=TEST_TODAY)
        gate_blocked = False
    except DataQualityError:
        gate_blocked = True
    s.check("Gate BLOCKS a report whose phosphoric acids are unresolved "
            "(no verified-by-ID rows)", gate_blocked)
    return s


def data_validation_suite(frame: pd.DataFrame, meta, warnings: list[str]) -> Suite:
    s = Suite("datavalidation", "Commodity data validation (test dataset)")
    s.check("Price basis is the verified Current day price column",
            meta.price_column == "Current day price", meta.price_column)
    s.check("Cutoff = latest verified assessment (2026-12-29)",
            pd.Timestamp(meta.cutoff).date() == date(2026, 12, 29))
    slice_dates = pd.to_datetime(frame["date"])
    dec = frame[(slice_dates >= "2026-12-24") & (slice_dates <= "2026-12-29")]
    missing = int(dec[REPORT_DISPLAY_NAMES].isna().sum().sum())
    s.check("Dec 24–29 slice complete for all 7 commodities (0 missing cells)",
            missing == 0, f"missing={missing}")
    per_product = []
    for label in REPORT_DISPLAY_NAMES:
        col = pd.to_numeric(frame[label], errors="coerce")
        latest = frame.loc[col.notna(), "date"].max() if col.notna().any() else None
        per_product.append(f"{label}: latest={pd.Timestamp(latest).date() if latest is not None else '—'}")
    s.check("Every commodity has data up to the cutoff", missing == 0,
            "; ".join(per_product))
    s.check("Unresolved legacy records excluded and counted",
            meta.unresolved_rows >= 1, f"unresolved_rows={meta.unresolved_rows}")
    return s


# ── Live scraping suite ─────────────────────────────────────────────────────
def run_live_suite(outdir: Path, fetch_fn=None, today: date | None = None) -> Suite:
    s = Suite("live", "Live SunSirs validation (public fetch — FAILs honestly if unreachable)")
    fetch_fn = fetch_fn or fetch_page
    today = today or today_vn()
    all_records: list[dict] = []
    notes: list[str] = []
    pages_parsed = 0
    for back in range(4):
        d = today - timedelta(days=back)
        url = build_url(d)
        try:
            page = fetch_fn(url)
        except Exception as e:  # noqa: BLE001
            notes.append(f"{url}: fetch error {e!r}")
            continue
        if not page:
            notes.append(f"{url}: no page (404/weekend/unreachable)")
            continue
        try:
            recs = parse_prices(page, d)
        except Exception as e:  # noqa: BLE001
            notes.append(f"{url}: parse error {e!r}")
            continue
        if recs:
            pages_parsed += 1
        all_records.extend(recs)

    s.check("Live pages reachable & parsed (≥1 daily page with rows)",
            pages_parsed > 0,
            f"pages_with_rows={pages_parsed}; notes: {' | '.join(notes[:4])}")
    by_sid: dict[str, list[dict]] = {}
    for r in all_records:
        by_sid.setdefault(str(r.get("sunsirs_product_id", "")), []).append(r)

    urea = by_sid.get("89", [])
    s.check("Urea found live with UREA identity (prodetail-89)",
            bool(urea) and all(r["product_id"] == "UREA" for r in urea),
            f"rows={len(urea)}")
    s.check("Urea live current prices are numeric and positive",
            bool(urea) and all((clean_price_value(r["Current day price"]) or 0) > 0 for r in urea),
            "; ".join(sorted({r['Current day price'] for r in urea})[:5]))

    live_pids = {}
    for sid, pid, label in [("709", "PHOSPHORIC_ACID", "Phosphoric Acid (plain)"),
                            ("1367", "WET_PROCESS_PHOSPHORIC_ACID", "Wet Process Phosphoric Acid")]:
        rows = by_sid.get(sid, [])
        live_pids[sid] = pid if rows else ""
        s.check(f"{label} found live (prodetail-{sid}) with identity {pid}",
                bool(rows) and all(r["product_id"] == pid for r in rows),
                f"rows={len(rows)}")
    s.check("Live phosphoric identities distinct (never merged)",
            live_pids.get("709") == "PHOSPHORIC_ACID"
            and live_pids.get("1367") == "WET_PROCESS_PHOSPHORIC_ACID")

    bad_dates = [r for r in all_records
                 if r.get("previous_date") and r.get("date") and r["previous_date"] >= r["date"]]
    s.check("Parsed assessment dates strictly after previous-day dates",
            bool(all_records) and not bad_dates,
            f"bad={len(bad_dates)} of {len(all_records)} (0 rows = incomplete = FAIL)")
    mismatches = [r for r in all_records if r.get("identity_resolution") == "id_name_mismatch"]
    s.check("No ID/name mismatches in live parse (drift guard silent)",
            bool(all_records) and not mismatches,
            f"mismatches={len(mismatches)} (0 rows = incomplete = FAIL)")

    if all_records:
        cols = ["date", "requested_date", "previous_date", "Commodity",
                "sunsirs_product_id", "product_id", "identity_resolution",
                "Previous day price", "Current day price"]
        pd.DataFrame(all_records)[cols].to_csv(outdir / "live_parsed.csv", index=False)
        s.check("Live parsed rows saved to test_output/live_parsed.csv",
                (outdir / "live_parsed.csv").exists(), f"rows={len(all_records)}")
    else:
        (outdir / "live_parsed.csv").write_text(
            "date,requested_date,previous_date,Commodity,sunsirs_product_id,"
            "product_id,identity_resolution,Previous day price,Current day price\n",
            encoding="utf-8")
        s.check("Live parsed rows saved (empty — source unavailable, nothing fabricated)",
                False, "0 rows fetched; failure reported, not masked")
    return s


# ── driver ──────────────────────────────────────────────────────────────────
def run(mode: str, outdir: Path) -> tuple[list[Suite], int]:
    suites: list[Suite] = []
    want_offline = mode in ("historical_data_test", "report_generation_test", "full_test")
    want_live = mode in ("live_scraping_test", "full_test")

    if want_offline:
        print("== Building isolated test dataset (fixture-based, offline) ==", flush=True)
        test_parquet = outdir / "test_raw.parquet"
        stats = build_test_dataset(test_parquet)
        print(f"   test parquet rows={stats['rows']} (fixture rows={stats['fixture_records']})")
        raw = pd.read_parquet(test_parquet)
        frame, meta, warnings = build_validated_report_frame(raw, today=TEST_TODAY)
        for w in warnings:
            print(f"   gate warning: {w}")

        if mode in ("historical_data_test", "full_test"):
            print("== Suite A: phosphoric acid ==", flush=True)
            suites.append(suite_phosphoric(raw, frame, meta, outdir))
            print("== Suite B: Urea ==", flush=True)
            suites.append(suite_urea(raw, frame, meta, outdir))
        print("== Suite C: dates/TZ/workflow safety ==", flush=True)
        suites.append(suite_datetime(raw, frame, meta, outdir))
        print("== Suite R: report generation ==", flush=True)
        suites.append(suite_report_generation(raw, frame, meta, outdir, test_parquet))
        print("== Data validation ==", flush=True)
        suites.append(data_validation_suite(frame, meta, warnings))

    if want_live:
        print("== Live SunSirs validation (public fetch) ==", flush=True)
        try:
            suites.append(run_live_suite(outdir))
        except Exception as e:  # noqa: BLE001 — live failures must surface, never hide
            s = Suite("live", "Live SunSirs validation")
            s.check("Live suite completed", False, f"{e!r}\n{traceback.format_exc(limit=3)}")
            suites.append(s)

    exit_code = 0 if suites and all(s.ok for s in suites) else 1
    write_reports(suites, mode, outdir, exit_code)
    return suites, exit_code


def write_reports(suites: list[Suite], mode: str, outdir: Path, exit_code: int) -> None:
    file_map = {
        "phosphoric": "phosphoric_report.md",
        "urea": "urea_report.md",
        "datetime": "datetime_report.md",
        "report": "report_generation_report.md",
        "datavalidation": "data_validation_report.md",
        "live": "live_report.md",
    }
    for s in suites:
        (outdir / file_map.get(s.key, f"{s.key}_report.md")).write_text(
            s.to_markdown(), encoding="utf-8")

    generated = now_vn().strftime("%Y-%m-%d %H:%M:%S %Z")
    overall = "PASS" if exit_code == 0 else "FAIL"
    lines = [
        "# SunSirs GitHub test run — summary",
        "",
        f"- **Mode:** `{mode}`",
        f"- **Overall result: {overall}** (a single FAIL anywhere fails the run; "
        "skipped/incomplete checks are never counted as passed)",
        f"- **Generated:** {generated}",
        "- **Email:** NONE sent. This environment has no mail credentials and "
        "the harness contains no mail-transport code; `email_preview.html` "
        "is a rendering only.",
        "- **Production data:** untouched. Offline suites used an isolated "
        "fixture dataset under `test_output/`; live mode (if run) only "
        "read public pages and wrote `live_parsed.csv` here.",
        "",
        "| Suite | Passed | Failed | Result |",
        "|---|---|---|---|",
    ]
    for s in suites:
        lines.append(
            f"| {s.title} | {s.passed} | {s.failed} | {'PASS' if s.ok else 'FAIL'} |")
    lines += [
        "",
        "## Artifacts in this download",
        "",
        "- `summary.md` / `summary.json` — this verdict (machine-readable copy).",
        "- `phosphoric_report.md`, `urea_report.md`, `datetime_report.md` — "
        "per-fix checklists.",
        "- `report_generation_report.md` — gate / XLSX / email-preview checks.",
        "- `data_validation_report.md` — cutoff, completeness, exclusions.",
        "- `live_report.md` + `live_parsed.csv` — live source validation (live/full modes).",
        "- `preview_report.xlsx` — Excel report preview from the isolated test dataset.",
        "- `email_preview.html` — email subject/body rendering (NOT sent).",
        "- `test_raw.parquet` — the isolated fixture dataset itself.",
        "- `pytest_junit.xml` / `pytest.log` — offline pytest suite results "
        "(written by the workflow's pytest step).",
        "- `execution.log` — full harness stdout/stderr.",
        "",
    ]
    (outdir / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    (outdir / "summary.json").write_text(json.dumps({
        "mode": mode,
        "overall": overall,
        "generated_vn": generated,
        "email_sent": False,
        "suites": {s.key: s.to_json() for s in suites},
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--mode", required=True,
        choices=["full_test", "historical_data_test", "live_scraping_test",
                 "report_generation_test"],
    )
    parser.add_argument("--output-dir", default="test_output")
    args = parser.parse_args(argv)

    outdir = assert_safe_outdir(Path(args.output_dir))
    print(f"SunSirs GitHub test harness — mode={args.mode}, output={outdir}", flush=True)
    _suites, exit_code = run(args.mode, outdir)
    verdict = "PASS" if exit_code == 0 else "FAIL"
    print(f"OVERALL: {verdict} (reports in {outdir}/summary.md)", flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
