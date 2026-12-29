"""
Build dashboard/data.json from the raw SunSirs parquet.

Export rules (data-quality first):
* Every non-empty commodity name in the parquet becomes a dashboard series.
  (Regression: the previous external export dropped `Glass` — 536 vs the
  parquet's 537 names. This script asserts completeness against the parquet.)
* Prices = verified *Current day price* by assessment date, strict parsing.
* "Phosphoric acid" legacy rows (product ID was discarded when scraped, so
  the two real products are mixed) are exported as ONE clearly-flagged
  legacy/unresolved series, PLUS the two ID-verified series that exist since
  the fix: prodetail-709 (Phosphoric Acid) and prodetail-1367 (Wet Process
  Phosphoric Acid). Nothing is averaged or reassigned.
* Rows with an empty commodity name are excluded and counted in meta.

Usage: python scripts/build_dashboard_data.py [--parquet P] [--out O]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from src.common.prices import clean_price_series

DEFAULT_PARQUET = Path("data/raw/commodities/sunsirs/sunsirs_raw.parquet")
DEFAULT_OUT = Path("dashboard/data.json")

VERIFIED_709_LABEL = "Phosphoric Acid (verified · SunSirs 709)"
VERIFIED_1367_LABEL = "Wet Process Phosphoric Acid (verified · SunSirs 1367)"
LEGACY_PA_LABEL = "Phosphoric acid (legacy · unresolved)"


def build_dashboard_data(raw: pd.DataFrame) -> dict:
    df = raw.copy()
    df.columns = [str(c).strip() for c in df.columns]
    df["_price"] = clean_price_series(df["Current day price"].astype(object))
    df["_date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["_date", "_price"])
    df["_name"] = df["Commodity"].astype(str).str.strip()

    empty_rows = int((df["_name"] == "").sum())
    df = df[df["_name"] != ""]

    dates = sorted(df["_date"].dt.strftime("%Y-%m-%d").unique())
    date_idx = {d: i for i, d in enumerate(dates)}

    sid = df["sunsirs_product_id"].astype(str).str.strip() if "sunsirs_product_id" in df else pd.Series("", index=df.index)
    pid = df["product_id"].astype(str).str.strip() if "product_id" in df else pd.Series("", index=df.index)

    def entry_key(row_sid: str, row_pid: str, name: str) -> str:
        if row_sid == "709":
            return VERIFIED_709_LABEL
        if row_sid == "1367":
            return VERIFIED_1367_LABEL
        if name == "Phosphoric acid" and row_pid == "UNRESOLVED":
            return LEGACY_PA_LABEL
        return name

    df["_entry"] = [entry_key(s, p, n) for s, p, n in zip(sid, pid, df["_name"])]

    series = []
    for entry, grp in df.groupby("_entry", sort=True):
        # One observation per date (last wins if a re-scrape revised it).
        by_date = grp.sort_values("_date").drop_duplicates(subset=["_date"], keep="last")
        points = [
            [date_idx[d], round(float(p), 2)]
            for d, p in zip(by_date["_date"].dt.strftime("%Y-%m-%d"), by_date["_price"])
        ]
        sector = grp["Sectors"].astype(str).str.strip().mode().iloc[0] if "Sectors" in grp else ""
        first, last = points[0], points[-1]
        series.append({
            "name": entry,
            "sector": sector,
            "points": points,
            "first": dates[first[0]],
            "last": dates[last[0]],
            "last_price": last[1],
            "n": len(points),
        })

    # Sort by display name (ASCII, matching the previous dashboard ordering).
    series.sort(key=lambda s: s["name"])

    # Completeness check against the parquet (the Glass regression guard).
    parquet_names = {n for n in raw["Commodity"].astype(str).str.strip().unique() if n}
    exported_names = {s["name"] for s in series}
    # The plain "Phosphoric acid" name maps to its three split entries.
    covered = set(exported_names)
    if LEGACY_PA_LABEL in exported_names:
        covered.add("Phosphoric acid")
    missing = sorted(parquet_names - covered)

    meta = {
        "source": "sunsirs.com/uk",
        "parquet_rows": int(len(raw)),
        "empty_name_rows_excluded": empty_rows,
        "parquet_distinct_names": len(parquet_names),
        "series_exported": len(series),
        "missing_names": missing,
        "date_min": dates[0] if dates else None,
        "date_max": dates[-1] if dates else None,
        "unresolved_legacy_rows": int((pid == "UNRESOLVED").sum()) if "product_id" in raw else 0,
    }
    if missing:
        raise AssertionError(f"Dashboard export is missing commodities present in parquet: {missing}")
    if "Glass" not in exported_names:
        raise AssertionError("Regression: 'Glass' missing from dashboard export (was 536 vs 537 names).")

    return {"dates": dates, "meta": meta, "series": series}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--parquet", type=Path, default=DEFAULT_PARQUET)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()

    raw = pd.read_parquet(args.parquet)
    data = build_dashboard_data(raw)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")

    m = data["meta"]
    print(f"✅ dashboard data → {args.out} ({args.out.stat().st_size/1e6:.1f} MB)")
    print(f"   series={m['series_exported']} (parquet names={m['parquet_distinct_names']}, "
          f"missing={m['missing_names']}) range={m['date_min']}..{m['date_max']} "
          f"empty-rows-excluded={m['empty_name_rows_excluded']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
