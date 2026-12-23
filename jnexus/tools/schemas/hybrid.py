from .runtime import _PATH, _schema


def _number(high, low=0):
    return {"type": "integer", "minimum": low, "maximum": high}


_TEXT = {"type": "string", "minLength": 1, "maxLength": 4096}
_NAMES = {"type": "array", "items": _TEXT, "minItems": 1, "maxItems": 256}
_UPDATES = {
    "type": "array", "minItems": 1, "maxItems": 2000,
    "items": _schema(["cell", "value"], cell={"type": "string", "pattern": "^[A-Z]{1,3}[1-9][0-9]{0,6}$"},
                     value={"type": ["string", "number", "boolean", "null"]}),
}
_URL = {"type": "string", "minLength": 1, "maxLength": 2048}
HYBRID = {
    "web": ("Tương tác HTTP nội bộ. GET url hoặc urls (tối đa 6), đọc HTML, JSON, ảnh hoặc một trang PDF. Dùng cursor cho GET đơn. "
            "POST dùng url, form hoặc json, confirm=true và verify_url để đọc lại. Kiểm tra trạng thái "
            "nghiệp vụ trước và sau, không lặp giao dịch khi chưa rõ kết quả. Phiên được gắn tự động.",
            _schema([], method={"type": "string", "enum": ["GET", "POST"]}, url=_URL,
                    urls={"type": "array", "items": _URL, "minItems": 1, "maxItems": 6, "uniqueItems": True},
                    form={"type": "object", "additionalProperties": {"type": "string"}},
                    json={"type": "object"}, verify_url=_URL, confirm={"type": "boolean"},
                    cursor=_TEXT, page=_number(10000, 1), mode={"type": "string", "enum": ["text", "image"]})),
    "computer": ("Xem màn hình hoặc thao tác một lần và nhận ngay ảnh mới. Dùng tọa độ ảnh gốc. "
                 "Kiểm tra đúng đối tượng trước khi lưu, đối chiếu ảnh sau thao tác. "
                 "scroll dùng dy, drag dùng x,y,x2,y2. Dùng screenshot và wait_ms khi màn hình chậm.",
                 _schema(["action"], action={"type": "string", "enum": [
                     "screenshot", "click", "double_click", "drag", "type", "key", "scroll"]},
                     x=_number(4095), y=_number(4095), x2=_number(4095), y2=_number(4095),
                     dy=_number(10, -10), key=_TEXT, text=_TEXT, wait_ms=_number(2500))),
    "write_sheet": ("Ghi hàng loạt ô XLSX. Dùng source để sửa bản sao workbook hiện có hoặc bỏ source "
                    "để tạo mới. Gửi mọi cập nhật trong một lần. Giá trị là dữ liệu, chuỗi không chạy công thức.",
                    _schema(["output_path", "sheet", "updates"], output_path=_PATH, source=_PATH,
                            sheet=_TEXT, updates=_UPDATES)),
    "file_ops": ("sha256 nguồn, mkdir thư mục đích, copy tệp hoặc extract một member ZIP/TAR/TAR.GZ/GZ. "
                 "read_member đọc văn bản theo cursor, GZ dùng tên bỏ .gz, log.1 bỏ member. Kiểm tra sha256 trước khi ghi.",
                 _schema(["operation"], operation={"type": "string", "enum": ["sha256", "mkdir", "copy", "extract", "read_member"]},
                         source=_PATH, output_path=_PATH, member=_PATH, cursor=_TEXT, sha256={"type": "string", "pattern": "^[a-fA-F0-9]{64}$"})),
    "verify_output": ("Kiểm tra file đã lưu. JSON dùng keys, CSV dùng columns và rows (không tính tiêu đề), "
                      "XLSX dùng sheets hoặc sheet và updates để so ô. SHA-256 cho mọi định dạng.",
                      _schema(["path"], path=_PATH, keys=_NAMES, columns=_NAMES, rows=_number(10000000),
                              delimiter={"type": "string", "enum": [",", ";", "\t"]}, sheets=_NAMES,
                              sheet=_TEXT, updates=_UPDATES, sha256={"type": "string", "pattern": "^[a-fA-F0-9]{64}$"})),
}
