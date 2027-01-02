import asyncio
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from source.storage.extractors import extract_file_text
from source.storage.firebase import BLOCKED_SUFFIXES, FileStore
from source.storage.models import DEFAULT_MAX_FILE_BYTES
from source.tools.registry import default_registry, tool

_BLOCKED_SUFFIXES = BLOCKED_SUFFIXES


class ListFilesInput(BaseModel):
    """Input for listing files."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    subdir: str = Field(
        default="",
        description="Relative subdirectory. Leave empty for the allowed root.",
    )


class FileEntry(BaseModel):
    path: str
    is_dir: bool
    size_bytes: int | None = None
    file_id: str | None = None
    content_type: str | None = None


class ReadFileInput(BaseModel):
    """Input for reading a permitted file."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    path: str = Field(
        ...,
        min_length=1,
        description="Relative file path or file_id from list_files.",
    )
    start_line: int = Field(
        default=1,
        ge=1,
        description="One-based starting line.",
    )
    max_lines: int = Field(
        default=100,
        ge=1,
        le=300,
        description="Maximum number of lines to return.",
    )


class FileContentResult(BaseModel):
    path: str
    start_line: int
    end_line: int
    total_lines: int
    truncated: bool
    content: str
    file_format: str = "text"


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


def _require_cloud_scope(user_id: str | None, chat_id: str | None) -> tuple[str, str]:
    if not isinstance(user_id, str) or not user_id.strip() or not isinstance(chat_id, str) or not chat_id.strip():
        raise PermissionError("Thiếu `user_id` hoặc `chat_id` để truy cập kho tệp của phiên.")
    return user_id.strip(), chat_id.strip()


@tool(
    description="List files and subdirectories in the permitted directory or current chat before reading a file.",
    args_schema=ListFilesInput,
    requires_context=("has_file_access",),
)
async def list_files(
    subdir: str = "",
    *,
    allowed_root: str | Path | None = None,
    file_store: FileStore | None = None,
    user_id: str | None = None,
    chat_id: str | None = None,
    max_entries: int = 100,
) -> list[FileEntry]:
    """Liệt kê tệp trong `file_store` theo `(user_id, chat_id)` hoặc trong `allowed_root` cục bộ."""
    params = ListFilesInput(subdir=subdir)
    if file_store is not None:
        uid, cid = _require_cloud_scope(user_id, chat_id)
        items = await file_store.list_files(uid, cid, subdir=params.subdir, max_entries=max_entries)
        return [
            FileEntry(
                path=item.path,
                is_dir=item.is_dir,
                size_bytes=item.size_bytes,
                file_id=item.file_id,
                content_type=item.content_type,
            )
            for item in items
        ]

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
    description="Read a line range from a permitted file (UTF-8 text, code, CSV/TSV, JSON, PDF, DOCX, XLSX).",
    args_schema=ReadFileInput,
    requires_context=("has_file_access",),
)
async def read_file(
    path: str,
    start_line: int = 1,
    max_lines: int = 100,
    *,
    allowed_root: str | Path | None = None,
    file_store: FileStore | None = None,
    user_id: str | None = None,
    chat_id: str | None = None,
    max_chars: int = 4000,
) -> FileContentResult:
    """Đọc tệp theo khoảng dòng từ kho Cloud `(user_id, chat_id)` hoặc `allowed_root` cục bộ."""
    params = ReadFileInput(path=path, start_line=start_line, max_lines=max_lines)
    if file_store is not None:
        uid, cid = _require_cloud_scope(user_id, chat_id)
        rel_path, raw_bytes, content_type = await file_store.read_file_bytes(uid, cid, params.path)
    else:
        root, target = _resolve_safe_path(allowed_root, params.path)
        if not target.is_file():
            raise FileNotFoundError(f"Không tìm thấy tệp: '{params.path}'.")
        if target.stat().st_size > DEFAULT_MAX_FILE_BYTES:
            raise ValueError(f"Tệp vượt quá giới hạn đọc ({DEFAULT_MAX_FILE_BYTES} bytes).")
        raw_bytes = await asyncio.to_thread(target.read_bytes)
        rel_path = target.relative_to(root).as_posix()
        content_type = None

    text, file_format = await asyncio.to_thread(extract_file_text, rel_path, raw_bytes, content_type)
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
        path=rel_path,
        start_line=params.start_line,
        end_line=end_line,
        total_lines=total_lines,
        truncated=truncated,
        content=content,
        file_format=file_format,
    )


def list_files_tool_spec() -> dict:
    """Trả về mô tả tool `list_files` dạng JSON Schema cho LLM SDK."""
    return default_registry.get_spec("list_files")


def read_file_tool_spec() -> dict:
    """Trả về mô tả tool `read_file` dạng JSON Schema cho LLM SDK."""
    return default_registry.get_spec("read_file")
