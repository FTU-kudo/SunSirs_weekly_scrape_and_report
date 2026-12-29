"""
Shared report-frame builder + pre-email data-quality gate.

Both the scraper's CSV export and the emailed XLSX are built from this single
function, so the CSV and the customer Excel can never silently diverge (the
legacy code duplicated the filtering/pivot logic in two files — which is how
the price-column bug lived in both places).

Identity rules:
* Verified SunSirs product ID (prodetail-<id>) wins.
* Legacy rows (no ID) resolve by exact name only when unambiguous;
  legacy "Phosphoric acid" rows are UNRESOLVED and excluded.
* No averaging: two different prices for the same (date, product) are a fatal
  data-quality error, never silently averaged by pivot_table.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import pandas as pd

from src.common.dates import today_vn
from src.common.prices import (
    PriceColumnError,
    clean_price_series,
    count_invalid_prices,
    select_current_price_column,
    select_previous_price_column,
)
from src.common.products import (
    PRODUCTS,
    REPORT_DISPLAY_NAMES,
    REPORT_INTERNAL_IDS,
    RES_AMBIGUOUS_LEGACY,
    RES_UNRESOLVED,
    RES_VERIFIED_ID,
    UNRESOLVED_PRODUCT_ID,
    resolve_identity,
)

log = logging.getLogger(__name__)


class DataQualityError(RuntimeError):
    """Fatal validation failure — the customer email must NOT be sent."""

    def __init__(self, errors: list[str], warnings: list[str] | None = None):
        self.errors = list(errors)
        self.warnings = list(warnings or [])
        super().__init__(
            "Data-quality gate FAILED:\n" + "\n".join(f"  - {e}" for e in self.errors)
        )


@dataclass
class ReportMeta:
    cutoff: object = None                    # latest verified assessment date (pd.Timestamp/date)
    price_column: str = ""
    previous_price_column: str | None = None
    per_product_latest: dict = field(default_factory=dict)
    per_product_recent_verified: dict = field(default_factory=dict)
    unresolved_rows: int = 0
    unresolved_recent_rows: int = 0
    invalid_price_cells: int = 0
    missing_price_cells: int = 0
    rows_included: int = 0


def detect_name_col(df: pd.DataFrame) -> str | None:
    for kw in ["commodity", "tên hàng", "hàng hóa", "name"]:
        for col in df.columns:
            if kw.lower() in str(col).lower():
                return col
    return None


def _col_values(df: pd.DataFrame, col: str) -> list:
    if col in df.columns:
        return df[col].astype(object).tolist()
    return [""] * len(df)


def _identity_columns(df: pd.DataFrame, name_col: str) -> tuple[pd.Series, pd.Series]:
    """Return (internal_product_id series, resolution series) for every row."""
    names = _col_values(df, name_col)
    sids = _col_values(df, "sunsirs_product_id")
    stored_pids = _col_values(df, "product_id")
    stored_res = _col_values(df, "identity_resolution")

    solved_ids: list[str] = []
    solved_res: list[str] = []
    for name, sid, raw_pid, raw_res in zip(names, sids, stored_pids, stored_res):
        # 1) Observed SunSirs product ID on the row.
        pid, res = resolve_identity(name, sid)
        if res == RES_VERIFIED_ID:
            solved_ids.append(pid); solved_res.append(res); continue

        # 2) Migrated/new rows carry a resolved product_id from scrape time.
        stored_pid = str(raw_pid or "").strip()
        sres = str(raw_res or "").strip()
        if stored_pid and stored_pid != UNRESOLVED_PRODUCT_ID and stored_pid in REPORT_INTERNAL_IDS:
            solved_ids.append(stored_pid)
            solved_res.append(sres or RES_VERIFIED_ID)
            continue
        if stored_pid == UNRESOLVED_PRODUCT_ID or sres in (RES_AMBIGUOUS_LEGACY, RES_UNRESOLVED):
            solved_ids.append(UNRESOLVED_PRODUCT_ID); solved_res.append(RES_AMBIGUOUS_LEGACY); continue

        # 3) Legacy fallback: exact unambiguous name only.
        pid, res = resolve_identity(name, "", legacy=True)
        solved_ids.append(pid); solved_res.append(res)

    return (
        pd.Series(solved_ids, index=df.index, dtype=object),
        pd.Series(solved_res, index=df.index, dtype=object),
    )


def build_report_frame(raw: pd.DataFrame) -> tuple[pd.DataFrame, ReportMeta]:
    """
    Raw parquet DataFrame -> pivoted report frame:
    columns = [date] + REPORT_DISPLAY_NAMES (all 7, always present),
    one row per assessment date, values = verified Current-day prices.

    Raises PriceColumnError / DataQualityError on structural problems.
    """
    meta = ReportMeta()
    df = raw.copy()
    df.columns = [str(c).strip() for c in df.columns]

    name_col = detect_name_col(df)
    if not name_col:
        raise DataQualityError([f"Không nhận diện được cột tên hàng hoá. Các cột: {list(df.columns)}"])

    # Exact current-day price column — the Issue-2 fix. Raises if absent.
    try:
        price_col = select_current_price_column(df.columns)
    except PriceColumnError as e:
        raise DataQualityError([str(e)]) from e
    prev_col = select_previous_price_column(df.columns, required=False)
    meta.price_column = price_col
    meta.previous_price_column = prev_col

    df["_product_id"], df["_identity_resolution"] = _identity_columns(df, name_col)
    df["_price"] = clean_price_series(df[price_col])
    df["_date"] = pd.to_datetime(df["date"], errors="coerce")

    meta.invalid_price_cells = int(count_invalid_prices(df[price_col].astype(object)))

    included = df[df["_product_id"].isin(REPORT_INTERNAL_IDS)].copy()
    unresolved_mask = df["_product_id"] == UNRESOLVED_PRODUCT_ID
    meta.unresolved_rows = int(unresolved_mask.sum())

    included = included.dropna(subset=["_date"])
    meta.missing_price_cells = int(included["_price"].isna().sum())
    included = included[included["_price"].notna()].copy()
    meta.rows_included = int(len(included))

    if meta.unresolved_rows:
        cut = included["_date"].max() if len(included) else None
        if cut is not None and pd.notna(cut):
            recent = df[unresolved_mask].copy()
            recent["_date"] = pd.to_datetime(recent["date"], errors="coerce")
            meta.unresolved_recent_rows = int((recent["_date"] >= cut - pd.Timedelta(days=14)).sum())

    # Duplicate (date, product) handling: identical -> keep one; conflicting
    # -> fatal (never average two products/prices into a fake observation).
    if len(included):
        dup_mask = included.duplicated(subset=["_date", "_product_id"], keep=False)
        if dup_mask.any():
            conflicts: list[str] = []
            for (dt, pid), grp in included[dup_mask].groupby(["_date", "_product_id"]):
                vals = sorted(set(grp["_price"].round(6)))
                if len(vals) > 1:
                    conflicts.append(
                        f"{pid} ngày {pd.Timestamp(dt).date()}: nhiều giá khác nhau {vals} (nghi lẫn sản phẩm)"
                    )
                else:
                    conflicts.append(
                        f"{pid} ngày {pd.Timestamp(dt).date()}: trùng lặp giống hệt (đã khử)"
                    )
            fatal = [c for c in conflicts if "nhiều giá" in c]
            if fatal:
                raise DataQualityError(fatal)
            included = included.drop_duplicates(subset=["_date", "_product_id"], keep="first")

    # Pivot WITHOUT aggregation: uniqueness above guarantees one value per cell.
    label_by_id = {p.internal_id: p.display_name for p in PRODUCTS}
    included["_label"] = included["_product_id"].map(label_by_id)
    if len(included):
        pivoted = included.pivot(index="_date", columns="_label", values="_price")
    else:
        pivoted = pd.DataFrame(dtype=float)
    pivoted = pivoted.sort_index()
    for label in REPORT_DISPLAY_NAMES:
        if label not in pivoted.columns:
            pivoted[label] = pd.NA
    pivoted = pivoted[REPORT_DISPLAY_NAMES].reset_index().rename(columns={"_date": "date"})
    pivoted.columns.name = None
    meta.cutoff = pivoted["date"].max() if len(pivoted) else None

    for p in PRODUCTS:
        sub = included[included["_product_id"] == p.internal_id]
        meta.per_product_latest[p.internal_id] = (
            sub["_date"].max() if len(sub) else None
        )
        if meta.cutoff is not None and len(sub) and pd.notna(meta.cutoff):
            recent_verified = sub[
                (sub["_date"] >= meta.cutoff - pd.Timedelta(days=14))
                & (sub["_identity_resolution"] == RES_VERIFIED_ID)
            ]
            meta.per_product_recent_verified[p.internal_id] = int(len(recent_verified))
        else:
            meta.per_product_recent_verified[p.internal_id] = 0
    return pivoted, meta


def validate_report_frame(
    pivoted: pd.DataFrame,
    meta: ReportMeta,
    *,
    today=None,
    require_verified_recent: bool = True,
) -> list[str]:
    """
    Pre-email gate. Returns warning strings; raises DataQualityError listing
    every fatal error when the frame must not be sent to customers.
    """
    errors: list[str] = []
    warnings: list[str] = []
    today = today or today_vn()

    if meta.cutoff is None or (isinstance(meta.cutoff, float) and pd.isna(meta.cutoff)):
        errors.append("Không có dữ liệu giá hợp lệ nào (cutoff trống).")
        raise DataQualityError(errors, warnings)

    cutoff_date = pd.Timestamp(meta.cutoff).date()
    if cutoff_date > today:
        errors.append(
            f"Ngày dữ liệu mới nhất {cutoff_date} ở tương lai so với hôm nay (VN) {today}."
        )

    if meta.price_column.lower() != "current day price":
        errors.append(f"Cột giá dùng cho báo cáo là '{meta.price_column}', không phải 'Current day price'.")

    for p in PRODUCTS:
        label = p.display_name
        if label not in pivoted.columns:
            errors.append(f"Thiếu cột báo cáo cho {label}.")
            continue
        latest = meta.per_product_latest.get(p.internal_id)
        if latest is None or (not isinstance(latest, pd.Timestamp) and pd.isna(latest)):
            errors.append(f"{label}: không có bản ghi đã xác định danh tính nào.")
            continue
        if (cutoff_date - pd.Timestamp(latest).date()).days > 14:
            errors.append(
                f"{label}: dữ liệu mới nhất {pd.Timestamp(latest).date()} cũ hơn cutoff "
                f"{cutoff_date} quá 14 ngày."
            )
        recent = meta.per_product_recent_verified.get(p.internal_id, 0)
        # Both phosphoric acids can only be recent-verified by product ID
        # (legacy rows are unresolved by design). Other commodities may
        # currently rely on legacy_exact_name until the next scrape.
        needs_verified = p.internal_id in ("PHOSPHORIC_ACID", "WET_PROCESS_PHOSPHORIC_ACID")
        if require_verified_recent and needs_verified and recent == 0:
            errors.append(
                f"{label}: không có bản ghi verified-by-product-ID nào trong 14 ngày gần cutoff; "
                "không gửi báo cáo khi chưa phân biệt được hai loại axit photphoric."
            )

    # Positivity on included cells (missing = NaN is allowed, 0/negative is not data).
    for label in REPORT_DISPLAY_NAMES:
        if label in pivoted.columns:
            vals = pd.to_numeric(pivoted[label], errors="coerce")
            bad = pivoted[vals.notna() & (vals <= 0)]
            if len(bad):
                sample = ", ".join(pd.Timestamp(d).date().isoformat() for d in bad["date"].head(5))
                errors.append(f"{label}: {len(bad)} giá <= 0 (ví dụ ngày {sample}).")

    # Extreme day-over-day jumps are a misalignment symptom (2026-12-29
    # incident: Sugar 5,086.67 → 434,700.00). Warning only — never blocks a
    # legitimate move — but a human must eyeball these before sending.
    if "date" in pivoted.columns:
        ordered = pivoted.sort_values("date")
        for label in REPORT_DISPLAY_NAMES:
            if label not in ordered.columns:
                continue
            vals = pd.to_numeric(ordered[label], errors="coerce")
            prev = vals.shift(1)
            mask = vals.notna() & prev.notna() & (prev > 0) & ((vals / prev > 4) | (vals / prev < 0.25))
            if mask.any():
                dates = pd.to_datetime(ordered.loc[mask, "date"])
                examples = "; ".join(
                    f"{d.date()}: {p:,.2f} → {v:,.2f}"
                    for d, p, v in zip(dates.head(5), prev[mask].head(5), vals[mask].head(5))
                )
                warnings.append(
                    f"{label}: {int(mask.sum())} ngày nhảy giá bất thường "
                    f"(>4× hoặc <0.25× ngày trước) — cần kiểm tra nguồn trước khi gửi ({examples})."
                )

    if meta.unresolved_rows:
        warnings.append(
            f"{meta.unresolved_rows} bản ghi Phosphoric acid cũ không phân định được "
            f"(legacy, ID đã bị loại khi scrape) — đã loại khỏi báo cáo; "
            f"{meta.unresolved_recent_rows} bản ghi trong 14 ngày gần cutoff."
        )
    if meta.invalid_price_cells:
        warnings.append(f"{meta.invalid_price_cells} ô giá gốc không chuyển đổi số được — để trống, không điền 0.")
    if meta.missing_price_cells:
        warnings.append(f"{meta.missing_price_cells} bản ghi đã xác định nhưng thiếu giá ngày hiện tại — để trống.")

    if errors:
        raise DataQualityError(errors, warnings)
    return warnings


def build_validated_report_frame(raw: pd.DataFrame, *, today=None) -> tuple[pd.DataFrame, ReportMeta, list[str]]:
    pivoted, meta = build_report_frame(raw)
    warnings = validate_report_frame(pivoted, meta, today=today)
    for w in warnings:
        log.warning("⚠  Data-quality warning: %s", w)
    return pivoted, meta, warnings
