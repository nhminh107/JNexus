import asyncio
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from source.tools.registry import default_registry, tool

_BLOCKED_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".secret"}


class ListFilesInput(BaseModel):
    """Schema đầu vào để liệt kê tệp trong thư mục được backend cấp phép."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    subdir: str = Field(
        default="",
        description="Thư mục con tương đối cần liệt kê; để trống để xem thư mục gốc được phép.",
    )


class FileEntry(BaseModel):
    path: str
    is_dir: bool
    size_bytes: int | None = None


class ReadFileInput(BaseModel):
    """Schema đầu vào để đọc một phần nội dung tệp văn bản trong phạm vi được phép."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    path: str = Field(
        ...,
        min_length=1,
        description="Đường dẫn tương đối của tệp cần đọc (lấy từ `list_files`).",
    )
    start_line: int = Field(
        default=1,
        ge=1,
        description="Số dòng bắt đầu đọc (tính từ 1).",
    )
    max_lines: int = Field(
        default=100,
        ge=1,
        le=300,
        description="Số dòng tối đa cần trả về.",
    )


class FileContentResult(BaseModel):
    path: str
    start_line: int
    end_line: int
    total_lines: int
    truncated: bool
    content: str


def _is_hidden_or_sensitive(relative_path: Path) -> bool:
    for part in relative_path.parts:
        if part.startswith("."):
            return True
    return relative_path.suffix.lower() in _BLOCKED_SUFFIXES


def _resolve_safe_path(allowed_root: str | Path | None, rel_path: str) -> tuple[Path, Path]:
    if allowed_root is None:
        raise PermissionError("Chưa được cấp quyền truy cập thư mục tệp.")

    root = Path(allowed_root).resolve()
    if not root.is_dir():
        raise FileNotFoundError("Thư mục gốc được cấu hình không tồn tại.")

    cleaned = rel_path.strip()
    if Path(cleaned).is_absolute():
        raise PermissionError("Không cho phép đường dẫn tuyệt đối.")

    target = (root / cleaned).resolve() if cleaned else root
    if not target.is_relative_to(root):
        raise PermissionError("Đường dẫn nằm ngoài thư mục được phép.")

    relative = target.relative_to(root)
    if relative.parts and _is_hidden_or_sensitive(relative):
        raise PermissionError("Không được phép truy cập tệp ẩn hoặc tệp nhạy cảm.")

    return root, target


@tool(
    description=(
        "Liệt kê danh sách tệp và thư mục con trong phạm vi thư mục được cấp phép. "
        "Dùng để tìm tên tệp trước khi gọi `read_file`."
    ),
    args_schema=ListFilesInput,
)
async def list_files(
    subdir: str = "",
    *,
    allowed_root: str | Path | None,
    max_entries: int = 100,
) -> list[FileEntry]:
    """Liệt kê tệp và thư mục con trong `allowed_root` do backend kiểm soát."""
    params = ListFilesInput(subdir=subdir)
    root, target = _resolve_safe_path(allowed_root, params.subdir)
    if not target.is_dir():
        raise FileNotFoundError(f"Thư mục không tồn tại: '{params.subdir}'.")

    entries: list[FileEntry] = []
    for child in sorted(target.iterdir(), key=lambda item: (not item.is_dir(), item.name)):
        resolved_child = child.resolve()
        if not resolved_child.exists() or not resolved_child.is_relative_to(root):
            continue
        relative = resolved_child.relative_to(root)
        if _is_hidden_or_sensitive(relative):
            continue
        is_dir = resolved_child.is_dir()
        entries.append(
            FileEntry(
                path=relative.as_posix(),
                is_dir=is_dir,
                size_bytes=None if is_dir else resolved_child.stat().st_size,
            )
        )
        if len(entries) >= max_entries:
            break

    return entries


@tool(
    description=(
        "Đọc nội dung một tệp văn bản theo khoảng dòng trong thư mục được cấp phép. "
        "Chỉ đọc các tệp nằm trong phạm vi người dùng được phép truy cập."
    ),
    args_schema=ReadFileInput,
)
async def read_file(
    path: str,
    start_line: int = 1,
    max_lines: int = 100,
    *,
    allowed_root: str | Path | None,
    max_chars: int = 4000,
) -> FileContentResult:
    """Đọc tệp văn bản theo khoảng dòng trong phạm vi `allowed_root`, có giới hạn độ dài."""
    params = ReadFileInput(path=path, start_line=start_line, max_lines=max_lines)
    root, target = _resolve_safe_path(allowed_root, params.path)
    if not target.is_file():
        raise FileNotFoundError(f"Không tìm thấy tệp: '{params.path}'.")

    text = await asyncio.to_thread(target.read_text, encoding="utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)

    start_idx = params.start_line - 1
    selected = lines[start_idx : start_idx + params.max_lines]
    content = "\n".join(selected)
    truncated = (start_idx + len(selected)) < total_lines

    if len(content) > max_chars:
        content = content[:max_chars]
        truncated = True

    end_line = params.start_line + len(selected) - 1 if selected else params.start_line - 1
    return FileContentResult(
        path=target.relative_to(root).as_posix(),
        start_line=params.start_line,
        end_line=end_line,
        total_lines=total_lines,
        truncated=truncated,
        content=content,
    )


def list_files_tool_spec() -> dict:
    """Trả về mô tả tool `list_files` dạng JSON Schema cho LLM SDK."""
    return default_registry.get_spec("list_files")


def read_file_tool_spec() -> dict:
    """Trả về mô tả tool `read_file` dạng JSON Schema cho LLM SDK."""
    return default_registry.get_spec("read_file")
