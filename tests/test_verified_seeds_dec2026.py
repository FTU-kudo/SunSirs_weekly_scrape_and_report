"""Verified Dec-2026 seed/correction records (customer-report backfill)."""
import pandas as pd

from scripts.apply_verified_seeds_dec2026 import apply_seeds, build_seed_records
from src.commodities.sunsirs_scraper import append_rows_to_parquet


def test_seed_records_cover_dec07_to_dec29_both_phosphoric():
    recs = build_seed_records()
    pa = [r for r in recs if r["Commodity"] == "Phosphoric acid"]
    dates709 = sorted(r["date"] for r in pa if r["sunsirs_product_id"] == "709")
    dates1367 = sorted(r["date"] for r in pa if r["sunsirs_product_id"] == "1367")
    assert dates709 == dates1367
    assert dates709[0] == "2026-12-07" and dates709[-1] == "2026-12-29"
    assert len(dates709) == 17  # trading days Dec 7-11, 14-18, 21-25, 28-29


def test_dec28_29_rows_cover_all_seven_products():
    recs = build_seed_records()
    for assess in ("2026-12-28", "2026-12-29"):
        day = [r for r in recs if r["date"] == assess]
        assert sorted(r["sunsirs_product_id"] for r in day) == \
            ["1367", "236", "355", "564", "708", "709", "89"]


def test_dec28_29_spot_values():
    recs = {(r["date"], r["sunsirs_product_id"]): r for r in build_seed_records()}
    assert recs[("2026-12-28", "89")]["Current day price"] == "1,820.00"
    assert recs[("2026-12-29", "89")]["Current day price"] == "1,820.00"
    assert recs[("2026-12-28", "709")]["Current day price"] == "8,150.00"
    assert recs[("2026-12-29", "1367")]["Current day price"] == "7,650.00"
    assert recs[("2026-12-28", "236")]["Current day price"] == "962.50"
    assert recs[("2026-12-28", "564")]["Current day price"] == "5,063.33"
    assert recs[("2026-12-29", "564")]["Current day price"] == "5,060.00"
    assert recs[("2026-12-29", "355")]["Current day price"] == "175.71"


def test_dec14_25_rows_for_five_products():
    recs = build_seed_records()
    day14 = sorted(r["sunsirs_product_id"] for r in recs if r["date"] == "2026-12-14")
    assert day14 == ["1367", "236", "355", "564", "708", "709", "89"]
    by = {(r["date"], r["sunsirs_product_id"]): r for r in recs}
    assert by[("2026-12-14", "89")]["Current day price"] == "1,750.00"
    assert by[("2026-12-14", "89")]["Previous day price"] == "1,752.50"  # Dec-11 anchor
    assert by[("2026-12-23", "89")]["Current day price"] == "1,807.50"
    assert by[("2026-12-25", "236")]["Current day price"] == "987.50"
    assert by[("2026-12-25", "564")]["Previous day price"] == "5,086.67"
    # PY 12-24 comes from CORRECTIONS (revised), exactly once.
    py24 = [r for r in recs if r["date"] == "2026-12-24" and r["sunsirs_product_id"] == "708"]
    assert len(py24) == 1 and py24[0]["Current day price"] == "28,192.67"


def test_seed_spot_values():
    recs = {(r["date"], r["sunsirs_product_id"]): r for r in build_seed_records()}
    assert recs[("2026-12-18", "709")]["Current day price"] == "8,212.50"
    assert recs[("2026-12-18", "1367")]["Current day price"] == "7,616.67"
    assert recs[("2026-12-23", "1367")]["Current day price"] == "7,650.00"
    corr = recs[("2026-12-24", "708")]
    assert corr["Current day price"] == "28,192.67"  # SunSirs-revised value
    assert corr["Previous day price"] == "28,159.33"


def test_apply_is_idempotent(tmp_path):
    path = tmp_path / "raw.parquet"
    # Start from one legacy phosphorus-yellow row that the correction replaces.
    legacy = [{
        "date": "2026-12-24", "Commodity": "Phosphorus yellow", "Sectors": "Chemical",
        "Previous day price": "28,159.33", "Current day price": "28,159.33",
        "Change": "0.00%", "sunsirs_product_id": "", "product_url": "",
        "product_id": "PHOSPHORUS_YELLOW", "identity_resolution": "legacy_exact_name",
        "requested_date": "2026-12-23", "previous_date": "2026-12-23",
        "source_date": "2026-12-24", "date_resolution": "derived_next_trading_day",
    }]
    append_rows_to_parquet(legacy, path)
    out1 = apply_seeds(path)
    out2 = apply_seeds(path)
    assert len(out1) == len(out2)
    p = out2[(out2.Commodity == "Phosphorus yellow") & (out2.date == "2026-12-24")]
    assert len(p) == 1 and p.iloc[0]["Current day price"] == "28,192.67"
