"""
╔══════════════════════════════════════════════════════════════════╗
║   SunSirs – Incremental Scraper  (VS Code / GitHub Actions)      ║
║                                                                  ║
║  Chạy: python src/commodities/sunsirs_scraper.py                 ║
║                                                                  ║
║  Lần đầu  → scrape từ 2018-01-01 đến hôm nay (VN)                ║
║  Lần sau  → scrape ngày mới + recheck LOOKBACK_DAYS ngày gần nhất║
║                                                                  ║
║  Output:                                                         ║
║    data/raw/commodities/sunsirs/sunsirs_raw.parquet              ║
║    data/processed/commodities/selected_commodity_prices.csv      ║
╚══════════════════════════════════════════════════════════════════╝

Corrected data-quality behaviour (see docs/DATA_QUALITY_AUDIT.md):
* Commodity identity comes from the prodetail-<id> link in the daily table
  (two different products both display as "Phosphoric acid" — the ID is the
  only stable identity). The displayed name alone is never fuzzy-matched.
* Record `date` is the assessment date embedded in the page, NOT the date in
  the request URL (the URL encodes the previous trading day on SunSirs).
* Price columns are identified from the actual MM-DD source headers matched
  against the assessment date — never by position and never by "contains
  the word price".
* "Today" is Asia/Ho_Chi_Minh, never the runner's implicit timezone.
"""

# ──────────────────────────────────────────────────────────────────────────────
# Imports
# ──────────────────────────────────────────────────────────────────────────────
import os
import re
import sys
import time
import random
import logging
from datetime import date, timedelta
from pathlib import Path

# Cho phép chạy trực tiếp: python src/commodities/sunsirs_scraper.py
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import requests
from bs4 import BeautifulSoup
import pandas as pd
from tqdm import tqdm  # terminal-style (không dùng tqdm.notebook như Colab)

from src.common.dates import (
    header_is_mmdd,
    parse_assessment_date,
    resolve_mmdd_header,
    scrape_url_dates,
    today_vn,
)
from src.common.prices import PriceColumnError, clean_price_series
from src.common.products import resolve_identity
from src.common.report_data import DataQualityError, build_report_frame, validate_report_frame

# ──────────────────────────────────────────────────────────────────────────────
# Đường dẫn — dùng config/paths.py nếu có, fallback về relative path
# ──────────────────────────────────────────────────────────────────────────────
try:
    from config.paths import RAW_SUNSIRS, PROCESSED_COMMOD
except ImportError:
    # Fallback khi chạy trực tiếp từ thư mục src/
    BASE_DIR      = Path(__file__).resolve().parent.parent.parent
    RAW_SUNSIRS   = BASE_DIR / "data" / "raw"       / "commodities" / "sunsirs"
    PROCESSED_COMMOD = BASE_DIR / "data" / "processed" / "commodities"

# Tạo thư mục nếu chưa tồn tại
RAW_SUNSIRS.mkdir(parents=True, exist_ok=True)
PROCESSED_COMMOD.mkdir(parents=True, exist_ok=True)

# Tên file output
RAW_PARQUET  = RAW_SUNSIRS   / "sunsirs_raw.parquet"          # thay thế .xlsx
SELECTED_CSV = PROCESSED_COMMOD / "selected_commodity_prices.csv"  # thay thế .xlsx

# ──────────────────────────────────────────────────────────────────────────────
# Cấu hình — chỉnh sửa tại đây
# ──────────────────────────────────────────────────────────────────────────────
SERIES_START = date(2018, 1, 1)    # ngày bắt đầu scrape lần đầu

DELAY_MIN    = 1.5     # giây chờ giữa các request (tối thiểu)
DELAY_MAX    = 3.5     # giây chờ giữa các request (tối đa)
MAX_RETRIES  = 3
RETRY_WAIT   = 10      # giây chờ trước khi retry

# Số ngày (theo URL) gần nhất được scrape lại mỗi lần chạy để bắt dữ liệu
# SunSirs công bố/trễ hoặc sửa sau lần chạy đầu. Dedup theo
# (assessment_date, sunsirs_product_id) nên scrape chồng lặp là an toàn.
LOOKBACK_DAYS = int(os.environ.get("SUNSIRS_LOOKBACK_DAYS", "14"))


def get_today() -> date:
    """Hôm nay theo múi giờ báo cáo Asia/Ho_Chi_Minh (không phụ thuộc TZ hệ điều hành)."""
    return today_vn()


# Tương thích ngược: một số code cũ import TODAY. Giá trị tại thời điểm import;
# main() luôn tính lại bằng get_today().
TODAY = get_today()

# Hàng hoá cần lọc vào file selected — identity xem src/common/products.py.
# Giữ dict này để tương thích/tài liệu; logic thật dùng product registry
# (verified prodetail ID), KHÔNG fuzzy-match theo tên hiển thị.
COMMODITIES_WANTED = {
    "Urea"                          : "Urea",
    "Phosphorus yellow"             : "Phosphorus yellow",
    "Wet Process Phosphoric Acid"   : "Wet Process Phosphoric Acid",
    "Phosphoric acid"               : "Phosphoric Acid",
    "Hydrochloric acid"             : "Hydrochloric acid",
    "Sulfuric acid"                 : "Sulfuric acid",
    "White granulated sugar"        : "White granulated sugar",
}

# ──────────────────────────────────────────────────────────────────────────────
# Logging — hiển thị log trong terminal VS Code / GitHub Actions
# ──────────────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# HTTP Session
# ──────────────────────────────────────────────────────────────────────────────
BASE_URL = "https://sunsirs.com/uk/sdetail-day-{yyyy}-{mmdd}.html"

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept"         : "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer"        : "https://sunsirs.com/uk/",
})

_PRODETAIL_RE = re.compile(r"prodetail-(\d+)\.html")


# ──────────────────────────────────────────────────────────────────────────────
# Helper: xây URL theo ngày
# ──────────────────────────────────────────────────────────────────────────────
def build_url(d: date) -> str:
    return BASE_URL.format(yyyy=d.strftime("%Y"), mmdd=d.strftime("%m%d"))


# ──────────────────────────────────────────────────────────────────────────────
# Helper: fetch trang HTML với retry
# ──────────────────────────────────────────────────────────────────────────────
def fetch_page(url: str) -> str | None:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            r = SESSION.get(url, timeout=20)
            if r.status_code == 200:
                return r.text
            if r.status_code == 404:
                return None   # ngày lễ / cuối tuần → không có data
            log.warning("HTTP %s (lần %d): %s", r.status_code, attempt, url)
        except requests.RequestException as e:
            log.warning("Lỗi request (lần %d): %s", attempt, e)
        if attempt < MAX_RETRIES:
            time.sleep(RETRY_WAIT)
    return None


# ──────────────────────────────────────────────────────────────────────────────
# Helper: parse bảng giá từ HTML
# ──────────────────────────────────────────────────────────────────────────────
def _find_price_table(soup: BeautifulSoup):
    tables = soup.find_all("table")
    # Prefer the table whose header row actually mentions Commodity + Change.
    for t in tables:
        head = " ".join(
            c.get_text(" ", strip=True).lower()
            for c in t.find_all(["th", "td"], limit=8)
        )
        if "commodity" in head and "change" in head:
            return t
    return (
        soup.find("table", class_=lambda c: c and "com"   in c.lower())
        or soup.find("table", class_=lambda c: c and "price" in c.lower())
        or (tables[0] if tables else None)
    )


def _identify_price_columns(headers: list[str], assessment: date | None,
                            requested: date) -> tuple[int | None, int | None, date | None, date | None]:
    """
    Identify (prev_idx, current_idx, prev_date, current_date) from headers.

    Supported source shapes:
    * Daily chart: ["Commodity", "Sectors", "12-24", "12-25", "Change"] —
      MM-DD headers resolved against the embedded assessment date.
    * Literal:     [..., "Previous day price", "Current day price", ...].
    Anything else raises PriceColumnError instead of guessing by position.
    """
    norm = [" ".join(h.strip().lower().split()) for h in headers]

    if "current day price" in norm:
        cur_idx = norm.index("current day price")
        prev_idx = norm.index("previous day price") if "previous day price" in norm else None
        return prev_idx, cur_idx, None, assessment

    mmdd_idx = [i for i, h in enumerate(headers) if header_is_mmdd(h)]
    if len(mmdd_idx) >= 2:
        anchor = assessment or requested
        cur_idx = mmdd_idx[-1]
        prev_idx = mmdd_idx[-2]
        cur_date = resolve_mmdd_header(headers[cur_idx], anchor)
        prev_date = resolve_mmdd_header(headers[prev_idx], anchor)
        if prev_date >= cur_date:
            raise PriceColumnError(
                f"Header ngày không nhất quán: previous={headers[prev_idx]} ({prev_date}) "
                f"phải trước current={headers[cur_idx]} ({cur_date})."
            )
        return prev_idx, cur_idx, prev_date, cur_date

    raise PriceColumnError(
        f"Không nhận diện được cột giá ngày trước/hiện tại từ headers {headers}. "
        "Từ chối đoán theo vị trí cột."
    )


def parse_prices(html: str, d: date) -> list[dict]:
    """
    Parse one SunSirs daily page.

    `d` is the *requested* (URL) date. Record dates come from the page itself:
    `date` = assessment date (right-hand column), `previous_date` = left-hand
    column date, `requested_date` = d. If the page embeds no assessment date,
    `date` falls back to `d` and `date_resolution` says so explicitly.
    """
    soup  = BeautifulSoup(html, "lxml")
    table = _find_price_table(soup)
    if not table:
        return []

    # ONE pass over the rows: keep each row's texts together with its HTML
    # element so the prodetail link can never drift onto a neighbouring
    # row's prices. (The previous two-pass version zipped texts with links
    # by position; on the live page — whose header row uses <td>, not <th> —
    # the header leaked into the link list and every product ID shifted by
    # one row: Cryolite→Wet Phosphoric, Raw silk→Sugar, Caustic soda→Urea.
    # See docs/DATA_QUALITY_AUDIT.md, incident 2026-12-29.)
    headers: list[str] | None = None
    parsed_rows: list[tuple[list[str], list, object]] = []
    for row_el in table.find_all("tr"):
        cells = row_el.find_all(["th", "td"], recursive=False)
        if not cells:
            continue
        texts = [c.get_text(strip=True) for c in cells]
        if headers is None:
            if any("commodity" in t.lower() for t in texts):
                headers = texts
            continue  # bỏ hàng tiêu đề trước header thật
        if not any(texts):
            continue
        parsed_rows.append((texts, cells, row_el))
    if headers is None:
        raise PriceColumnError(
            "Không tìm thấy hàng header chứa 'Commodity' trong bảng giá — "
            "từ chối đoán cấu trúc bảng."
        )
    if not parsed_rows:
        return []

    page_text = soup.get_text(" ")
    assessment = parse_assessment_date(page_text)

    # (Trang cuối tuần/ngày lễ không có dòng dữ liệu: parsed_rows rỗng đã
    # return [] ở trên, trước khi nhận diện cột giá.)

    prev_idx, cur_idx, prev_date, cur_date = _identify_price_columns(headers, assessment, d)
    if cur_idx is None:
        raise PriceColumnError(f"Thiếu cột giá ngày hiện tại trong headers {headers}.")

    effective_assessment = cur_date or assessment
    date_resolution = "source_embedded" if effective_assessment else "fallback_requested_date"
    record_date = effective_assessment or d

    name_idx = next((i for i, h in enumerate(headers)
                     if "commodity" in h.lower() or "name" in h.lower()), 0)
    sector_idx = next((i for i, h in enumerate(headers)
                       if "sector" in h.lower()), None)
    change_idx = next((i for i, h in enumerate(headers)
                       if "change" in h.lower()), None)

    records = []
    for row, cells, row_el in parsed_rows:
        row = row[:len(headers)] + [""] * max(0, len(headers) - len(row))

        # Stable identity: prodetail-<id> link inside THIS row — prefer the
        # commodity cell, fall back to any prodetail link in the row. The
        # link and the prices come from the same <tr>, so they cannot drift.
        sid, url = "", ""
        anchors = []
        if name_idx < len(cells):
            anchors = cells[name_idx].find_all("a", href=True)
        anchors += row_el.find_all("a", href=True)
        for a in anchors:
            m = _PRODETAIL_RE.search(a["href"])
            if m:
                sid = m.group(1)
                url = a["href"]
                break
        commodity = row[name_idx] if name_idx < len(row) else ""
        pid, res = resolve_identity(commodity, sid)
        records.append({
            "date": record_date.isoformat(),
            "requested_date": d.isoformat(),
            "previous_date": prev_date.isoformat() if prev_date else "",
            "source_date": effective_assessment.isoformat() if effective_assessment else "",
            "date_resolution": date_resolution,
            "Commodity": commodity,
            "Sectors": row[sector_idx] if sector_idx is not None and sector_idx < len(row) else "",
            "Previous day price": row[prev_idx] if prev_idx is not None and prev_idx < len(row) else "",
            "Current day price": row[cur_idx] if cur_idx < len(row) else "",
            "Change": row[change_idx] if change_idx is not None and change_idx < len(row) else "",
            "sunsirs_product_id": sid,
            "product_url": url,
            "product_id": pid or "",
            "identity_resolution": res if sid or pid else "",
        })

    return records


# ──────────────────────────────────────────────────────────────────────────────
# Helper: tự động nhận diện cột tên hàng hoá
# ──────────────────────────────────────────────────────────────────────────────
def detect_name_col(df: pd.DataFrame) -> str | None:
    for kw in ["commodity", "tên hàng", "hàng hóa", "name"]:
        for col in df.columns:
            if kw.lower() in str(col).lower():
                return col
    return None


# ──────────────────────────────────────────────────────────────────────────────
# Parquet I/O — thay thế hoàn toàn Excel cho raw data
# ──────────────────────────────────────────────────────────────────────────────
def get_last_saved_date(parquet_path: Path) -> date | None:
    """Đọc parquet, trả về ngày assessment gần nhất đã lưu."""
    if not parquet_path.exists():
        return None
    try:
        df = pd.read_parquet(parquet_path, columns=["date"])
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df.dropna(subset=["date"])
        return df["date"].max().date() if not df.empty else None
    except Exception as e:
        log.warning("Không đọc được file hiện tại: %s", e)
        return None


def append_rows_to_parquet(new_records: list[dict], parquet_path: Path) -> pd.DataFrame:
    """
    Merge dữ liệu mới vào parquet hiện có (hoặc tạo mới).

    Dedup theo (assessment date, sunsirs_product_id) khi có ID; hàng hoá cũ
    không có ID dùng (date, tên hàng hoá). Hai sản phẩm cùng tên hiển thị
    ("Phosphoric acid" 709 vs 1367) KHÔNG còn bị gộp làm một.
    """
    new_df = pd.DataFrame(new_records)
    if new_df.empty:
        if parquet_path.exists():
            return pd.read_parquet(parquet_path)
        return new_df
    new_df["date"] = pd.to_datetime(new_df["date"]).dt.date.astype(str)

    if parquet_path.exists():
        existing = pd.read_parquet(parquet_path)
        combined = pd.concat([existing, new_df], ignore_index=True, sort=False)
    else:
        combined = new_df

    def _col_or_empty(col: str) -> pd.Series:
        if col in combined.columns:
            return combined[col].fillna("").astype(str).str.strip()
        return pd.Series([""] * len(combined), index=combined.index)

    sid = _col_or_empty("sunsirs_product_id")
    pid = _col_or_empty("product_id")
    name_col = detect_name_col(combined)
    name_key = combined[name_col].fillna("").astype(str) if name_col else pd.Series([""] * len(combined), index=combined.index)
    # Key priority: resolved product_id (so a new verified row replaces its
    # legacy exact-name row for the same date/product) → SunSirs ID → name.
    # UNRESOLVED legacy phosphoric rows must not collapse across products.
    combined["_dedup_key"] = name_key
    combined.loc[sid != "", "_dedup_key"] = sid[sid != ""]
    usable_pid = pid[(pid != "") & (pid != "UNRESOLVED")]
    combined.loc[usable_pid.index, "_dedup_key"] = usable_pid
    combined = combined.drop_duplicates(subset=["date", "_dedup_key"], keep="last")
    combined = combined.drop(columns=["_dedup_key"])

    combined = combined.sort_values("date").reset_index(drop=True)
    combined.to_parquet(parquet_path, index=False, engine="pyarrow")
    return combined


# ──────────────────────────────────────────────────────────────────────────────
# Migration: chuyển xlsx cũ → parquet (chạy 1 lần nếu đã có xlsx)
# ──────────────────────────────────────────────────────────────────────────────
def migrate_xlsx_to_parquet():
    """
    Nếu đã có file .xlsx từ thời Colab mà chưa có .parquet,
    tự động convert sang parquet.
    """
    if RAW_PARQUET.exists():
        return  # đã migrate rồi, bỏ qua

    xlsx_files = sorted(RAW_SUNSIRS.glob("*.xlsx"))
    if not xlsx_files:
        return

    xlsx_path = xlsx_files[-1]
    log.info("⏳ Tìm thấy file cũ: %s → đang convert sang parquet…", xlsx_path.name)

    try:
        df = pd.read_excel(xlsx_path, dtype=str, engine="openpyxl")
        df.to_parquet(RAW_PARQUET, index=False, engine="pyarrow")
        log.info("✅ Migration xong: %s → sunsirs_raw.parquet (%d rows)",
                 xlsx_path.name, len(df))
    except Exception as e:
        log.warning("❌ Migration thất bại: %s", e)


# ──────────────────────────────────────────────────────────────────────────────
# Build selected commodities → CSV (sep=';')
# ──────────────────────────────────────────────────────────────────────────────
def clean_price(series: pd.Series) -> pd.Series:
    """Chuyển chuỗi giá → số một cách nghiêm ngặt (xem src/common/prices.py)."""
    return clean_price_series(series)


def build_selected_csv(raw_path: Path, out_path: Path):
    """
    Đọc parquet raw → lọc hàng hoá đã xác định danh tính → pivot theo ngày
    (KHÔNG averaging) → lưu CSV (sep=';') cho Google Sheets / Excel.

    Dùng chung builder với báo cáo email (src/common/report_data.py) để CSV
    và XLSX không bao giờ lệch nhau. Nếu gate phát hiện lỗi nghiêm trọng:
    không ghi đè CSV mới, giữ nguyên file cũ và báo lỗi rõ ràng.
    """
    if not raw_path.exists():
        log.warning("⚠  Raw parquet không tồn tại — bỏ qua bước export CSV.")
        return None

    raw = pd.read_parquet(raw_path)
    try:
        pivoted, meta = build_report_frame(raw)
        warnings = validate_report_frame(pivoted, meta)
    except (DataQualityError, PriceColumnError) as e:
        log.error("❌ Không build được CSV (data-quality): %s", e)
        return None
    for w in warnings:
        log.warning("⚠  Data-quality warning: %s", w)

    out = pivoted.copy()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(out_path, sep=";", index=False, encoding="utf-8-sig")

    log.info("✅ CSV đã lưu → %s  (%d ngày × %d hàng hoá)  cutoff=%s",
             out_path.name, len(out), len(out.columns) - 1, meta.cutoff)
    return out


# ──────────────────────────────────────────────────────────────────────────────
# Helper: sinh dãy ngày
# ──────────────────────────────────────────────────────────────────────────────
def date_range(start: date, end: date):
    cur = start
    while cur <= end:
        yield cur
        cur += timedelta(days=1)


# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────
def main():
    today = get_today()
    log.info("=" * 60)
    log.info("⏳ SunSirs Scraper — %s (Asia/Ho_Chi_Minh)", today)
    log.info("=" * 60)
    log.info("   Raw    → %s", RAW_PARQUET)
    log.info("   Output → %s", SELECTED_CSV)

    # Bước 0: migrate xlsx cũ (từ Colab) sang parquet nếu cần
    migrate_xlsx_to_parquet()

    # Bước 1: xác định khoảng URL cần scrape (có lookback để recheck ngày gần)
    last_saved = get_last_saved_date(RAW_PARQUET)
    url_dates = scrape_url_dates(last_saved, today, SERIES_START, LOOKBACK_DAYS)

    if last_saved is None:
        log.info("📂 Chưa có dữ liệu → scrape toàn bộ: %s → %s", SERIES_START, today)
    else:
        log.info("📂 Dữ liệu hiện có đến (assessment): %s", last_saved)
        log.info("   Scrape URL: %s → %s (%d ngày, lookback=%d)",
                 url_dates[0] if url_dates else "-", today, len(url_dates), LOOKBACK_DAYS)

    if not url_dates:
        log.info("✅ Đã up-to-date — không cần scrape thêm.")
        build_selected_csv(RAW_PARQUET, SELECTED_CSV)
        return

    # Bước 2: scrape
    all_new_records  = []
    empty_days       = []
    failed_days      = []

    log.info("\n⏳ Đang scrape %d ngày…\n", len(url_dates))

    for i, d in enumerate(tqdm(url_dates, desc="Fetching", unit="day")):
        url  = build_url(d)
        html = fetch_page(url)

        if html is None:
            failed_days.append(str(d))
        else:
            try:
                records = parse_prices(html, d)
            except PriceColumnError as e:
                # Header lạ/không nhận diện được cột giá: đánh dấu failed để
                # thử lại lần sau — tuyệt đối không đoán cột giá.
                log.error("❌ Lỗi cột giá ngày %s: %s", d, e)
                failed_days.append(str(d))
                records = []
            if records:
                all_new_records.extend(records)
            else:
                empty_days.append(str(d))

        if i < len(url_dates) - 1:
            time.sleep(random.uniform(DELAY_MIN, DELAY_MAX))

    # Bước 3: lưu dữ liệu mới vào parquet
    if all_new_records:
        combined_df = append_rows_to_parquet(all_new_records, RAW_PARQUET)
        log.info("\n✅ Parquet đã cập nhật → %s  (tổng %d rows)",
                 RAW_PARQUET.name, len(combined_df))
    else:
        log.info("\nKhông có dữ liệu mới (có thể toàn cuối tuần / ngày lễ).")

    if empty_days:
        log.info("   Ngày không có data (nghỉ/lễ): %d ngày", len(empty_days))
    if failed_days:
        log.warning("   ⚠  Ngày thất bại: %s", ", ".join(failed_days))
        failed_log = RAW_SUNSIRS / "failed_days.txt"
        failed_log.write_text("\n".join(failed_days), encoding="utf-8")
        log.warning("   Đã lưu danh sách → %s", failed_log.name)

    # Bước 4: build file selected CSV (gate email nằm ở send_report.py —
    # scraper vẫn lưu raw để bảo toàn dữ liệu phục vụ điều tra)
    build_selected_csv(RAW_PARQUET, SELECTED_CSV)

    log.info("=" * 60)
    log.info("🎉 Hoàn tất!")
    log.info("=" * 60)


if __name__ == "__main__":
    main()
