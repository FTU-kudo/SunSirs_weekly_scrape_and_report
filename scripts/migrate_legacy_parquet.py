"""
Migrate the legacy sunsirs_raw.parquet to the corrected schema — ONE TIME.

Usage (from repo root):
    .venv/bin/python scripts/migrate_legacy_parquet.py \
        --final-assessment-date 2026-12-25 --apply-verified-seeds

What it does:
1. Copies the current parquet to a `.bak` backup next to it (git-ignored;
   the pre-migration file also remains recoverable from git history).
2. Applies src/common/migration.py (assessment-date derivation, identity
   resolution, chain-verification flags) — raw price strings are preserved
   verbatim (asserted in the migration function).
3. Only with --apply-verified-seeds: appends the 4 phosphoric-acid rows
   verified live against sunsirs.com on 2026-12-29 (see migration.py).

Idempotent-safe: refuses to run on an already-migrated parquet.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from src.common.migration import migrate_legacy_dataframe

DEFAULT_PARQUET = Path("data/raw/commodities/sunsirs/sunsirs_raw.parquet")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--parquet", type=Path, default=DEFAULT_PARQUET)
    ap.add_argument("--final-assessment-date", type=date.fromisoformat, default=None,
                    help="Verified assessment date for the last stored date "
                         "(e.g. 2026-12-25 for stored 2026-12-24). "
                         "Omit to leave the final row's date unresolved.")
    ap.add_argument("--apply-verified-seeds", action="store_true",
                    help="Append live-verified phosphoric-acid seed rows (2026-12-24/25).")
    ap.add_argument("--backup", type=Path, default=None,
                    help="Backup path (default: <parquet>.legacy.bak next to it).")
    args = ap.parse_args()

    path: Path = args.parquet
    if not path.exists():
        print(f"❌ Không tìm thấy {path}")
        return 1

    legacy = pd.read_parquet(path)
    if "requested_date" in legacy.columns and "product_id" in legacy.columns:
        print("❌ File đã ở schema mới — từ chối migrate chồng. "
              "Khôi phục từ .bak/git history nếu cần chạy lại từ đầu.")
        return 1

    migrated, summary = migrate_legacy_dataframe(
        legacy,
        final_assessment_date=args.final_assessment_date,
        apply_verified_seeds=args.apply_verified_seeds,
    )

    backup = args.backup or path.with_name(path.name + ".legacy.bak")
    if not backup.exists():
        shutil.copy2(path, backup)
        print(f"💾 Backup bản gốc → {backup}")
    else:
        print(f"💾 Backup đã tồn tại, giữ nguyên → {backup}")

    migrated.to_parquet(path, index=False, engine="pyarrow")
    print("✅ Migration xong:")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"   → {path} ({len(migrated)} rows × {len(migrated.columns)} cols)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
