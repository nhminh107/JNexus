from io import BytesIO
import mimetypes
from pathlib import Path

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tiff"}
_BINARY_SUFFIXES = {
    ".parquet", ".zip", ".gz", ".tar", ".7z", ".rar", ".pdf", ".docx", ".xlsx", ".xls",
    ".pptx", ".mp3", ".mp4", ".wav", ".avi", ".mov", ".exe", ".bin", ".sqlite", ".db",
}
_MAX_EXCEL_SHEETS = 10
_MAX_EXCEL_ROWS_PER_SHEET = 500


def guess_content_type(filename: str, content_type: str | None = None) -> str:
    if content_type and content_type.strip():
        return content_type.strip()
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _extract_pdf(data: bytes) -> str:
    try:
        import pymupdf
    except ImportError as exc:
        raise ValueError("Chưa cài đặt `pymupdf` để đọc tệp PDF.") from exc

    parts: list[str] = []
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for index, page in enumerate(doc, start=1):
            text = (page.get_text("text") or "").strip()
            parts.append(f"[Trang {index}]\n{text}" if text else f"[Trang {index}] (trống)")
    return "\n\n".join(parts)


def _extract_docx(data: bytes) -> str:
    try:
        import docx
    except ImportError as exc:
        raise ValueError("Chưa cài đặt `python-docx` để đọc tệp DOCX.") from exc

    document = docx.Document(BytesIO(data))
    lines: list[str] = []
    for paragraph in document.paragraphs:
        text = paragraph.text.strip()
        if text:
            lines.append(text)
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            if any(cells):
                lines.append(" | ".join(cells))
    return "\n".join(lines)


def _extract_xlsx(data: bytes) -> str:
    try:
        import openpyxl
    except ImportError as exc:
        raise ValueError("Chưa cài đặt `openpyxl` để đọc tệp XLSX.") from exc

    workbook = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=True)
    try:
        sections: list[str] = []
        for sheet_name in workbook.sheetnames[:_MAX_EXCEL_SHEETS]:
            sheet = workbook[sheet_name]
            rows_out = [f"[Sheet: {sheet_name}]"]
            for row_idx, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                if row_idx > _MAX_EXCEL_ROWS_PER_SHEET:
                    rows_out.append("... (đã cắt bớt do quá giới hạn dòng xem trước)")
                    break
                if not any(cell is not None for cell in row):
                    continue
                rows_out.append("\t".join("" if cell is None else str(cell) for cell in row))
            sections.append("\n".join(rows_out))
        return "\n\n".join(sections)
    finally:
        workbook.close()


def _binary_notice(filename: str, size_bytes: int, content_type: str, kind: str) -> str:
    return (
        f"[Tệp {kind}: {filename} | content_type={content_type} | size_bytes={size_bytes}]\n"
        "Không phải văn bản thuần. Hãy dùng công cụ phân tích chuyên dụng hoặc `run_python` để xử lý tệp này."
    )


def extract_file_text(
    filename: str,
    data: bytes,
    content_type: str | None = None,
) -> tuple[str, str]:
    """Trích xuất nội dung dạng văn bản từ tệp theo định dạng, trả `(text, file_format)`."""
    suffix = Path(filename).suffix.lower()
    mime = guess_content_type(filename, content_type)

    if suffix == ".pdf" or mime == "application/pdf":
        return _extract_pdf(data), "pdf"

    if suffix == ".docx" or mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return _extract_docx(data), "docx"

    if suffix == ".xlsx" or mime == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        return _extract_xlsx(data), "xlsx"

    if suffix in _IMAGE_SUFFIXES or (mime.startswith("image/") and suffix != ".svg"):
        return _binary_notice(filename, len(data), mime, "hình ảnh"), "image"

    if suffix in _BINARY_SUFFIXES or b"\x00" in data[:4096]:
        return _binary_notice(filename, len(data), mime, "nhị phân"), "binary"

    return data.decode("utf-8", errors="replace"), "text"
