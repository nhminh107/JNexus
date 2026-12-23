def _schema(required, **fields):
    return {"type": "object", "properties": fields, "required": required, "additionalProperties": False}


_SCRIPT = {"type": "string", "minLength": 1, "maxLength": 65536, "pattern": r"^[^\x00]+$"}
_PATH = {"type": "string", "minLength": 1, "maxLength": 1024}
_PROCESS = {
    "timeout_ms": {"type": "integer", "minimum": 1, "maximum": 12000, "default": 5000},
    "working_directory": {**_PATH, "description": "/app (mặc định), /work hoặc thư mục dữ liệu được cấp."},
    "inputs": {"type": "array", "items": _PATH, "maxItems": 128, "uniqueItems": True,
               "description": "Đường dẫn tệp văn bản được phép. Bỏ qua để lấy tất cả, [] để bỏ qua dữ liệu đề."},
    "output_path": {**_PATH, "description": "Chỉ ghi một tệp /work/<tên> hoặc /app/output/<tên> đề yêu cầu. "
                                            "Lệnh phải tự ghi vào đường dẫn này và thoát thành công."},
}

RUNTIME = {
    "bash": ("Chạy Bash với pipefail, có grep, awk, sed, sort, wc. Không mạng. Dữ liệu chỉ đọc trừ output_path.",
             _schema(["command"], command=_SCRIPT, **_PROCESS)),
    "execute_code": ("Chạy Python 3.12 với thư viện chuẩn trong sandbox không mạng. Dùng print để trả kết quả. "
                     "Có thể đọc script ở /work. Chỉ output_path được phép ghi.",
                     _schema(["language", "code"], language={"type": "string", "enum": ["python", "python3"]},
                             code=_SCRIPT, **_PROCESS)),
    "apply_patch": ("Sửa một tệp /work/<tên> hoặc đích /app/output/<tên> được cấp. "
                    "Ví dụ *** Begin Patch\n*** Update File: /work/a.py\n@@\n-old\n+new\n*** End Patch. "
                    "Add File dùng dòng + không có @@. Delete File chỉ ở /work. dry_run để kiểm tra.",
                    _schema(["patch"], patch=_SCRIPT, dry_run={"type": "boolean"})),
}
