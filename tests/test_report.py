"""Report builder, Excel output, gate and mocked-SMTP end-to-end tests."""
from datetime import date
from io import BytesIO

import pandas as pd
import pytest
from openpyxl import load_workbook

from src.commodities import sunsirs_scraper as scraper
from src.common.report_data import (
    DataQualityError,
    build_report_frame,
    build_validated_report_frame,
)
from src.reports import send_report


def _new_schema_rows():
    """Two assessment days, all 7 products, phosphoric verified by ID."""
    base = [
        # date, prev_date, sid, pid, name, prev_price, cur_price
        ("2026-12-24", "2026-12-23", "89", "UREA", "Urea", "1,807.50", "1,822.50"),
        ("2026-12-25", "2026-12-24", "89", "UREA", "Urea", "1,822.50", "1,827.50"),
        ("2026-12-24", "2026-12-23", "709", "PHOSPHORIC_ACID", "Phosphoric acid", "8,150.00", "8,150.00"),
        ("2026-12-25", "2026-12-24", "709", "PHOSPHORIC_ACID", "Phosphoric acid", "8,150.00", "8,200.00"),
        ("2026-12-24", "2026-12-23", "1367", "WET_PROCESS_PHOSPHORIC_ACID", "Phosphoric acid", "7,650.00", "7,650.00"),
        ("2026-12-25", "2026-12-24", "1367", "WET_PROCESS_PHOSPHORIC_ACID", "Phosphoric acid", "7,650.00", "7,700.00"),
        ("2026-12-25", "2026-12-24", "708", "PHOSPHORUS_YELLOW", "Phosphorus yellow", "28,192.67", "28,200.00"),
        ("2026-12-25", "2026-12-24", "355", "HYDROCHLORIC_ACID", "Hydrochloric acid", "182.86", "175.71"),
        ("2026-12-25", "2026-12-24", "236", "SULFURIC_ACID", "Sulfuric acid", "987.50", "990.00"),
        ("2026-12-25", "2026-12-24", "564", "WHITE_GRANULATED_SUGAR", "White granulated sugar", "5,086.67", "5,056.67"),
    ]
    rows = []
    for (d, prev, sid, pid, name, pp, cp) in base:
        rows.append({
            "date": d, "requested_date": prev, "previous_date": prev,
            "source_date": d, "date_resolution": "source_embedded",
            "Commodity": name, "Sectors": "Chemical",
            "Previous day price": pp, "Current day price": cp, "Change": "0.00%",
            "sunsirs_product_id": sid, "product_url": f"https://sunsirs.com/uk/prodetail-{sid}.html",
            "product_id": pid, "identity_resolution": "verified_id",
        })
    return pd.DataFrame(rows)


def test_frame_urea_uses_current_not_previous_price():
    frame, _meta = build_report_frame(_new_schema_rows())
    row = frame[pd.to_datetime(frame["date"]) == pd.Timestamp("2026-12-25")].iloc[0]
    assert row["Urea"] == pytest.approx(1827.50)  # not 1822.50 (previous day)


def test_frame_phosphoric_columns_are_separate_not_averaged():
    frame, meta = build_report_frame(_new_schema_rows())
    row = frame[pd.to_datetime(frame["date"]) == pd.Timestamp("2026-12-25")].iloc[0]
    assert row["Phosphoric Acid"] == pytest.approx(8200.0)
    assert row["Wet Process Phosphoric Acid"] == pytest.approx(7700.0)
    assert meta.price_column == "Current day price"
    assert pd.Timestamp(meta.cutoff).date() == date(2026, 12, 25)


def test_extreme_jump_warns_but_does_not_block():
    """2026-12-29 incident symptom: Sugar 5,086.67 → 434,700 (Raw silk price)."""
    rows = _new_schema_rows()
    sugar25 = rows[(rows.product_id == "WHITE_GRANULATED_SUGAR")].iloc[0].to_dict()
    sugar24 = dict(sugar25, date="2026-12-24", previous_date="2026-12-23",
                   requested_date="2026-12-23", source_date="2026-12-24",
                   **{"Previous day price": "5,120.00", "Current day price": "5,086.67"})
    rows.loc[rows.product_id == "WHITE_GRANULATED_SUGAR", "Current day price"] = "434,700.00"
    rows = pd.concat([rows, pd.DataFrame([sugar24])], ignore_index=True)
    _frame, _meta, warnings = build_validated_report_frame(rows, today=date(2026, 12, 29))
    assert any("White granulated sugar" in w and "nhảy giá" in w for w in warnings)


def test_frame_conflicting_duplicates_are_fatal_not_averaged():
    rows = _new_schema_rows()
    dup = rows.iloc[[3]].copy()  # PHOSPHORIC_ACID 2026-12-25
    dup["Current day price"] = "7,700.00"  # wet-process value colliding by ID 709
    bad = pd.concat([rows, dup], ignore_index=True)
    with pytest.raises(DataQualityError):
        build_report_frame(bad)


def test_legacy_phosphoric_only_fails_gate():
    rows = _new_schema_rows()
    legacy = rows[~rows["sunsirs_product_id"].isin(["709", "1367"])].copy()
    legacy.loc[legacy["Commodity"].isin(["Phosphorus yellow", "Hydrochloric acid",
                                        "Sulfuric acid", "White granulated sugar", "Urea"]),
               ["product_id", "identity_resolution", "sunsirs_product_id"]] = \
        legacy.loc[legacy["Commodity"].isin(["Phosphorus yellow", "Hydrochloric acid",
                                             "Sulfuric acid", "White granulated sugar", "Urea"]),
                   ["product_id", "identity_resolution", "sunsirs_product_id"]]
    legacy_pa = pd.DataFrame([{
        "date": "2026-12-25", "requested_date": "2026-12-24", "previous_date": "2026-12-24",
        "source_date": "2026-12-25", "date_resolution": "derived_next_trading_day",
        "Commodity": "Phosphoric acid", "Sectors": "Chemical",
        "Previous day price": "7,650.00", "Current day price": "7,650.00", "Change": "0.00%",
        "sunsirs_product_id": "", "product_url": "",
        "product_id": "UNRESOLVED", "identity_resolution": "ambiguous_legacy_name",
    }])
    bad = pd.concat([legacy, legacy_pa], ignore_index=True)
    frame, meta = build_report_frame(bad)
    assert meta.unresolved_rows == 1
    assert frame["Phosphoric Acid"].isna().all()  # excluded, not published
    with pytest.raises(DataQualityError):
        build_validated_report_frame(bad, today=date(2026, 12, 29))


def test_missing_current_price_column_fails(tmp_path):
    rows = _new_schema_rows().drop(columns=["Current day price"])
    with pytest.raises(DataQualityError):
        build_report_frame(rows)


def test_validated_frame_passes_for_good_data():
    frame, meta, warnings = build_validated_report_frame(
        _new_schema_rows(), today=date(2026, 12, 27))
    assert pd.Timestamp(meta.cutoff).date() == date(2026, 12, 25)


def test_excel_contains_separate_phosphoric_columns_and_cutoff(tmp_path):
    path = tmp_path / "raw.parquet"
    _new_schema_rows().to_parquet(path, index=False, engine="pyarrow")
    xlsx = send_report.build_xlsx_bytes(path)
    wb = load_workbook(BytesIO(xlsx))
    ws = wb["Commodity Prices"]
    headers = [c.value for c in ws[1]]
    assert "Wet Process Phosphoric Acid" in headers
    assert "Phosphoric Acid" in headers

    wet_col = headers.index("Wet Process Phosphoric Acid") + 1
    plain_col = headers.index("Phosphoric Acid") + 1
    urea_col = headers.index("Urea") + 1
    rows = {str(ws.cell(r, 1).value): r for r in range(2, ws.max_row + 1)}
    r = rows["2026-12-25"]
    assert ws.cell(r, urea_col).value == pytest.approx(1827.50)
    assert ws.cell(r, plain_col).value == pytest.approx(8200.0)
    assert ws.cell(r, wet_col).value == pytest.approx(7700.0)

    info = {c[0].value: c[1].value for c in wb["Info"].iter_rows(min_row=1, max_col=2)}
    assert info["Report cutoff (latest verified source date)"] == "2026-12-25"


class FakeSMTP:
    instances = []

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.sent = None
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        self.user = user

    def sendmail(self, sender, recipients, message):
        self.sent = (sender, recipients, message)


def test_send_email_blocked_when_gate_fails(tmp_path, monkeypatch):
    FakeSMTP.instances.clear()
    rows = _new_schema_rows()
    rows = rows[rows["sunsirs_product_id"] != "709"]  # plain phosphoric missing
    path = tmp_path / "raw.parquet"
    rows.to_parquet(path, index=False, engine="pyarrow")
    monkeypatch.setattr(send_report, "RAW_PARQUET", path)
    monkeypatch.setenv("GMAIL_USER", "sender@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "dummy")
    monkeypatch.setenv("RECIPIENT_EMAILS", "rcpt@example.com")
    with pytest.raises(DataQualityError):
        send_report.send_email(smtp_factory=FakeSMTP)
    assert FakeSMTP.instances == []  # SMTP never even connected


def test_send_email_subject_and_filename_use_cutoff_not_today(tmp_path, monkeypatch):
    FakeSMTP.instances.clear()
    path = tmp_path / "raw.parquet"
    _new_schema_rows().to_parquet(path, index=False, engine="pyarrow")
    monkeypatch.setattr(send_report, "RAW_PARQUET", path)
    monkeypatch.setenv("GMAIL_USER", "sender@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "dummy")
    monkeypatch.setenv("RECIPIENT_EMAILS", "rcpt@example.com")

    send_report.send_email(smtp_factory=FakeSMTP)
    assert len(FakeSMTP.instances) == 1
    _sender, recipients, message = FakeSMTP.instances[0].sent
    assert recipients == ["rcpt@example.com"]

    # Decode MIME properly (UTF-8 body is base64 in the raw string).
    from email import message_from_string
    from email.header import decode_header

    parsed = message_from_string(message)
    subject = "".join(
        part.decode(charset or "utf-8") if isinstance(part, bytes) else part
        for part, charset in decode_header(parsed["Subject"])
    )
    body = "".join(
        part.get_payload(decode=True).decode("utf-8", "replace")
        for part in parsed.walk() if part.get_content_type() == "text/plain"
    )
    # Cutoff is 2026-12-25 (source), regardless of the run date.
    assert "dữ liệu đến 25/12/2026" in subject
    assert "dữ liệu đến ngày 25/12/2026" in body
    assert "SunSirs_Commodity_Prices_2026-12-25.xlsx" in message
    assert "Wet Process Phosphoric Acid" in body


def test_end_to_end_fixture_html_to_excel(tmp_path, daily_html):
    """HTML → parse → parquet → validated frame → XLSX (mocked source)."""
    path = tmp_path / "raw.parquet"
    records = scraper.parse_prices(daily_html, date(2026, 12, 24))
    scraper.append_rows_to_parquet(records, path)

    xlsx = send_report.build_xlsx_bytes(path)
    wb = load_workbook(BytesIO(xlsx))
    ws = wb["Commodity Prices"]
    headers = [c.value for c in ws[1]]
    urea_col = headers.index("Urea") + 1
    assert str(ws.cell(2, 1).value) == "2026-12-25"
    assert ws.cell(2, urea_col).value == pytest.approx(1827.50)
