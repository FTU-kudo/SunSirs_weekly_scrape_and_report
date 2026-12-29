"""Legacy parquet migration unit tests (synthetic mini-dataset)."""
from datetime import date

import pandas as pd
import pytest

from src.common.migration import migrate_legacy_dataframe


def _legacy():
    rows = []
    data = [
        ("2026-12-23", "Urea", "1,807.50", "1,822.50"),
        ("2026-12-24", "Urea", "1,822.50", "1,827.50"),
        ("2026-12-23", "Phosphoric acid", "7,650.00", "7,650.00"),
        ("2026-12-24", "Phosphoric acid", "7,650.00", "7,650.00"),
    ]
    for d, name, pp, cp in data:
        rows.append({"date": d, "Commodity": name, "Sectors": "Chemical",
                     "Previous day price": pp, "Current day price": cp, "Change": "0.00%"})
    return pd.DataFrame(rows)


def test_migration_shifts_to_assessment_and_preserves_requested():
    out, summary = migrate_legacy_dataframe(
        _legacy(), final_assessment_date=date(2026, 12, 25))
    urea = out[out["Commodity"] == "Urea"].sort_values("requested_date")
    assert list(urea["date"]) == ["2026-12-24", "2026-12-25"]
    assert list(urea["requested_date"]) == ["2026-12-23", "2026-12-24"]
    assert list(urea["previous_date"]) == ["2026-12-23", "2026-12-24"]
    # Raw price strings verbatim.
    assert list(urea["Current day price"]) == ["1,822.50", "1,827.50"]
    assert summary["unresolved_phosphoric_rows"] == 2
    assert set(out.loc[out["Commodity"] == "Phosphoric acid", "product_id"]) == {"UNRESOLVED"}
    assert set(urea["identity_resolution"]) == {"legacy_exact_name"}


def test_migration_final_row_unresolved_without_verified_date():
    out, summary = migrate_legacy_dataframe(_legacy())
    last = out[out["requested_date"] == "2026-12-24"]
    assert (last["date"] == "").all()
    assert (last["date_resolution"] == "unresolved_final_row").all()
    assert summary["unresolved_date_rows"] == 2


def test_migration_seeds_only_when_requested():
    out, summary = migrate_legacy_dataframe(
        _legacy(), final_assessment_date=date(2026, 12, 25), apply_verified_seeds=True)
    seeded = out[out["identity_resolution"] == "verified_id"]
    assert len(seeded) == 4
    assert set(seeded["product_id"]) == {"PHOSPHORIC_ACID", "WET_PROCESS_PHOSPHORIC_ACID"}


def test_migration_refuses_already_migrated_schema():
    out, _ = migrate_legacy_dataframe(_legacy(), final_assessment_date=date(2026, 12, 25))
    with pytest.raises(ValueError):
        migrate_legacy_dataframe(out, final_assessment_date=date(2026, 12, 25))
