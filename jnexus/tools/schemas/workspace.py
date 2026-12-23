from .common import CURSOR, integer, schema


WORKSPACE = {
    "list_dir": ("list", "Liệt kê một cấp theo tên. Dùng /app để xem vùng được cấp.",
                 schema(offset=integer(0, 1_000_000), limit=integer(1, 50))),
    "read_text": ("read", "Đọc UTF-8 từ dòng 1 hoặc tiếp tục bằng cursor.",
                  schema(start_line=integer(1, 10_000_000), line_count=integer(1, 120), cursor=CURSOR)),
    "search_text": ("search", "Tìm chuỗi nguyên văn trong tệp hoặc cây thư mục. Tối đa 20 dòng.",
                    schema(["query"], query={"type": "string", "minLength": 1, "maxLength": 256,
                                             "pattern": r"^[^\r\n\x00]+$"}, cursor=CURSOR)),
    "read_pdf": ("read", "Đọc một trang PDF, số trang từ 1. Dùng image cho trang scan.",
                 schema(["page"], page=integer(1, 10000), mode={"enum": ["text", "image"]}, cursor=CURSOR)),
    "read_sheet": ("read", "Liệt kê sheet hoặc đọc vùng A1 tối đa 200 ô, không tính lại công thức.",
                   schema(sheet={"type": "string", "minLength": 1, "maxLength": 31},
                          range={"type": "string", "pattern": r"^[A-Z]{1,3}[1-9][0-9]{0,6}(:[A-Z]{1,3}[1-9][0-9]{0,6})?$"},
                          cursor=CURSOR)),
    "view_image": ("read", "Xem ảnh PNG/JPEG. crop là [x,y,rộng,cao] theo pixel ảnh gốc.",
                   schema(crop={"type": "array", "minItems": 4, "maxItems": 4,
                                "prefixItems": [integer(0, 32000)] * 2 + [integer(1, 32000)] * 2})),
    "glob": ("list", "Tìm file theo tên (*, ?) hoặc mẫu **/*.pdf. Dùng recursive để duyệt cây con.",
             schema(["pattern"], pattern={"type": "string", "minLength": 1, "maxLength": 256},
                    recursive={"type": "boolean"}, offset=integer(0, 1_000_000), limit=integer(1, 50))),
    "inspect_file": ("read", "Xem metadata PDF, ảnh, bảng, văn bản hoặc danh sách tệp ZIP/TAR.",
                     schema(cursor=CURSOR)),
}


def batch_schema(available: set[str]) -> dict:
    names = [name for name in WORKSPACE if name in available]
    properties = {"tool": {"type": "string", "enum": names}}
    for name in names:
        properties.update(WORKSPACE[name][2]["properties"])
    properties.pop("cursor", None)
    return {
        "type": "object", "required": ["items"], "additionalProperties": False,
        "properties": {"items": {"type": "array", "minItems": 1, "maxItems": 6,
                                 "items": {"type": "object", "required": ["tool", "path"],
                                           "additionalProperties": False, "properties": properties}}},
    }
