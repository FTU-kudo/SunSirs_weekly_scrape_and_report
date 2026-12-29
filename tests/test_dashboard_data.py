"""Dashboard export completeness tests (regression: Glass was dropped)."""
import pandas as pd
import pytest

from scripts.build_dashboard_data import (
    LEGACY_PA_LABEL,
    VERIFIED_1367_LABEL,
    VERIFIED_709_LABEL,
    build_dashboard_data,
)


def _raw():
    rows = []
    base = [
        ("2026-12-24", "Glass", "Chemical", "12.25", "", ""),
        ("2026-12-25", "Glass", "Chemical", "12.25", "", ""),
        ("2026-12-24", "Urea", "Chemical", "1,822.50", "", ""),
        ("2026-12-25", "Urea", "Chemical", "1,827.50", "", ""),
        ("2026-12-25", "", "Chemical", "999", "", ""),  # empty name → excluded
        ("2026-12-24", "Phosphoric acid", "Chemical", "7,650.00", "", "UNRESOLVED"),
        ("2026-12-25", "Phosphoric acid", "Chemical", "7,650.00", "", "UNRESOLVED"),
        ("2026-12-24", "Phosphoric acid", "Chemical", "8,150.00", "709", "PHOSPHORIC_ACID"),
        ("2026-12-24", "Phosphoric acid", "Chemical", "7,650.00", "1367", "WET_PROCESS_PHOSPHORIC_ACID"),
        ("2026-12-25", "Phosphoric acid", "Chemical", "7,650.00", "1367", "WET_PROCESS_PHOSPHORIC_ACID"),
    ]
    for d, name, sec, price, sid, pid in base:
        rows.append({
            "date": d, "Commodity": name, "Sectors": sec,
            "Previous day price": price, "Current day price": price, "Change": "0.00%",
            "sunsirs_product_id": sid, "product_id": pid,
        })
    return pd.DataFrame(rows)


def test_all_parquet_names_exported_including_glass():
    data = build_dashboard_data(_raw())
    names = {s["name"] for s in data["series"]}
    assert "Glass" in names
    assert "Urea" in names
    assert data["meta"]["missing_names"] == []
    assert data["meta"]["parquet_distinct_names"] == 3  # Glass, Urea, Phosphoric acid
    assert data["meta"]["empty_name_rows_excluded"] == 1


def test_phosphoric_split_into_legacy_and_verified_series():
    data = build_dashboard_data(_raw())
    names = {s["name"] for s in data["series"]}
    assert LEGACY_PA_LABEL in names
    assert VERIFIED_709_LABEL in names
    assert VERIFIED_1367_LABEL in names
    assert "Phosphoric acid" not in names  # no ambiguous bare series


def test_prices_and_dates_correct():
    data = build_dashboard_data(_raw())
    assert data["meta"]["date_min"] == "2026-12-24"
    assert data["meta"]["date_max"] == "2026-12-25"
    urea = next(s for s in data["series"] if s["name"] == "Urea")
    assert urea["last_price"] == 1827.50
    assert urea["n"] == 2
