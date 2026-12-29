"""
Controlled migration of the legacy raw parquet to the corrected schema.

Legacy facts (verified 2026-12-29 on live SunSirs pages):
* Legacy `date` is the *requested* URL date, which encodes the previous
  trading day. The page's "Current day price" belongs to the *next* trading
  day (its embedded assessment date).
* Legacy Previous/Current price *values* are kept verbatim — nothing is
  recalculated, averaged or invented.
* Legacy rows have no product ID (it was discarded at scrape time), so legacy
  "Phosphoric acid" rows cannot be separated into the two real products.
  They are marked UNRESOLVED and excluded from customer series.

Assessment-date derivation for legacy rows uses the dataset's own trading
calendar: assessment(row) = next stored date after the row's requested date.
This is corroborated per commodity by price chaining (next row's Previous
price should equal this row's Current price); disagreements are flagged in
`date_chain_verified` and counted in the migration summary — values are
never altered because of a chain break.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from src.common.prices import clean_price_value
from src.common.products import (
    RES_AMBIGUOUS_LEGACY,
    RES_LEGACY_EXACT_NAME,
    RES_NOT_REGISTERED,
    UNRESOLVED_PRODUCT_ID,
    resolve_identity,
)

MIGRATED_COLUMNS = [
    "date", "requested_date", "previous_date", "source_date", "date_resolution",
    "Commodity", "Sectors", "Previous day price", "Current day price", "Change",
    "sunsirs_product_id", "product_url", "product_id", "identity_resolution",
    "date_chain_verified",
]

# Verified against live SunSirs on 2026-12-29:
#   assessment 2026-12-24 <- https://sunsirs.com/uk/sdetail-day-2026-1223.html (cols 12-23|12-24)
#   assessment 2026-12-25 <- https://sunsirs.com/uk/sdetail-day-2026-1224.html (cols 12-24|12-25)
#   prodetail-709 history also shows 8150.00 on 2026-12-24/25; prodetail-1367 shows 7650.00.
# (requested_date, assessment, previous_date, sunsirs_id, prev_raw, current_raw)
VERIFIED_PHOSPHORIC_SEEDS = [
    ("2026-12-23", "2026-12-24", "2026-12-23", "709", "8,150.00", "8,150.00"),
    ("2026-12-23", "2026-12-24", "2026-12-23", "1367", "7,650.00", "7,650.00"),
    ("2026-12-24", "2026-12-25", "2026-12-24", "709", "8,150.00", "8,150.00"),
    ("2026-12-24", "2026-12-25", "2026-12-24", "1367", "7,650.00", "7,650.00"),
]


def migrate_legacy_dataframe(
    legacy: pd.DataFrame,
    *,
    final_assessment_date: date | None = None,
    apply_verified_seeds: bool = False,
) -> tuple[pd.DataFrame, dict]:
    """Pure transformation legacy df -> migrated df + summary dict."""
    required = ["date", "Commodity", "Sectors", "Previous day price", "Current day price", "Change"]
    missing = [c for c in required if c not in legacy.columns]
    if missing:
        raise ValueError(f"Legacy parquet thiếu cột {missing}; các cột hiện có: {list(legacy.columns)}")
    if "requested_date" in legacy.columns and "product_id" in legacy.columns:
        raise ValueError("DataFrame đã ở schema mới (có requested_date/product_id) — từ chối migrate chồng.")

    df = legacy.copy()
    df.columns = [str(c).strip() for c in df.columns]
    df["_requested"] = pd.to_datetime(df["date"], errors="coerce")

    unique_dates = sorted(df["_requested"].dropna().unique())
    next_date: dict = {}
    for i, d in enumerate(unique_dates):
        if i + 1 < len(unique_dates):
            next_date[d] = unique_dates[i + 1]
        elif final_assessment_date is not None:
            next_date[d] = pd.Timestamp(final_assessment_date)
        else:
            next_date[d] = pd.NaT

    df["requested_date"] = df["_requested"].dt.strftime("%Y-%m-%d")
    df["_assessment"] = df["_requested"].map(next_date)
    df["date"] = pd.to_datetime(df["_assessment"], errors="coerce").dt.strftime("%Y-%m-%d")
    df.loc[df["_assessment"].isna(), "date"] = ""
    df["previous_date"] = df["requested_date"]
    df["source_date"] = df["date"]
    df["date_resolution"] = df["_assessment"].notna().map(
        lambda ok: "derived_next_trading_day" if ok else "unresolved_final_row"
    )
    df["sunsirs_product_id"] = ""
    df["product_url"] = ""

    # Identity: exact unambiguous name for the 5 non-phosphoric report
    # commodities; phosphoric-acid legacy rows are unresolved by design.
    pids, ress = [], []
    for name in df["Commodity"].astype(object).tolist():
        pid, res = resolve_identity(name, "", legacy=True)
        if not pid:
            pids.append(""); ress.append(RES_NOT_REGISTERED)
        elif pid == UNRESOLVED_PRODUCT_ID:
            pids.append(pid); ress.append(RES_AMBIGUOUS_LEGACY)
        else:
            pids.append(pid); ress.append(RES_LEGACY_EXACT_NAME)
    df["product_id"] = pids
    df["identity_resolution"] = ress

    # Chain verification: next row (same Commodity, by requested date) should
    # have Previous == this row's Current. Diagnostic only — never edits values.
    df["_prev_num"] = [clean_price_value(v) for v in df["Previous day price"].astype(object)]
    df["_cur_num"] = [clean_price_value(v) for v in df["Current day price"].astype(object)]
    df = df.sort_values(["Commodity", "_requested"], kind="stable").reset_index(drop=True)
    shifted_prev = df.groupby("Commodity")["_prev_num"].shift(-1)
    chain_ok = (shifted_prev == df["_cur_num"]) | (shifted_prev.isna() & df["_cur_num"].isna())
    # Last row per commodity has no successor: mark False (unverifiable), counted separately.
    has_successor = df.groupby("Commodity")["_prev_num"].shift(-1).notna() | df.groupby("Commodity")["_cur_num"].shift(-1).notna()
    df["date_chain_verified"] = (chain_ok & has_successor).fillna(False).astype(bool)

    summary = {
        "legacy_rows": int(len(legacy)),
        "unique_stored_dates": int(len(unique_dates)),
        "first_requested_date": str(unique_dates[0].date()) if unique_dates else None,
        "last_requested_date": str(unique_dates[-1].date()) if unique_dates else None,
        "final_assessment_date": final_assessment_date.isoformat() if final_assessment_date else None,
        "unresolved_phosphoric_rows": int((df["product_id"] == UNRESOLVED_PRODUCT_ID).sum()),
        "unresolved_date_rows": int((df["date_resolution"] == "unresolved_final_row").sum()),
        "chain_verified_rows": int(df["date_chain_verified"].sum()),
        "chain_unverified_rows": int((~df["date_chain_verified"]).sum()),
        "seed_rows_added": 0,
    }
    # Per-report-commodity chain stats (diagnostic for the migration report).
    chain_by_commodity = {}
    for name, grp in df.groupby("Commodity"):
        if str(name).lower() in {"urea", "phosphorus yellow", "phosphoric acid",
                                 "hydrochloric acid", "sulfuric acid", "white granulated sugar"}:
            chain_by_commodity[str(name)] = {
                "rows": int(len(grp)),
                "chain_verified": int(grp["date_chain_verified"].sum()),
            }
    summary["chain_by_report_commodity"] = chain_by_commodity

    df = df.sort_values(["date", "Commodity"], kind="stable").reset_index(drop=True)
    out = df[MIGRATED_COLUMNS].copy()

    if apply_verified_seeds:
        seed_rows = []
        for req, assess, prevd, sid, prev_raw, cur_raw in VERIFIED_PHOSPHORIC_SEEDS:
            pid, res = resolve_identity("Phosphoric acid", sid)
            seed_rows.append({
                "date": assess, "requested_date": req, "previous_date": prevd,
                "source_date": assess, "date_resolution": "source_embedded",
                "Commodity": "Phosphoric acid", "Sectors": "Chemical",
                "Previous day price": prev_raw, "Current day price": cur_raw,
                "Change": "0.00%", "sunsirs_product_id": sid,
                "product_url": f"https://sunsirs.com/uk/prodetail-{sid}.html",
                "product_id": pid, "identity_resolution": res,
                "date_chain_verified": True,
            })
        out = pd.concat([out, pd.DataFrame(seed_rows)], ignore_index=True)
        out = out.sort_values(["date", "Commodity", "sunsirs_product_id"], kind="stable").reset_index(drop=True)
        summary["seed_rows_added"] = len(seed_rows)

    # Safety invariant: every legacy (Commodity, Previous, Current) raw value
    # survives verbatim exactly once (plus the explicitly-seeded rows).
    from collections import Counter

    def _tuples(frame: pd.DataFrame) -> Counter:
        return Counter(zip(
            frame["Commodity"].astype(str),
            frame["Previous day price"].astype(str),
            frame["Current day price"].astype(str),
        ))

    expected = _tuples(legacy)
    if apply_verified_seeds:
        for row in seed_rows:
            expected[(row["Commodity"], row["Previous day price"], row["Current day price"])] += 1
    assert _tuples(out) == expected, "Migration làm thay đổi giá gốc — hủy ghi file."
    assert len(out) == len(legacy) + summary["seed_rows_added"]
    return out, summary
