"""Issue 1 (identity) + Issue 2 (price column/parsing) unit tests."""
import pytest

from src.common.prices import (
    PriceColumnError,
    clean_price_value,
    select_current_price_column,
)
from src.common.products import RES_ID_NAME_MISMATCH, RES_VERIFIED_ID, resolve_identity


# ── Phosphoric acid identity ────────────────────────────────────────────────
def test_wet_process_identified_by_id():
    pid, res = resolve_identity("Phosphoric acid", "1367")
    assert pid == "WET_PROCESS_PHOSPHORIC_ACID"
    assert res == RES_VERIFIED_ID


def test_plain_phosphoric_identified_by_id():
    pid, res = resolve_identity("Phosphoric acid", "709")
    assert pid == "PHOSPHORIC_ACID"
    assert res == RES_VERIFIED_ID


def test_identical_display_names_do_not_merge():
    wet, _ = resolve_identity("Phosphoric acid", "1367")
    plain, _ = resolve_identity("Phosphoric acid", "709")
    assert wet != plain


def test_ambiguous_display_name_without_id_is_unresolved():
    pid, res = resolve_identity("Phosphoric acid", "")
    assert pid == "UNRESOLVED"
    assert res != "verified_id"


def test_specific_wet_name_resolves_without_id():
    pid, _ = resolve_identity("Wet Process Phosphoric Acid", "")
    assert pid == "WET_PROCESS_PHOSPHORIC_ACID"


def test_urea_by_verified_id():
    pid, res = resolve_identity("Urea", "89")
    assert (pid, res) == ("UREA", "verified_id")


# ── ID↔name mismatch guard (2026-12-29 row-drift incident) ─────────────────
def test_registered_id_with_foreign_name_is_unresolved():
    # Parser drift symptoms from the incident: neighbour's name + wrong ID.
    for name, sid in [("Cryolite", "1367"), ("Caustic soda", "89"),
                      ("Raw silk", "564"), ("Hydrofluoric acid", "355")]:
        pid, res = resolve_identity(name, sid)
        assert pid == "UNRESOLVED", (name, sid)
        assert res == RES_ID_NAME_MISMATCH, (name, sid)


def test_registered_id_with_matching_name_still_verified():
    assert resolve_identity("Urea", "89") == ("UREA", RES_VERIFIED_ID)
    assert resolve_identity("White granulated sugar", "564")[0] == "WHITE_GRANULATED_SUGAR"
    # Shared ambiguous display name is consistent with BOTH phosphoric twins.
    assert resolve_identity("Phosphoric acid", "1367")[0] == "WET_PROCESS_PHOSPHORIC_ACID"
    assert resolve_identity("Wet Process Phosphoric Acid", "1367")[0] == "WET_PROCESS_PHOSPHORIC_ACID"
    # Empty name with a registered ID: nothing contradicts the ID.
    assert resolve_identity("", "708")[0] == "PHOSPHORUS_YELLOW"


# ── Current-day price column selection (the historical Urea bug) ───────────
def test_current_day_price_wins_over_previous():
    cols = ["date", "Commodity", "Sectors", "Previous day price", "Current day price", "Change"]
    assert select_current_price_column(cols) == "Current day price"


def test_no_fallback_to_previous_or_generic_price():
    with pytest.raises(PriceColumnError):
        select_current_price_column(["Previous day price", "Price"])
    with pytest.raises(PriceColumnError):
        select_current_price_column(["Previous day price"])


# ── Price parsing ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("raw,expected", [
    ("1,822.50", 1822.5),
    ("1827.50", 1827.5),
    ("  987.50 ", 987.5),
    ("¥1,200", 1200.0),
    ("$5,086.67", 5086.67),
    ("-12.5", -12.5),
    (1822.5, 1822.5),
])
def test_clean_price_value_ok(raw, expected):
    assert clean_price_value(raw) == expected


@pytest.mark.parametrize("raw", ["", "-", "—", "N/A", None, "abc", "1.2.3", "12a34", "1,2,3.4.5"])
def test_clean_price_value_missing_or_invalid_is_none(raw):
    # Missing/invalid stays missing — never 0, never silently repaired.
    assert clean_price_value(raw) is None
