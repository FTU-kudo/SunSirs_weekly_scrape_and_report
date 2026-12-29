"""
Price-column identification and safe numeric conversion.

Root cause of the historical Urea bug: the old selector

    next((c for c in cols if any(k in c.lower()
         for k in ["current day price", "price"])), None)

matches "Previous day price" (it contains "price") and, parquet column order
being Previous-before-Current, always selected the previous day's price.

The functions here require *exact* normalised header matches and raise
explicitly otherwise — there is intentionally no fallback to "any column
containing price".
"""

from __future__ import annotations

import re

import pandas as pd

CURRENT_DAY_PRICE = "current day price"
PREVIOUS_DAY_PRICE = "previous day price"

_MISSING_TOKENS = {"", "-", "—", "–", "na", "n/a", "null", "none", "--"}
_NUMERIC_RE = re.compile(r"^-?\d+(\.\d+)?$")


class PriceColumnError(ValueError):
    """Raised when the current-day (or previous-day) price column cannot be
    identified unambiguously from the source headers."""


def _norm(header: object) -> str:
    return " ".join(str(header or "").strip().lower().split())


def select_exact_price_column(columns, exact_name: str, *, required: bool = True) -> str | None:
    """Return the column whose normalised name equals `exact_name` exactly."""
    for col in columns:
        if _norm(col) == exact_name:
            return col
    if required:
        raise PriceColumnError(
            f"Không tìm thấy cột giá chính xác '{exact_name}'. "
            f"Các cột hiện có: {list(columns)}. "
            "Từ chối fallback sang cột giá khác (tránh chọn nhầm giá ngày trước)."
        )
    return None


def select_current_price_column(columns, *, required: bool = True) -> str | None:
    return select_exact_price_column(columns, CURRENT_DAY_PRICE, required=required)


def select_previous_price_column(columns, *, required: bool = False) -> str | None:
    return select_exact_price_column(columns, PREVIOUS_DAY_PRICE, required=required)


def clean_price_value(value: object) -> float | None:
    """
    Convert one raw price cell to float, or None when missing/invalid.

    Handles thousand separators, whitespace and common currency symbols.
    Rejects ambiguous tokens (multiple dots, embedded letters, …) instead of
    silently stripping characters into a plausible-but-wrong number.
    Missing stays missing — never 0.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return None if pd.isna(value) else float(value)

    s = str(value).strip()
    if s.lower() in _MISSING_TOKENS:
        return None
    # Remove currency symbols / thousand separators / spaces only.
    s = s.replace("¥", "").replace("￥", "").replace("元", "")
    s = re.sub(r"[$€£]", "", s)
    s = s.replace(",", "").replace(" ", "").replace("\u00a0", "")
    if s.lower() in _MISSING_TOKENS:
        return None
    if not _NUMERIC_RE.match(s):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def clean_price_series(series: pd.Series) -> pd.Series:
    """Vectorised-ish wrapper: raw strings -> float64 with NaN for missing."""
    if pd.api.types.is_numeric_dtype(series):
        return pd.to_numeric(series, errors="coerce")
    return pd.Series(
        [clean_price_value(v) for v in series.astype(object)],
        index=series.index,
        dtype="float64",
    )


def count_invalid_prices(series: pd.Series) -> int:
    """How many non-missing-looking raw values failed strict conversion."""
    bad = 0
    for v in series.astype(object):
        if v is None or (isinstance(v, float) and pd.isna(v)):
            continue
        if str(v).strip().lower() in _MISSING_TOKENS:
            continue
        if clean_price_value(v) is None:
            bad += 1
    return bad
