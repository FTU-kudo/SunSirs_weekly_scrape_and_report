"""
Repair the raw parquet after the 2026-12-29 scraper incident.

The Dec-29 manual run's shifted rows (one-row product-ID drift, see
docs/DATA_QUALITY_AUDIT.md) were committed to main by the workflow bot
(commit "Auto update SunSirs 2026-12-29"): assessments 2026-12-14..29,
every row carrying a (wrong) prodetail ID.

Repair, in order:
1. Delete every row with assessment date >= 2026-12-14 that carries a
   sunsirs_product_id — i.e. exactly the rows that run wrote. Legacy rows
   (no ID) underneath survive untouched; for non-report commodities their
   name+price were never replaced (dedup keys differ), so their history is
   intact. Rows the run wrote *without* an ID have self-consistent
   name+price (only the ID drifted), so they are harmless and kept.
2. Re-apply all verified seed records (scripts/apply_verified_seeds_dec2026):
   phosphoric acids Dec 07–29, Phosphorus yellow 12-24 correction, the five
   other report products Dec 14–25, and all seven products Dec 28–29.
   Seeds are appended last and win dedup by product_id.

A `.pre-repair-dec29.bak` backup is written first (git-ignored).
Non-report commodities have no rows for 2026-12-26..29 after repair (only
the corrupt run had written them); the next fixed-parser Sunday run's
lookback re-scrapes that window and refills them correctly.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from scripts.apply_verified_seeds_dec2026 import build_seed_records
from src.commodities.sunsirs_scraper import append_rows_to_parquet

PARQUET = Path("data/raw/commodities/sunsirs/sunsirs_raw.parquet")
BOT_WINDOW_START = "2026-12-14"  # first assessment corrupted by the Dec-29 run


def repair(parquet_path: Path) -> pd.DataFrame:
    df = pd.read_parquet(parquet_path)
    sid = df["sunsirs_product_id"].fillna("").astype(str).str.strip()
    mask = (df["date"].astype(str) >= BOT_WINDOW_START) & (sid != "")
    removed = int(mask.sum())
    print(f"Removing {removed} shifted-ID rows (date >= {BOT_WINDOW_START}, with prodetail ID)")
    df = df[~mask].copy()

    backup = parquet_path.with_name(parquet_path.name + ".pre-repair-dec29.bak")
    if not backup.exists():
        shutil.copy2(parquet_path, backup)
        print(f"Backup → {backup}")
    df.to_parquet(parquet_path, index=False, engine="pyarrow")

    combined = append_rows_to_parquet(build_seed_records(), parquet_path)
    print(f"✅ Repaired → {parquet_path} ({len(combined)} rows, "
          f"range {combined['date'].min()}..{combined['date'].max()})")
    return combined


def main() -> int:
    combined = repair(PARQUET)
    seven = combined[(combined["date"] >= "2026-12-07")
                     & combined["product_id"].isin([
                         "UREA", "PHOSPHORUS_YELLOW", "WET_PROCESS_PHOSPHORIC_ACID",
                         "PHOSPHORIC_ACID", "HYDROCHLORIC_ACID", "SULFURIC_ACID",
                         "WHITE_GRANULATED_SUGAR"])]
    counts = seven.groupby(["date", "product_id"]).size()
    bad = counts[counts > 1]
    print(f"Report-product rows Dec07–29: {len(seven)} "
          f"({seven['date'].nunique()} days); duplicates: {len(bad)}")
    if len(bad):
        print(bad.to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
