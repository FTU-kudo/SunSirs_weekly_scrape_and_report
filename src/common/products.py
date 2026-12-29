"""
Stable product identity registry.

SunSirs displays two *different* products with the same English name
"Phosphoric acid":

* prodetail-709  — 磷酸 (plain phosphoric acid; thermal-process in SunSirs news)
* prodetail-1367 — 磷酸(湿法) (wet-process phosphoric acid)

verified on 2026-12-29 against sunsirs.com daily/detail pages and the Chinese
100ppi pages rawmex/709 (磷酸) and rawmex/1367 (磷酸(湿法)).

Identity resolution priority (best first):
1. Verified SunSirs product ID (prodetail-<id> in the commodity-cell link).
2. Exact display-name match, only when that name maps to exactly one product
   AND is not a known ambiguous display name.
3. Unresolved — preserved verbatim, excluded from customer-facing series.

Never use substring/fuzzy matching to assign identity: "Phosphoric acid" is a
substring of "Wet Process Phosphoric Acid" and vice versa in spirit, which is
how the legacy pipeline merged the two products.

Exception to rule 1: if a registered ID arrives paired with a display name
that belongs to a different product (and is not the shared ambiguous
"phosphoric acid"), the pairing itself is suspect (parser row drift — see
the 2026-12-29 incident in docs/DATA_QUALITY_AUDIT.md) and the row is
demoted to UNRESOLVED rather than trusted.
"""

from __future__ import annotations

from dataclasses import dataclass

# Resolution labels stored in the parquet `identity_resolution` column.
RES_VERIFIED_ID = "verified_id"                    # SunSirs prodetail ID observed
RES_LEGACY_EXACT_NAME = "legacy_exact_name"        # legacy row, exact unambiguous name
RES_AMBIGUOUS_LEGACY = "ambiguous_legacy_name"     # legacy phosphoric-acid row (ID lost)
RES_NOT_REGISTERED = "not_registered"              # commodity outside the report registry
RES_UNRESOLVED = "unresolved"
RES_ID_NAME_MISMATCH = "id_name_mismatch"          # registered ID paired with a foreign display
#                                                  # name (row-misalignment symptom) → UNRESOLVED

UNRESOLVED_PRODUCT_ID = "UNRESOLVED"


@dataclass(frozen=True)
class Product:
    internal_id: str          # stable internal identity, e.g. "UREA"
    display_name: str         # customer-facing Excel column header
    sunsirs_product_id: str   # prodetail-<id> numeric id as string, "" if unverified
    source_names: tuple       # exact display names seen on SunSirs (lower-cased compare)
    vietnamese_name: str = ""


# Report order = Excel/CSV column order (after the Date column).
PRODUCTS: tuple[Product, ...] = (
    Product("UREA", "Urea", "89", ("urea",), "Urê"),
    Product("PHOSPHORUS_YELLOW", "Phosphorus yellow", "708",
            ("phosphorus yellow",), "Phốt pho vàng"),
    Product("WET_PROCESS_PHOSPHORIC_ACID", "Wet Process Phosphoric Acid", "1367",
            ("wet process phosphoric acid", "phosphoric acid (wet process)"),
            "Axit photphoric ướt (wet-process)"),
    Product("PHOSPHORIC_ACID", "Phosphoric Acid", "709",
            ("phosphoric acid",), "Axit photphoric"),
    Product("HYDROCHLORIC_ACID", "Hydrochloric acid", "355",
            ("hydrochloric acid",), "Axit clohidric"),
    Product("SULFURIC_ACID", "Sulfuric acid", "236",
            ("sulfuric acid",), "Axit sunfuric"),
    Product("WHITE_GRANULATED_SUGAR", "White granulated sugar", "564",
            ("white granulated sugar",), "Đường sucrose tinh luyện"),
)

BY_INTERNAL_ID = {p.internal_id: p for p in PRODUCTS}
BY_SUNSIRS_ID = {p.sunsirs_product_id: p for p in PRODUCTS if p.sunsirs_product_id}
REPORT_DISPLAY_NAMES = [p.display_name for p in PRODUCTS]
REPORT_INTERNAL_IDS = [p.internal_id for p in PRODUCTS]

# Display names shared by more than one registered product. On SunSirs the
# daily table shows BOTH phosphoric products as plain "Phosphoric acid", so a
# name-only match for this string is ambiguous and must never be resolved.
AMBIGUOUS_DISPLAY_NAMES = {
    "by_sunsirs_id": {},  # (filled below for clarity in docs/tests)
    "phosphoric acid": ("PHOSPHORIC_ACID", "WET_PROCESS_PHOSPHORIC_ACID"),
}


def _norm(name: object) -> str:
    return " ".join(str(name or "").strip().lower().split())


def resolve_identity(
    display_name: object,
    sunsirs_product_id: object = "",
    *,
    legacy: bool = False,
) -> tuple[str, str]:
    """
    Return (internal_product_id, resolution).

    internal_product_id is "" when the commodity is not one of the registered
    report products (or UNRESOLVED_PRODUCT_ID for ambiguous phosphoric rows).
    """
    sid = str(sunsirs_product_id or "").strip()
    if sid and sid in BY_SUNSIRS_ID:
        product = BY_SUNSIRS_ID[sid]
        name = _norm(display_name)
        # Guard against row misalignment (2026-12-29 incident): a registered
        # ID paired with a display name that belongs to a *different* product
        # (e.g. "Cryolite" + 1367) means the ID drifted onto a neighbour row —
        # trust neither side and mark UNRESOLVED. The shared ambiguous name
        # "phosphoric acid" is consistent with both phosphoric twins, so it
        # never trips this guard.
        if (name and name not in product.source_names
                and name not in AMBIGUOUS_DISPLAY_NAMES):
            return UNRESOLVED_PRODUCT_ID, RES_ID_NAME_MISMATCH
        return product.internal_id, RES_VERIFIED_ID

    name = _norm(display_name)

    # Ambiguous display name: two registered products share it on SunSirs
    # (see AMBIGUOUS_DISPLAY_NAMES). Without a verified product ID the row
    # cannot be assigned to either product.
    if name == "phosphoric acid":
        return UNRESOLVED_PRODUCT_ID, RES_AMBIGUOUS_LEGACY if legacy else RES_UNRESOLVED

    # A product-specific display name (e.g. "Wet Process Phosphoric Acid")
    # is unambiguous — accept it exactly, never as a substring.
    for p in PRODUCTS:
        if name in p.source_names:
            return p.internal_id, RES_LEGACY_EXACT_NAME if legacy else RES_VERIFIED_ID

    return "", RES_NOT_REGISTERED
