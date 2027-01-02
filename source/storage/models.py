from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_MAX_FILE_BYTES = 25 * 1024 * 1024
DEFAULT_MAX_FILES_PER_CHAT = 50


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class UserProfile(BaseModel):
    """Hồ sơ và cấu hình giới hạn của người dùng lưu trong Firestore (`users/{user_id}`)."""

    model_config = ConfigDict(extra="ignore")

    user_id: str = Field(min_length=1)
    email: str | None = None
    display_name: str | None = None
    role: str = "user"
    max_file_bytes: int = Field(default=DEFAULT_MAX_FILE_BYTES, ge=1)
    max_files_per_chat: int = Field(default=DEFAULT_MAX_FILES_PER_CHAT, ge=1)
    allowed_doc_ids: list[str] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class ChatRecord(BaseModel):
    """Phiên hội thoại thuộc về một user (`users/{user_id}/chats/{chat_id}`)."""

    model_config = ConfigDict(extra="ignore")

    chat_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    title: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class StoredFile(BaseModel):
    """Metadata tệp lưu trong Firestore, trỏ sang đối tượng nhị phân trên Cloudflare R2."""

    model_config = ConfigDict(extra="ignore")

    file_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    chat_id: str = Field(min_length=1)
    filename: str = Field(min_length=1)
    path: str = Field(min_length=1)
    r2_key: str = Field(min_length=1)
    content_type: str = "application/octet-stream"
    size_bytes: int = Field(ge=0)
    sha256: str = Field(min_length=1)
    created_at: str = Field(default_factory=utc_now_iso)


class FileListItem(BaseModel):
    """Mục liệt kê chung cho cả Local (`allowed_root`) và Cloud (`Firebase + R2`)."""

    path: str
    is_dir: bool
    size_bytes: int | None = None
    file_id: str | None = None
    content_type: str | None = None
