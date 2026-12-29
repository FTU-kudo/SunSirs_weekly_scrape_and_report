"""Issue 3 date/timezone unit tests."""
from datetime import date, datetime, timezone

from src.common.dates import (
    parse_assessment_date,
    resolve_mmdd_header,
    scrape_url_dates,
    to_vn_date,
)


def test_parse_assessment_date_from_page_text():
    text = "100 Spot Commodities Price Chart - 25/12/2026 ... assessed ... on 25/12/2026."
    assert parse_assessment_date(text) == date(2026, 12, 25)


def test_parse_assessment_date_missing():
    assert parse_assessment_date("no date here") is None


def test_mmdd_header_year_boundary_dec_to_jan():
    assessment = date(2027, 1, 1)
    assert resolve_mmdd_header("12-31", assessment) == date(2026, 12, 31)
    assert resolve_mmdd_header("01-01", assessment) == date(2027, 1, 1)


def test_mmdd_header_leap_year():
    assert resolve_mmdd_header("02-29", date(2024, 3, 1)) == date(2024, 2, 29)
    assert resolve_mmdd_header("02-28", date(2023, 3, 1)) == date(2023, 2, 28)


def test_mmdd_header_month_end():
    assert resolve_mmdd_header("04-30", date(2026, 5, 1)) == date(2026, 4, 30)


def test_vietnam_date_from_utc_evening():
    # 18:00 UTC Sunday = 01:00 VN Monday
    assert to_vn_date(datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc)) == date(2026, 12, 28)


def test_sunday_2000_vietnam_is_sunday_in_utc():
    # Sunday 13:00 UTC = Sunday 20:00 VN (the weekly cron instant)
    assert to_vn_date(datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc)) == date(2026, 12, 27)


def test_scrape_window_includes_lookback_recheck():
    # Last assessment Fri 2026-12-25, run Sun 2026-12-27, lookback 14:
    # URL window must reach back before last_saved so recent days recheck,
    # and must end today (no skipped trading URL dates in between).
    urls = scrape_url_dates(date(2026, 12, 25), date(2026, 12, 27), date(2018, 1, 1), 14)
    assert urls[0] == date(2026, 12, 11)
    assert urls[-1] == date(2026, 12, 27)
    assert len(urls) == 17


def test_scrape_window_first_run_starts_at_series_start():
    urls = scrape_url_dates(None, date(2018, 1, 3), date(2018, 1, 1), 14)
    assert urls == [date(2018, 1, 1), date(2018, 1, 2), date(2018, 1, 3)]
