"""Scraper parser tests against saved SunSirs HTML (mocked source, offline)."""
from datetime import date

import pandas as pd
import pytest

from src.commodities import sunsirs_scraper as scraper
from src.common.prices import PriceColumnError

EMPTY_HTML = """
<html><body><div>100 Spot Commodities Price Chart -</div>
<table><tr><th>Commodity</th><th>Sectors</th><th></th><th></th><th>Change</th></tr></table>
</body></html>
"""

BAD_HEADERS_HTML = """
<html><body>Price Chart - 25/12/2026
<table>
<tr><th>Commodity</th><th>Sectors</th><th>Foo</th><th>Bar</th><th>Change</th></tr>
<tr><td><a href="https://sunsirs.com/uk/prodetail-89.html">Urea</a></td><td>Chemical</td><td>1</td><td>2</td><td>0%</td></tr>
</table></body></html>
"""

LITERAL_HEADERS_NO_DATE_HTML = """
<html><body>
<table>
<tr><th>Commodity</th><th>Sectors</th><th>Previous day price</th><th>Current day price</th><th>Change</th></tr>
<tr><td><a href="https://sunsirs.com/uk/prodetail-89.html">Urea</a></td><td>Chemical</td><td>1,822.50</td><td>1,827.50</td><td>0.27%</td></tr>
</table></body></html>
"""


def test_parse_uses_embedded_assessment_date_not_url_date(daily_html):
    # URL encodes 2026-12-24 (previous trading day); page assesses 2026-12-25.
    records = scraper.parse_prices(daily_html, date(2026, 12, 24))
    assert records, "expected rows parsed from fixture"
    assert {r["date"] for r in records} == {"2026-12-25"}
    assert {r["requested_date"] for r in records} == {"2026-12-24"}
    assert {r["previous_date"] for r in records} == {"2026-12-24"}
    assert {r["date_resolution"] for r in records} == {"source_embedded"}


def test_parse_urea_current_price_is_not_previous(daily_html):
    records = scraper.parse_prices(daily_html, date(2026, 12, 24))
    urea = [r for r in records if r["sunsirs_product_id"] == "89"]
    assert len(urea) == 1
    # prodetail-89 reference (screenshot): 2026-12-24 = 1822.50, 2026-12-25 = 1827.50
    assert urea[0]["Previous day price"] == "1,822.50"
    assert urea[0]["Current day price"] == "1,827.50"


def test_parse_both_phosphoric_acids_kept_separately(daily_html):
    records = scraper.parse_prices(daily_html, date(2026, 12, 24))
    pa = [r for r in records if r["Commodity"] == "Phosphoric acid"]
    assert len(pa) == 2
    by_id = {r["sunsirs_product_id"]: r for r in pa}
    assert by_id["709"]["product_id"] == "PHOSPHORIC_ACID"
    assert by_id["709"]["Current day price"] == "8,150.00"
    assert by_id["1367"]["product_id"] == "WET_PROCESS_PHOSPHORIC_ACID"
    assert by_id["1367"]["Current day price"] == "7,650.00"


def test_parse_weekend_empty_page_returns_no_records():
    assert scraper.parse_prices(EMPTY_HTML, date(2026, 12, 26)) == []


def test_parse_unexpected_headers_raise_explicitly():
    with pytest.raises(PriceColumnError):
        scraper.parse_prices(BAD_HEADERS_HTML, date(2026, 12, 24))


def test_parse_fallback_when_page_has_no_date():
    records = scraper.parse_prices(LITERAL_HEADERS_NO_DATE_HTML, date(2026, 12, 24))
    assert records[0]["date"] == "2026-12-24"
    assert records[0]["date_resolution"] == "fallback_requested_date"
    assert records[0]["Current day price"] == "1,827.50"


def test_append_dedup_by_product_id_keeps_both_phosphoric(tmp_path, daily_html):
    path = tmp_path / "raw.parquet"
    records = scraper.parse_prices(daily_html, date(2026, 12, 24))
    combined = scraper.append_rows_to_parquet(records, path)
    pa = combined[combined["Commodity"] == "Phosphoric acid"]
    assert len(pa) == 2  # not collapsed by display name

    # Re-appending the same day (lookback recheck) must not duplicate.
    combined2 = scraper.append_rows_to_parquet(records, path)
    assert len(combined2) == len(combined)

    # A revised price for the same product/date replaces, other product intact.
    revised = [dict(r) for r in records if r["sunsirs_product_id"] == "709"]
    revised[0]["Current day price"] = "8,200.00"
    combined3 = scraper.append_rows_to_parquet(revised, path)
    row709 = combined3[combined3["sunsirs_product_id"] == "709"].iloc[0]
    row1367 = combined3[combined3["sunsirs_product_id"] == "1367"].iloc[0]
    assert row709["Current day price"] == "8,200.00"
    assert row1367["Current day price"] == "7,650.00"


def test_append_verified_row_replaces_legacy_exact_name_row(tmp_path, daily_html):
    """A new ID-verified row must replace the legacy row for same date+product."""
    path = tmp_path / "raw.parquet"
    records = scraper.parse_prices(daily_html, date(2026, 12, 24))
    legacy_urea = [{
        "date": "2026-12-25", "Commodity": "Urea", "Sectors": "Chemical",
        "Previous day price": "1,822.50", "Current day price": "1,800.00",
        "Change": "0.00%", "sunsirs_product_id": "", "product_url": "",
        "product_id": "UREA", "identity_resolution": "legacy_exact_name",
        "requested_date": "2026-12-24", "previous_date": "2026-12-24",
        "source_date": "2026-12-25", "date_resolution": "derived_next_trading_day",
    }]
    scraper.append_rows_to_parquet(legacy_urea, path)
    combined = scraper.append_rows_to_parquet(records, path)
    urea = combined[combined["Commodity"] == "Urea"]
    assert len(urea) == 1
    assert urea.iloc[0]["Current day price"] == "1,827.50"  # verified row wins
    assert urea.iloc[0]["identity_resolution"] == "verified_id"


def test_get_last_saved_date(tmp_path, daily_html):
    path = tmp_path / "raw.parquet"
    records = scraper.parse_prices(daily_html, date(2026, 12, 24))
    scraper.append_rows_to_parquet(records, path)
    assert scraper.get_last_saved_date(path) == date(2026, 12, 25)
    assert scraper.get_last_saved_date(tmp_path / "missing.parquet") is None


# Regression (2026-12-29 incident): the live SunSirs header row uses <td>,
# not <th>. The old two-pass parser leaked the header into its link list and
# shifted every product ID by one row (Cryolite→Wet, Raw silk→Sugar,
# Caustic soda→Urea). This fixture mirrors the live page shape, including a
# blank-name row mid-table.
TD_HEADER_HTML = """
<html><body><div>100 Spot Commodities Price Chart - 24/12/2026</div>
<div>It was assessed by SunSirs that in the tracked commodities, prices changed on 24/12/2026.</div>
<table>
<tr><td>Commodity</td><td>Sectors</td><td>12-23</td><td>12-24</td><td>Change</td></tr>
<tr><td><a href="https://sunsirs.com/uk/prodetail-89.html">Urea</a></td><td>Chemical</td><td>1,810.00</td><td>1,822.50</td><td>0.69%</td></tr>
<tr><td><a href="https://sunsirs.com/uk/prodetail-368.html">Caustic soda</a></td><td>Chemical</td><td>600.00</td><td>600.00</td><td>0.00%</td></tr>
<tr><td><a href="https://sunsirs.com/uk/prodetail-709.html">Phosphoric acid</a></td><td>Chemical</td><td>8,150.00</td><td>8,150.00</td><td>0.00%</td></tr>
<tr><td><a href="https://sunsirs.com/uk/prodetail-1367.html">Phosphoric acid</a></td><td>Chemical</td><td>7,616.67</td><td>7,650.00</td><td>0.44%</td></tr>
<tr><td><a href="https://sunsirs.com/uk/prodetail-557.html">Cryolite</a></td><td>Chemical</td><td>8,900.00</td><td>8,900.00</td><td>0.00%</td></tr>
<tr><td></td><td>Chemical</td><td>53,833.33</td><td>53,833.33</td><td>0.00%</td></tr>
<tr><td><a href="https://sunsirs.com/uk/prodetail-564.html">White granulated sugar</a></td><td>Chemical</td><td>5,086.67</td><td>5,086.67</td><td>0.00%</td></tr>
<tr><td><a href="https://sunsirs.com/uk/prodetail-322.html">Raw silk</a></td><td>Chemical</td><td>434,700.00</td><td>434,700.00</td><td>0.00%</td></tr>
</table></body></html>
"""


def test_parse_td_header_no_id_shift():
    records = scraper.parse_prices(TD_HEADER_HTML, date(2026, 12, 23))
    by_sid = {r["sunsirs_product_id"]: r for r in records}
    assert by_sid["89"]["Commodity"] == "Urea"
    assert by_sid["89"]["product_id"] == "UREA"
    assert by_sid["89"]["Current day price"] == "1,822.50"
    assert by_sid["709"]["product_id"] == "PHOSPHORIC_ACID"
    assert by_sid["709"]["Current day price"] == "8,150.00"
    assert by_sid["1367"]["product_id"] == "WET_PROCESS_PHOSPHORIC_ACID"
    assert by_sid["1367"]["Current day price"] == "7,650.00"
    assert by_sid["564"]["product_id"] == "WHITE_GRANULATED_SUGAR"
    assert by_sid["564"]["Current day price"] == "5,086.67"
    # Neighbours must NOT inherit a registered product_id.
    assert by_sid["557"]["Commodity"] == "Cryolite"
    assert by_sid["557"]["product_id"] == ""
    assert by_sid["322"]["Commodity"] == "Raw silk"
    assert by_sid["322"]["product_id"] == ""
    assert by_sid["368"]["product_id"] == ""
    # Exactly one record per registered product (no shifted duplicates).
    pids = [r["product_id"] for r in records if r["product_id"]]
    assert sorted(pids) == ["PHOSPHORIC_ACID", "UREA",
                            "WET_PROCESS_PHOSPHORIC_ACID", "WHITE_GRANULATED_SUGAR"]


def test_clean_price_series_strict():
    s = pd.Series(["1,822.50", "", "-", "abc", "1.2.3"])
    out = scraper.clean_price(s)
    assert out.iloc[0] == 1822.5
    assert out.iloc[1:].isna().all()
