"""
Date handling — business timezone Asia/Ho_Chi_Minh (UTC+07:00).

Three different dates must never be conflated (the historical one-day shift
came from conflating the first two):

* requested_date  — date encoded in the SunSirs URL we fetched
  (`sdetail-day-YYYY-MMDD`); on SunSirs this is the *previous* trading day.
* source/assessment date — date embedded in the page itself
  ("Price Chart - DD/MM/YYYY") and in the right-hand MM-DD column header;
  the "Current day price" belongs to this date.
* report cutoff — latest verified assessment date present in the dataset;
  this (not "today") is what the email/Excel may claim.

All "today" calculations use the explicit Vietnam timezone, never the
runner's implicit local timezone.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


class SourceDateError(ValueError):
    """Raised when source column headers cannot be mapped to calendar dates."""


def now_vn() -> datetime:
    return datetime.now(VN_TZ)


def today_vn() -> date:
    return now_vn().date()


def to_vn_date(dt: datetime) -> date:
    """Vietnam calendar date for an aware datetime (testable pure helper)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(VN_TZ).date()


_ASSESSMENT_RES = [
    re.compile(r"Price Chart\s*-\s*(\d{2})/(\d{2})/(\d{4})", re.IGNORECASE),
    re.compile(r"assessed by SunSirs.*?on\s*(\d{2})/(\d{2})/(\d{4})",
               re.IGNORECASE | re.DOTALL),
]
_MMDD_RE = re.compile(r"^(\d{2})-(\d{2})$")


def parse_assessment_date(page_text: str) -> date | None:
    """Extract the DD/MM/YYYY assessment date embedded in a daily page."""
    if not page_text:
        return None
    for rx in _ASSESSMENT_RES:
        m = rx.search(page_text)
        if m:
            day, month, year = (int(g) for g in m.groups())
            try:
                return date(year, month, day)
            except ValueError:
                return None
    return None


def resolve_mmdd_header(mmdd: str, assessment: date) -> date:
    """
    Map an 'MM-DD' column header to a full date near the assessment date.

    Handles the Dec→Jan year boundary: assessment 2027-01-01 with header
    '12-31' resolves to 2026-12-31, never 2027-12-31 (11 months in future).
    """
    m = _MMDD_RE.match(str(mmdd).strip())
    if not m:
        raise SourceDateError(f"Header ngày không đúng định dạng MM-DD: {mmdd!r}")
    month, day = int(m.group(1)), int(m.group(2))
    candidates = []
    for year in (assessment.year - 1, assessment.year, assessment.year + 1):
        try:
            candidates.append(date(year, month, day))
        except ValueError:
            continue  # e.g. 02-29 in a non-leap year
    if not candidates:
        raise SourceDateError(f"Không tạo được ngày từ header {mmdd!r}")
    # Closest candidate not after the assessment by more than a few days,
    # preferring dates <= assessment (previous/current columns are <= today).
    past = [c for c in candidates if c <= assessment]
    if past:
        return max(past)
    return min(candidates)


def header_is_mmdd(header: object) -> bool:
    return bool(_MMDD_RE.match(str(header or "").strip()))


def scrape_url_dates(
    last_saved_assessment: date | None,
    today: date,
    series_start: date,
    lookback_days: int = 14,
) -> list[date]:
    """
    URL dates to fetch on this run.

    First run: series_start..today. Incremental runs re-fetch a lookback
    window ending today so late-published/revised SunSirs pages are rechecked;
    deduplication by (assessment_date, product_id) makes overlaps safe.
    Note the URL date is the *previous* trading day relative to the page's
    assessment date — the parser, not this list, determines record dates.
    """
    if last_saved_assessment is None:
        start = series_start
    else:
        start = max(series_start, last_saved_assessment - _timedelta(days=lookback_days))
    if start > today:
        return []
    out, cur = [], start
    while cur <= today:
        out.append(cur)
        cur += _timedelta(days=1)
    return out


def _timedelta(**kw):
    from datetime import timedelta
    return timedelta(**kw)
