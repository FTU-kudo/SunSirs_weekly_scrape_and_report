"""
Gửi báo cáo giá hàng hoá SunSirs qua Gmail mỗi Chủ Nhật 20:00 (VN).

Chạy tự động qua GitHub Actions (sunsirs_weekly.yml: cron 13:00 UTC Chủ Nhật
= 20:00 Asia/Ho_Chi_Minh, hoặc chạy tay bằng workflow_dispatch).
Yêu cầu 3 GitHub Secrets:
    GMAIL_USER          → địa chỉ Gmail gửi đi
    GMAIL_APP_PASSWORD  → App Password (16 ký tự, không phải mật khẩu Gmail)
    RECIPIENT_EMAILS    → danh sách người nhận, cách nhau bởi dấu phẩy
                          VD: "a@gmail.com,b@gmail.com.vn,c@gmail.com.vn"

Data-quality gate: báo cáo chỉ được gửi khi dữ liệu vượt qua kiểm tra tại
src/common/report_data.py (đúng cột Current day price, hai loại axit
photphoric được phân biệt bằng SunSirs product ID, cutoff = ngày dữ liệu
nguồn mới nhất đã xác minh). Gate thất bại → dừng, KHÔNG gửi email.
"""

import os
import sys
import smtplib
import logging
from io import BytesIO
from pathlib import Path
from email import encoders
from email.mime.base import MIMEBase
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

# Cho phép chạy trực tiếp: python -u src/reports/send_report.py
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import pandas as pd

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from src.common.dates import now_vn
from src.common.prices import clean_price_series
from src.common.products import PRODUCTS, REPORT_DISPLAY_NAMES
from src.common.report_data import (
    build_validated_report_frame,
    detect_name_col,
)

# ──────────────────────────────────────────────────────────────────────────────
# Logging
# ──────────────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# Đường dẫn
# ──────────────────────────────────────────────────────────────────────────────
BASE_DIR    = Path(__file__).resolve().parent.parent.parent
RAW_PARQUET = BASE_DIR / "data" / "raw" / "commodities" / "sunsirs" / "sunsirs_raw.parquet"

# Hàng hoá xuất báo cáo — đồng bộ với src/common/products.py (registry).
# Hai axit photphoric là hai sản phẩm khác nhau, xác định bằng SunSirs
# prodetail ID (709 = Phosphoric Acid, 1367 = Wet Process Phosphoric Acid),
# không bao giờ gộp/trung bình chung.
COMMODITIES_WANTED = {p.internal_id: p.display_name for p in PRODUCTS}
# Tên hiển thị theo thứ tự cột báo cáo:
REPORT_LABELS = REPORT_DISPLAY_NAMES


def clean_price(series: pd.Series) -> pd.Series:
    return clean_price_series(series)


# detect_name_col re-exported from report_data for backward compatibility.


# ──────────────────────────────────────────────────────────────────────────────
# Đọc parquet → pivot (không averaging) → validate → build XLSX trong bộ nhớ
# ──────────────────────────────────────────────────────────────────────────────
def build_report(raw_path: Path | None = None):
    """
    Trả về (xlsx_bytes, pivoted_frame, meta, warnings).

    Ném DataQualityError nếu gate thất bại — caller không được gửi email
    trong trường hợp này. Subject/filename phải dùng meta.cutoff (ngày dữ
    liệu nguồn mới nhất đã xác minh), không dùng "hôm nay".
    """
    raw = pd.read_parquet(raw_path or RAW_PARQUET)
    pivoted, meta, warnings = build_validated_report_frame(raw)

    n_rows = len(pivoted)
    headers = ["Date"] + REPORT_LABELS
    cutoff_date = pd.Timestamp(meta.cutoff).date()

    # ── Build XLSX ──────────────────────────────────────────────────────────
    wb = Workbook()
    ws = wb.active
    ws.title = "Commodity Prices"

    HDR_FILL = PatternFill("solid", fgColor="1F4E79")
    ALT_FILL = PatternFill("solid", fgColor="EBF3FB")
    HDR_FONT = Font(name="Arial", bold=True, color="FFFFFF", size=10)
    DAT_FONT = Font(name="Arial", size=10)
    DTE_FONT = Font(name="Arial", size=10, bold=True)
    THIN     = Side(style="thin", color="BDD7EE")
    BDR      = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

    for col_idx, header in enumerate(headers, 1):
        c = ws.cell(row=1, column=col_idx, value=header)
        c.fill      = HDR_FILL
        c.font      = HDR_FONT
        c.border    = BDR
        c.alignment = Alignment(horizontal="center", vertical="center")

    for row_idx, row_data in enumerate(pivoted.itertuples(index=False), 2):
        fill = ALT_FILL if row_idx % 2 == 0 else PatternFill()
        for col_idx, value in enumerate(row_data, 1):
            c        = ws.cell(row=row_idx, column=col_idx)
            c.border = BDR
            c.fill   = fill
            if col_idx == 1:
                c.value         = value.strftime("%Y-%m-%d") if hasattr(value, "strftime") else str(value)
                c.font          = DTE_FONT
                c.alignment     = Alignment(horizontal="center")
            else:
                c.value         = round(float(value), 2) if pd.notna(value) else None
                c.font          = DAT_FONT
                c.alignment     = Alignment(horizontal="right")
                c.number_format = "#,##0.00"

    ws_info = wb.create_sheet("Info")
    generated_vn = now_vn()
    meta_rows = [
        ("Source", "sunsirs.com"),
        ("Report cutoff (latest verified source date)", cutoff_date.isoformat()),
        ("Generated (Asia/Ho_Chi_Minh)", generated_vn.strftime("%Y-%m-%d %H:%M:%S %Z")),
        ("Price basis", "Current day price (verified column, by product ID)"),
        ("Commodities", ", ".join(REPORT_LABELS)),
        ("Rows (trading days)", str(n_rows)),
        ("Unresolved legacy records excluded", str(meta.unresolved_rows)),
        ("Generated by", "FTU-Kudo – GitHub Actions"),
    ]
    for r, (k, v) in enumerate(meta_rows, 1):
        ws_info.cell(r, 1, k).font = Font(name="Arial", bold=True, size=10)
        ws_info.cell(r, 2, v).font = Font(name="Arial", size=10)
    ws_info.column_dimensions["A"].width = 42
    ws_info.column_dimensions["B"].width = 60

    ws.column_dimensions["A"].width = 14
    for col_idx in range(2, len(headers) + 1):
        ltr = get_column_letter(col_idx)
        ws.column_dimensions[ltr].width = max(
            len(str(ws.cell(row=1, column=col_idx).value or "")) + 4, 18
        )
    ws.freeze_panes   = "B2"
    ws.row_dimensions[1].height = 24

    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    log.info("✅ XLSX built: %d ngày × %d hàng hoá (cutoff=%s)",
             n_rows, len(REPORT_LABELS), cutoff_date)
    return buffer.read(), pivoted, meta, warnings


def build_xlsx_bytes(raw_path: Path | None = None) -> bytes:
    """Backward-compatible wrapper: chỉ trả bytes (vẫn chạy full gate)."""
    xlsx_bytes, _frame, _meta, _warnings = build_report(raw_path)
    return xlsx_bytes


# ──────────────────────────────────────────────────────────────────────────────
# Nội dung email (thuần dữ liệu — không đọc env, không kết nối mạng)
# ──────────────────────────────────────────────────────────────────────────────
def build_email_content(meta, generated_vn=None):
    """
    Trả về (subject, body, filename) cho email báo cáo tuần.

    Hàm thuần theo meta đã qua gate: không đọc biến môi trường, không chạm
    mạng. send_email() dùng nguyên văn; harness test trên GitHub
    (scripts/github_test_run.py) dùng hàm này để render bản xem trước
    (preview) mà không bao giờ gọi bước gửi.
    """
    generated_vn = generated_vn or now_vn()
    cutoff_date = pd.Timestamp(meta.cutoff).date()
    filename = f"SunSirs_Commodity_Prices_{cutoff_date.strftime('%Y-%m-%d')}.xlsx"
    subject = (
        f"[YSVN] Báo cáo giá hàng hoá SunSirs – dữ liệu đến {cutoff_date.strftime('%d/%m/%Y')}"
    )
    commodity_lines = "\n".join(
        f"  • {p.display_name} ({p.vietnamese_name})" for p in PRODUCTS
    )
    body = f"""Kính gửi Quý khách hàng,

Đính kèm là báo cáo cập nhật giá hàng hoá từ SunSirs với dữ liệu đến ngày {cutoff_date.strftime('%d/%m/%Y')} (ngày công bố nguồn mới nhất đã xác minh).

Danh sách hàng hoá:
{commodity_lines}

Lưu ý: "Wet Process Phosphoric Acid" (axit photphoric ướt) và "Phosphoric Acid" là hai sản phẩm khác nhau, được báo cáo ở hai cột riêng biệt.

Nguồn dữ liệu : sunsirs.com
Báo cáo được tạo lúc: {generated_vn.strftime('%d/%m/%Y %H:%M')} (giờ Việt Nam)
Tần suất cập nhật: Hàng tuần (Chủ Nhật 20:00)

Trân trọng,
FTU-Kudo.

""".strip()
    return subject, body, filename


# ──────────────────────────────────────────────────────────────────────────────
# Gửi email
# ──────────────────────────────────────────────────────────────────────────────
def send_email(smtp_factory=None):
    """
    Build + validate TRƯỚC mọi kết nối SMTP. Nếu gate thất bại:
    DataQualityError được raise và không email nào được gửi.
    `smtp_factory` chỉ phục vụ test (mock SMTP).
    """
    log.info("⏳ Đang build + validate báo cáo (data-quality gate)…")
    xlsx_bytes, _frame, meta, _warnings = build_report()  # raise nếu gate fail
    cutoff_date = pd.Timestamp(meta.cutoff).date()
    generated_vn = now_vn()

    gmail_user     = os.environ["GMAIL_USER"]
    gmail_password = os.environ["GMAIL_APP_PASSWORD"]
    recipients     = [r.strip() for r in os.environ["RECIPIENT_EMAILS"].split(",") if r.strip()]

    # Nội dung thuần dữ liệu (dùng chung với email preview của test harness):
    subject, body, filename = build_email_content(meta, generated_vn)

    msg              = MIMEMultipart()
    msg["From"]      = gmail_user
    msg["To"]        = gmail_user          # ← hiện tên người gửi, không lộ ai khác
    msg["Subject"]   = subject
    # Lưu ý: recipients thật sự nằm trong BCC khi gửi (smtp.sendmail bên dưới)

    msg.attach(MIMEText(body, "plain", "utf-8"))

    attachment = MIMEBase(
        "application",
        "vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    attachment.set_payload(xlsx_bytes)
    encoders.encode_base64(attachment)
    attachment.add_header(
        "Content-Disposition", "attachment", filename=filename
    )
    msg.attach(attachment)

    log.info("⏳ Đang gửi email tới %d người nhận…", len(recipients))
    factory = smtp_factory or smtplib.SMTP_SSL
    with factory("smtp.gmail.com", 465) as smtp:
        smtp.login(gmail_user, gmail_password)
        smtp.sendmail(gmail_user, recipients, msg.as_string())

    log.info("✅ Email đã gửi thành công!")
    log.info("   File đính kèm  : %s", filename)
    log.info("   Cutoff dữ liệu : %s", cutoff_date)


# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    send_email()
