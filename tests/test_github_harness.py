"""GitHub test harness (scripts/github_test_run.py) — offline, mocked network.

These tests verify the harness itself: isolated fixture dataset, the three
fix suites, email-preview generation without any delivery invocation, the
live suite's honest PASS/FAIL behaviour under a mocked fetch, and the
static safety properties of sunsirs_test.yml / sunsirs_weekly.yml.
"""
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from scripts import github_test_run as harness
from src.common.report_data import build_validated_report_frame

REPO = Path(__file__).resolve().parent.parent


def _built(tmp_path):
    parquet = tmp_path / "test_raw.parquet"
    harness.build_test_dataset(parquet)
    raw = pd.read_parquet(parquet)
    frame, meta, _warnings = build_validated_report_frame(raw, today=date(2026, 12, 29))
    return raw, frame, meta


def test_dataset_isolated_and_frame_correct(tmp_path):
    raw, frame, meta = _built(tmp_path)
    assert not str(tmp_path).startswith(str(REPO / "data"))
    row25 = frame[pd.to_datetime(frame["date"]) == "2026-12-25"].iloc[0]
    assert row25["Urea"] == 1827.50                     # current, not previous
    assert row25["Phosphoric Acid"] == 8150.0           # plain, by ID 709
    assert row25["Wet Process Phosphoric Acid"] == 7650.0  # wet, by ID 1367
    row24 = frame[pd.to_datetime(frame["date"]) == "2026-12-24"].iloc[0]
    assert row24["Urea"] == 1822.50                     # screenshot anchor
    assert meta.unresolved_rows >= 1                    # legacy ambiguous flagged
    assert (raw["Commodity"] == "Thiourea").any()        # decoy present in raw...
    assert row25["Urea"] == 1827.50                      # ...but never averaged in


def test_historical_run_passes_and_writes_artifacts(tmp_path):
    outdir = tmp_path / "test_output"
    suites, exit_code = harness.run("historical_data_test", outdir)
    assert exit_code == 0
    assert all(s.ok for s in suites)
    for name in ["summary.md", "summary.json", "phosphoric_report.md",
                 "urea_report.md", "datetime_report.md",
                 "report_generation_report.md", "data_validation_report.md",
                 "preview_report.xlsx", "email_preview.html"]:
        assert (outdir / name).exists(), name
    import json
    summary = json.loads((outdir / "summary.json").read_text(encoding="utf-8"))
    assert summary["overall"] == "PASS"
    assert summary["email_sent"] is False
    preview = (outdir / "email_preview.html").read_text(encoding="utf-8")
    assert "TEST PREVIEW" in preview and "No email was sent" in preview


def test_live_suite_passes_with_mocked_fixture_page(tmp_path):
    fixture = harness.FIXTURE_HTML.read_text(encoding="utf-8")

    def fake_fetch(url):
        return fixture if url.endswith("2026-1224.html") else None

    suite = harness.run_live_suite(tmp_path, fetch_fn=fake_fetch, today=date(2026, 12, 25))
    assert suite.ok, [(c["label"], c["detail"]) for c in suite.checks if c["status"] == "FAIL"]
    assert (tmp_path / "live_parsed.csv").exists()


def test_live_suite_unreachable_is_fail_not_fabricated(tmp_path):
    suite = harness.run_live_suite(tmp_path, fetch_fn=lambda url: None,
                                   today=date(2026, 12, 25))
    assert not suite.ok
    assert suite.failed >= 5
    csv_text = (tmp_path / "live_parsed.csv").read_text(encoding="utf-8")
    assert csv_text.strip().count("\n") == 0  # header only — no invented rows


def test_output_dir_guard_refuses_production_data():
    with pytest.raises(SystemExit):
        harness.assert_safe_outdir(REPO / "data" / "processed")


def test_test_workflow_static_safety():
    text = (REPO / ".github" / "workflows" / "sunsirs_test.yml").read_text(encoding="utf-8")
    low = text.lower()
    assert "workflow_dispatch" in text
    assert "schedule:" not in low                 # manual only — never auto-runs
    assert "secrets." not in low                  # no credentials accessible, ever
    assert "contents: read" in low                # cannot push/commit anything
    assert "upload-artifact" in low
    assert "retention-days: 14" in low
    assert "persist-credentials: false" in low


def test_production_workflow_unchanged_schedule():
    text = (REPO / ".github" / "workflows" / "sunsirs_weekly.yml").read_text(encoding="utf-8")
    assert "0 13 * * 0" in text                   # Sunday 20:00 VN
    assert "TZ: Asia/Ho_Chi_Minh" in text


def test_harness_source_has_no_mail_transport():
    src = (REPO / "scripts" / "github_test_run.py").read_text(encoding="utf-8")
    for tok in ["send_" + "email(", "smtp" + "lib", "SMTP" + "_SSL", "send" + "mail("]:
        assert tok not in src
