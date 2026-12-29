"""
Apply live-verified December-2026 seed/correction rows to the raw parquet.

Provenance (fetched from sunsirs.com on 2026-12-29):
* Phosphoric acids (prodetail-709 plain / prodetail-1367 wet-process),
  assessments 2026-12-07..2026-12-23, from the daily pages
  sdetail-day-2026-{1204,1207,1208,1209,1210,1211,1214,1215,1216,1217,1221,1223}.html
  (each page's left column = previous trading day, right column = assessment
  day; chains cross-checked between consecutive pages).
  Assessments 2026-12-24/25 were already seeded during migration and are
  re-applied idempotently.
* Phosphorus yellow 2026-12-24 CORRECTION: the archived daily page
  sdetail-day-2026-1223 still shows the pre-revision 28,159.33, but
  prodetail-708 history and the 2026-12-25 daily page's previous column both
  give 28,192.67 for 2026-12-24. The corrected value is applied here.
  Note: a future lookback re-scrape of the 1223 page would re-read the stale
  archived value — SunSirs-side inconsistency, flagged in the verification doc.
* Assessments 2026-12-28/29 for ALL seven report products, from the
  prodetail detail-page histories (89/708/709/1367/355/236/564) fetched
  live on 2026-12-29. Added after the 2026-12-29 parser incident
  (docs/DATA_QUALITY_AUDIT.md) corrupted that day's emailed file; the repo
  dataset itself was unaffected (cutoff stayed 2026-12-25).

Seeds are appended through the scraper's own dedup (product_id key), so
re-running is idempotent. A `.bak` backup is written first (git-ignored).
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from src.commodities.sunsirs_scraper import append_rows_to_parquet
from src.common.products import resolve_identity

PARQUET = Path("data/raw/commodities/sunsirs/sunsirs_raw.parquet")

# (assessment_date, requested/previous trading date, sid, prev_raw, curr_raw)
PHOSPHORIC_SEEDS = [
    ("2026-12-07", "2026-12-04", "709", "8,250.00", "8,250.00"),
    ("2026-12-07", "2026-12-04", "1367", "7,716.67", "7,716.67"),
    ("2026-12-08", "2026-12-07", "709", "8,250.00", "8,237.50"),
    ("2026-12-08", "2026-12-07", "1367", "7,716.67", "7,716.67"),
    ("2026-12-09", "2026-12-08", "709", "8,237.50", "8,237.50"),
    ("2026-12-09", "2026-12-08", "1367", "7,716.67", "7,616.67"),
    ("2026-12-10", "2026-12-09", "709", "8,237.50", "8,237.50"),
    ("2026-12-10", "2026-12-09", "1367", "7,616.67", "7,616.67"),
    ("2026-12-11", "2026-12-10", "709", "8,237.50", "8,237.50"),
    ("2026-12-11", "2026-12-10", "1367", "7,616.67", "7,616.67"),
    ("2026-12-14", "2026-12-11", "709", "8,237.50", "8,237.50"),
    ("2026-12-14", "2026-12-11", "1367", "7,616.67", "7,616.67"),
    ("2026-12-15", "2026-12-14", "709", "8,237.50", "8,237.50"),
    ("2026-12-15", "2026-12-14", "1367", "7,616.67", "7,616.67"),
    ("2026-12-16", "2026-12-15", "709", "8,237.50", "8,237.50"),
    ("2026-12-16", "2026-12-15", "1367", "7,616.67", "7,616.67"),
    ("2026-12-17", "2026-12-16", "709", "8,237.50", "8,212.50"),
    ("2026-12-17", "2026-12-16", "1367", "7,616.67", "7,616.67"),
    ("2026-12-18", "2026-12-17", "709", "8,212.50", "8,212.50"),
    ("2026-12-18", "2026-12-17", "1367", "7,616.67", "7,616.67"),
    ("2026-12-21", "2026-12-18", "709", "8,212.50", "8,187.50"),
    ("2026-12-21", "2026-12-18", "1367", "7,616.67", "7,616.67"),
    ("2026-12-22", "2026-12-21", "709", "8,187.50", "8,187.50"),
    ("2026-12-22", "2026-12-21", "1367", "7,616.67", "7,616.67"),
    ("2026-12-23", "2026-12-22", "709", "8,187.50", "8,150.00"),
    ("2026-12-23", "2026-12-22", "1367", "7,616.67", "7,650.00"),
    ("2026-12-24", "2026-12-23", "709", "8,150.00", "8,150.00"),
    ("2026-12-24", "2026-12-23", "1367", "7,650.00", "7,650.00"),
    ("2026-12-25", "2026-12-24", "709", "8,150.00", "8,150.00"),
    ("2026-12-25", "2026-12-24", "1367", "7,650.00", "7,650.00"),
]

# (assessment, requested/previous, commodity, sid, prev, curr)
CORRECTIONS = [
    ("2026-12-24", "2026-12-23", "Phosphorus yellow", "708", "28,159.33", "28,192.67"),
]

# Live-verified from prodetail histories on 2026-12-29 (detail pages list
# every calendar day; the Friday→Monday pairs below use the previous
# *trading* day as requested/previous, matching daily-page semantics).
# (assessment, requested/previous, commodity, sid, prev, curr)
VERIFIED_ROWS_DEC28_29 = [
    ("2026-12-28", "2026-12-25", "Urea", "89", "1,827.50", "1,820.00"),
    ("2026-12-29", "2026-12-28", "Urea", "89", "1,820.00", "1,820.00"),
    ("2026-12-28", "2026-12-25", "Phosphorus yellow", "708", "28,192.67", "28,192.67"),
    ("2026-12-29", "2026-12-28", "Phosphorus yellow", "708", "28,192.67", "28,192.67"),
    ("2026-12-28", "2026-12-25", "Phosphoric acid", "709", "8,150.00", "8,150.00"),
    ("2026-12-29", "2026-12-28", "Phosphoric acid", "709", "8,150.00", "8,150.00"),
    ("2026-12-28", "2026-12-25", "Phosphoric acid", "1367", "7,650.00", "7,650.00"),
    ("2026-12-29", "2026-12-28", "Phosphoric acid", "1367", "7,650.00", "7,650.00"),
    ("2026-12-28", "2026-12-25", "Hydrochloric acid", "355", "175.71", "175.71"),
    ("2026-12-29", "2026-12-28", "Hydrochloric acid", "355", "175.71", "175.71"),
    ("2026-12-28", "2026-12-25", "Sulfuric acid", "236", "987.50", "962.50"),
    ("2026-12-29", "2026-12-28", "Sulfuric acid", "236", "962.50", "962.50"),
    ("2026-12-28", "2026-12-25", "White granulated sugar", "564", "5,056.67", "5,063.33"),
    ("2026-12-29", "2026-12-28", "White granulated sugar", "564", "5,063.33", "5,060.00"),
]


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def _change(prev: str, curr: str) -> str:
    p, c = _num(prev), _num(curr)
    return f"{(c / p - 1) * 100:.2f}%" if p else ""


def build_seed_records() -> list[dict]:
    records = []
    for assess, req, sid, prev, curr in PHOSPHORIC_SEEDS:
        pid, res = resolve_identity("Phosphoric acid", sid)
        records.append({
            "date": assess, "requested_date": req, "previous_date": req,
            "source_date": assess, "date_resolution": "source_embedded",
            "Commodity": "Phosphoric acid", "Sectors": "Chemical",
            "Previous day price": prev, "Current day price": curr,
            "Change": _change(prev, curr), "sunsirs_product_id": sid,
            "product_url": f"https://sunsirs.com/uk/prodetail-{sid}.html",
            "product_id": pid, "identity_resolution": res,
            "date_chain_verified": True,
        })
    for assess, req, name, sid, prev, curr in CORRECTIONS + VERIFIED_ROWS_DEC28_29:
        pid, res = resolve_identity(name, sid)
        records.append({
            "date": assess, "requested_date": req, "previous_date": req,
            "source_date": assess, "date_resolution": "source_embedded_correction",
            "Commodity": name, "Sectors": "Chemical",
            "Previous day price": prev, "Current day price": curr,
            "Change": _change(prev, curr), "sunsirs_product_id": sid,
            "product_url": f"https://sunsirs.com/uk/prodetail-{sid}.html",
            "product_id": pid, "identity_resolution": res,
            "date_chain_verified": True,
        })
    return records


def apply_seeds(parquet_path: Path) -> pd.DataFrame:
    backup = parquet_path.with_name(parquet_path.name + ".pre-seed-dec2026.bak")
    if parquet_path.exists() and not backup.exists():
        shutil.copy2(parquet_path, backup)
    return append_rows_to_parquet(build_seed_records(), parquet_path)


def main() -> int:
    combined = apply_seeds(PARQUET)
    seeded = combined[combined["sunsirs_product_id"].astype(str).isin(["709", "1367"])]
    print(f"✅ Seeds applied → {PARQUET} ({len(combined)} rows)")
    print(f"   verified phosphoric rows: {len(seeded)} "
          f"({seeded['date'].min()} .. {seeded['date'].max()})")
    u = combined[(combined.Commodity == "Urea")
                 & (combined.date.isin(["2026-12-28", "2026-12-29"]))]
    print(f"   Urea 12-28/29: {u.sort_values('date')['Current day price'].tolist()}")
    p = combined[(combined.Commodity == "Phosphorus yellow") & (combined.date == "2026-12-24")]
    print(f"   Phosphorus yellow 2026-12-24: {p['Current day price'].tolist()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
