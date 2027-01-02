import asyncio
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Protocol, runtime_checkable
from uuid import uuid4

from dotenv import load_dotenv

from source.storage.extractors import guess_content_type
from source.storage.models import (
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_MAX_FILES_PER_CHAT,
    ChatRecord,
    FileListItem,
    StoredFile,
    UserProfile,
    utc_now_iso,
)
from source.storage.r2 import R2Storage

BLOCKED_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".secret"}


@runtime_checkable
class FileStore(Protocol):
    """Giao diện chung để `file_ops` làm việc với kho lưu trữ theo `(user_id, chat_id)`."""

    async def list_files(
        self,
        user_id: str,
        chat_id: str,
        *,
        subdir: str = "",
        max_entries: int = 100,
    ) -> list[FileListItem]: ...

    async def read_file_bytes(
        self,
        user_id: str,
        chat_id: str,
        path: str,
    ) -> tuple[str, bytes, str | None]: ...


def _validate_id(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} phải là chuỗi.")
    cleaned = value.strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(f"{label} không hợp lệ.")
    return cleaned


def _validate_subdir(subdir: str) -> str:
    cleaned = subdir.strip().replace("\\", "/").strip("/")
    if not cleaned:
        return ""
    if cleaned.startswith("/") or PurePosixPath(subdir.strip()).is_absolute():
        raise PermissionError("Không cho phép đường dẫn tuyệt đối.")
    parts = [part for part in cleaned.split("/") if part]
    for part in parts:
        if part in (".", "..") or part.startswith("."):
            raise PermissionError("Đường dẫn nằm ngoài phạm vi hoặc là thư mục ẩn.")
    return "/".join(parts)


def _validate_upload_path(filename: str, subdir: str = "") -> tuple[str, str]:
    raw_name = filename.strip().replace("\\", "/")
    if not raw_name or "/" in raw_name or raw_name in (".", ".."):
        raise PermissionError("Tên tệp không hợp lệ.")
    if raw_name.startswith(".") or Path(raw_name).suffix.lower() in BLOCKED_SUFFIXES:
        raise PermissionError("Không được phép tải lên tệp ẩn hoặc tệp nhạy cảm.")
    clean_subdir = _validate_subdir(subdir) if subdir else ""
    logical_path = f"{clean_subdir}/{raw_name}" if clean_subdir else raw_name
    return raw_name, logical_path


def _validate_lookup_path(path: str) -> str:
    cleaned = path.strip().replace("\\", "/")
    if not cleaned:
        raise ValueError("Cần đường dẫn hoặc file_id của tệp.")
    if cleaned.startswith("/") or PurePosixPath(cleaned).is_absolute():
        raise PermissionError("Không cho phép đường dẫn tuyệt đối.")
    parts = [part for part in cleaned.split("/") if part]
    if not parts:
        raise ValueError("Cần đường dẫn hoặc file_id của tệp.")
    for part in parts:
        if part in (".", "..") or part.startswith("."):
            raise PermissionError("Không được phép truy cập tệp ẩn hoặc ngoài phạm vi.")
    if Path(parts[-1]).suffix.lower() in BLOCKED_SUFFIXES:
        raise PermissionError("Không được phép truy cập tệp nhạy cảm.")
    return "/".join(parts)


def init_firebase_app(
    *,
    credentials_path: str | Path | None = None,
    credentials_json: str | dict[str, Any] | None = None,
    project_id: str | None = None,
    dotenv_path: str | None = None,
):
    """Khởi tạo hoặc tái sử dụng Firebase Admin app mặc định từ `.env` / biến môi trường."""
    load_dotenv(dotenv_path=dotenv_path)
    try:
        import firebase_admin
        from firebase_admin import credentials
    except ImportError as exc:
        raise RuntimeError(
            "Chưa cài đặt `firebase-admin`. Chạy `pip install firebase-admin` trong môi trường dự án."
        ) from exc

    if firebase_admin._apps:
        return firebase_admin.get_app()

    cred = None
    raw_json = credentials_json or os.environ.get("FIREBASE_CREDENTIALS_JSON")
    raw_path = (
        credentials_path
        or os.environ.get("FIREBASE_CREDENTIALS_PATH")
        or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    )
    if raw_json:
        info = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
        cred = credentials.Certificate(info)
    elif raw_path:
        cred = credentials.Certificate(str(raw_path))
    else:
        cred = credentials.ApplicationDefault()

    options = {}
    resolved_project = project_id or os.environ.get("FIREBASE_PROJECT_ID")
    if resolved_project:
        options["projectId"] = resolved_project
    return firebase_admin.initialize_app(cred, options or None)


def get_firestore_client(**init_kwargs):
    app = init_firebase_app(**init_kwargs)
    from firebase_admin import firestore

    return firestore.client(app=app)


def verify_firebase_token(
    id_token: str,
    *,
    check_revoked: bool = False,
    app: Any | None = None,
) -> dict[str, Any]:
    """Xác thực Firebase Auth ID token và trả thông tin danh tính chuẩn hóa."""
    token = id_token.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        raise PermissionError("Thiếu Firebase ID token.")

    try:
        from firebase_admin import auth
    except ImportError as exc:
        raise RuntimeError("Chưa cài đặt `firebase-admin` để xác thực token.") from exc

    if app is None:
        app = init_firebase_app()
    try:
        decoded = auth.verify_id_token(token, app=app, check_revoked=check_revoked)
    except Exception as exc:
        raise PermissionError("Firebase ID token không hợp lệ hoặc đã hết hạn.") from exc

    uid = decoded.get("uid") or decoded.get("user_id")
    if not uid:
        raise PermissionError("Firebase ID token không chứa `uid`.")
    return {
        "user_id": _validate_id(str(uid), "user_id"),
        "email": decoded.get("email"),
        "display_name": decoded.get("name"),
        "claims": decoded,
    }


class FirebaseUserStore:
    """Quản lý cấu hình người dùng và danh sách hội thoại trong Firestore."""

    def __init__(self, db: Any):
        self._db = db

    @classmethod
    def from_env(cls, **init_kwargs) -> "FirebaseUserStore":
        return cls(get_firestore_client(**init_kwargs))

    def _user_doc(self, user_id: str):
        return self._db.collection("users").document(_validate_id(user_id, "user_id"))

    def _chat_doc(self, user_id: str, chat_id: str):
        return self._user_doc(user_id).collection("chats").document(_validate_id(chat_id, "chat_id"))

    def _get_user_sync(self, user_id: str) -> UserProfile | None:
        snap = self._user_doc(user_id).get()
        if not snap.exists:
            return None
        data = snap.to_dict() or {}
        data.setdefault("user_id", user_id)
        return UserProfile.model_validate(data)

    async def get_user(self, user_id: str) -> UserProfile | None:
        return await asyncio.to_thread(self._get_user_sync, user_id)

    def _upsert_user_sync(
        self,
        user_id: str,
        *,
        email: str | None = None,
        display_name: str | None = None,
        role: str | None = None,
        max_file_bytes: int | None = None,
        max_files_per_chat: int | None = None,
        allowed_doc_ids: list[str] | None = None,
        settings: dict[str, Any] | None = None,
    ) -> UserProfile:
        uid = _validate_id(user_id, "user_id")
        doc_ref = self._user_doc(uid)
        snap = doc_ref.get()
        now = utc_now_iso()
        existing = (snap.to_dict() or {}) if snap.exists else {}
        payload = {
            **existing,
            "user_id": uid,
            "created_at": existing.get("created_at") or now,
            "updated_at": now,
        }
        if email is not None:
            payload["email"] = email
        if display_name is not None:
            payload["display_name"] = display_name
        if role is not None:
            payload["role"] = role
        if max_file_bytes is not None:
            payload["max_file_bytes"] = max_file_bytes
        if max_files_per_chat is not None:
            payload["max_files_per_chat"] = max_files_per_chat
        if allowed_doc_ids is not None:
            payload["allowed_doc_ids"] = list(allowed_doc_ids)
        if settings is not None:
            merged = dict(existing.get("settings") or {})
            merged.update(settings)
            payload["settings"] = merged

        profile = UserProfile.model_validate(payload)
        doc_ref.set(profile.model_dump())
        return profile

    async def upsert_user(
        self,
        user_id: str,
        *,
        email: str | None = None,
        display_name: str | None = None,
        role: str | None = None,
        max_file_bytes: int | None = None,
        max_files_per_chat: int | None = None,
        allowed_doc_ids: list[str] | None = None,
        settings: dict[str, Any] | None = None,
    ) -> UserProfile:
        return await asyncio.to_thread(
            self._upsert_user_sync,
            user_id,
            email=email,
            display_name=display_name,
            role=role,
            max_file_bytes=max_file_bytes,
            max_files_per_chat=max_files_per_chat,
            allowed_doc_ids=allowed_doc_ids,
            settings=settings,
        )

    async def authenticate_and_sync_user(
        self,
        id_token: str,
        *,
        verifier: Callable[[str], dict[str, Any]] | None = None,
    ) -> UserProfile:
        verify_fn = verifier or verify_firebase_token
        identity = await asyncio.to_thread(verify_fn, id_token)
        return await self.upsert_user(
            identity["user_id"],
            email=identity.get("email"),
            display_name=identity.get("display_name"),
        )

    def _ensure_chat_sync(self, user_id: str, chat_id: str, *, title: str = "") -> ChatRecord:
        uid = _validate_id(user_id, "user_id")
        cid = _validate_id(chat_id, "chat_id")
        doc_ref = self._chat_doc(uid, cid)
        snap = doc_ref.get()
        now = utc_now_iso()
        existing = (snap.to_dict() or {}) if snap.exists else {}
        record = ChatRecord.model_validate(
            {
                "chat_id": cid,
                "user_id": uid,
                "title": title or existing.get("title", ""),
                "created_at": existing.get("created_at") or now,
                "updated_at": now,
            }
        )
        doc_ref.set(record.model_dump())
        return record

    async def ensure_chat(self, user_id: str, chat_id: str, *, title: str = "") -> ChatRecord:
        return await asyncio.to_thread(self._ensure_chat_sync, user_id, chat_id, title=title)

    def _get_chat_sync(self, user_id: str, chat_id: str) -> ChatRecord | None:
        snap = self._chat_doc(user_id, chat_id).get()
        if not snap.exists:
            return None
        return ChatRecord.model_validate(snap.to_dict() or {})

    async def get_chat(self, user_id: str, chat_id: str) -> ChatRecord | None:
        return await asyncio.to_thread(self._get_chat_sync, user_id, chat_id)

    def _list_chats_sync(self, user_id: str, *, limit: int = 50) -> list[ChatRecord]:
        docs = self._user_doc(user_id).collection("chats").stream()
        records = [ChatRecord.model_validate(doc.to_dict() or {}) for doc in docs]
        records.sort(key=lambda item: item.updated_at, reverse=True)
        return records[:limit]

    async def list_chats(self, user_id: str, *, limit: int = 50) -> list[ChatRecord]:
        return await asyncio.to_thread(self._list_chats_sync, user_id, limit=limit)


class FirebaseR2FileStore:
    """Lưu file gốc lên Cloudflare R2 và lưu metadata trong Firestore theo `(user_id, chat_id)`."""

    def __init__(
        self,
        db: Any,
        r2: R2Storage,
        *,
        user_store: FirebaseUserStore | None = None,
        default_max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        default_max_files_per_chat: int = DEFAULT_MAX_FILES_PER_CHAT,
    ):
        self._db = db
        self._r2 = r2
        self._user_store = user_store
        self.default_max_file_bytes = default_max_file_bytes
        self.default_max_files_per_chat = default_max_files_per_chat

    @classmethod
    def from_env(
        cls,
        *,
        user_store: FirebaseUserStore | None = None,
        dotenv_path: str | None = None,
        **firebase_kwargs,
    ) -> "FirebaseR2FileStore":
        load_dotenv(dotenv_path=dotenv_path)
        db = get_firestore_client(dotenv_path=dotenv_path, **firebase_kwargs)
        r2 = R2Storage.from_env()
        max_bytes = int(os.environ.get("STORAGE_MAX_FILE_BYTES", DEFAULT_MAX_FILE_BYTES))
        max_files = int(os.environ.get("STORAGE_MAX_FILES_PER_CHAT", DEFAULT_MAX_FILES_PER_CHAT))
        return cls(
            db,
            r2,
            user_store=user_store or FirebaseUserStore(db),
            default_max_file_bytes=max_bytes,
            default_max_files_per_chat=max_files,
        )

    def _files_collection(self, user_id: str, chat_id: str):
        uid = _validate_id(user_id, "user_id")
        cid = _validate_id(chat_id, "chat_id")
        return self._db.collection("users").document(uid).collection("chats").document(cid).collection("files")

    def _limits_for_user(self, user_id: str) -> tuple[int, int]:
        if self._user_store is None:
            return self.default_max_file_bytes, self.default_max_files_per_chat
        profile = self._user_store._get_user_sync(user_id)
        if profile is None:
            return self.default_max_file_bytes, self.default_max_files_per_chat
        return profile.max_file_bytes, profile.max_files_per_chat

    def _all_files_sync(self, user_id: str, chat_id: str) -> list[StoredFile]:
        collection = self._files_collection(user_id, chat_id)
        return [StoredFile.model_validate(doc.to_dict() or {}) for doc in collection.stream()]

    def _upload_file_sync(
        self,
        user_id: str,
        chat_id: str,
        filename: str,
        data: bytes,
        *,
        content_type: str | None = None,
        subdir: str = "",
    ) -> StoredFile:
        uid = _validate_id(user_id, "user_id")
        cid = _validate_id(chat_id, "chat_id")
        safe_name, logical_path = _validate_upload_path(filename, subdir)

        max_bytes, max_files = self._limits_for_user(uid)
        if len(data) > max_bytes:
            raise ValueError(f"Tệp '{safe_name}' vượt quá giới hạn dung lượng ({max_bytes} bytes).")

        existing = self._all_files_sync(uid, cid)
        if len(existing) >= max_files:
            raise ValueError(f"Phiên chat đã đạt giới hạn tối đa {max_files} tệp.")

        file_id = uuid4().hex
        r2_key = f"users/{uid}/chats/{cid}/{file_id}/{safe_name}"
        mime = guess_content_type(safe_name, content_type)
        stored = StoredFile(
            file_id=file_id,
            user_id=uid,
            chat_id=cid,
            filename=safe_name,
            path=logical_path,
            r2_key=r2_key,
            content_type=mime,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )

        self._r2.put_bytes(r2_key, data, content_type=mime)
        try:
            if self._user_store is not None:
                self._user_store._ensure_chat_sync(uid, cid)
            self._files_collection(uid, cid).document(file_id).set(stored.model_dump())
        except Exception:
            self._r2.delete(r2_key)
            raise
        return stored

    async def upload_file(
        self,
        user_id: str,
        chat_id: str,
        filename: str,
        data: bytes,
        *,
        content_type: str | None = None,
        subdir: str = "",
    ) -> StoredFile:
        return await asyncio.to_thread(
            self._upload_file_sync,
            user_id,
            chat_id,
            filename,
            data,
            content_type=content_type,
            subdir=subdir,
        )

    def _list_files_sync(
        self,
        user_id: str,
        chat_id: str,
        *,
        subdir: str = "",
        max_entries: int = 100,
    ) -> list[FileListItem]:
        clean_subdir = _validate_subdir(subdir) if subdir else ""
        prefix = f"{clean_subdir}/" if clean_subdir else ""
        files = self._all_files_sync(user_id, chat_id)

        dirs: set[str] = set()
        direct_files: list[FileListItem] = []
        matched_any = False

        for item in files:
            if prefix:
                if not item.path.startswith(prefix):
                    continue
                remainder = item.path[len(prefix):]
            else:
                remainder = item.path

            matched_any = True
            if "/" in remainder:
                child_dir = remainder.split("/", 1)[0]
                dirs.add(f"{prefix}{child_dir}")
            else:
                direct_files.append(
                    FileListItem(
                        path=item.path,
                        is_dir=False,
                        size_bytes=item.size_bytes,
                        file_id=item.file_id,
                        content_type=item.content_type,
                    )
                )

        if clean_subdir and not matched_any:
            raise FileNotFoundError(f"Thư mục không tồn tại: '{subdir}'.")

        dir_entries = [FileListItem(path=d, is_dir=True) for d in sorted(dirs)]
        direct_files.sort(key=lambda entry: (entry.path, entry.file_id or ""))
        return (dir_entries + direct_files)[:max_entries]

    async def list_files(
        self,
        user_id: str,
        chat_id: str,
        *,
        subdir: str = "",
        max_entries: int = 100,
    ) -> list[FileListItem]:
        return await asyncio.to_thread(
            self._list_files_sync,
            user_id,
            chat_id,
            subdir=subdir,
            max_entries=max_entries,
        )

    def _get_file_meta_sync(self, user_id: str, chat_id: str, path_or_id: str) -> StoredFile:
        uid = _validate_id(user_id, "user_id")
        cid = _validate_id(chat_id, "chat_id")
        target = _validate_lookup_path(path_or_id)

        collection = self._files_collection(uid, cid)
        if "/" not in target:
            direct = collection.document(target).get()
            if direct.exists:
                return StoredFile.model_validate(direct.to_dict() or {})

        matches = [item for item in self._all_files_sync(uid, cid) if item.path == target]
        if not matches:
            raise FileNotFoundError(f"Không tìm thấy tệp: '{path_or_id}'.")
        # Nếu cùng tên tệp được tải lên nhiều lần, lấy bản mới nhất theo `created_at`.
        matches.sort(key=lambda item: item.created_at, reverse=True)
        return matches[0]

    async def get_file_meta(self, user_id: str, chat_id: str, path_or_id: str) -> StoredFile:
        return await asyncio.to_thread(self._get_file_meta_sync, user_id, chat_id, path_or_id)

    def _read_file_bytes_sync(
        self,
        user_id: str,
        chat_id: str,
        path: str,
    ) -> tuple[str, bytes, str | None]:
        meta = self._get_file_meta_sync(user_id, chat_id, path)
        max_bytes, _ = self._limits_for_user(user_id)
        data = self._r2.get_bytes(meta.r2_key, max_bytes=max(max_bytes, meta.size_bytes))
        return meta.path, data, meta.content_type

    async def read_file_bytes(
        self,
        user_id: str,
        chat_id: str,
        path: str,
    ) -> tuple[str, bytes, str | None]:
        return await asyncio.to_thread(self._read_file_bytes_sync, user_id, chat_id, path)

    def _delete_file_sync(self, user_id: str, chat_id: str, path_or_id: str) -> StoredFile:
        meta = self._get_file_meta_sync(user_id, chat_id, path_or_id)
        self._files_collection(user_id, chat_id).document(meta.file_id).delete()
        self._r2.delete(meta.r2_key)
        return meta

    async def delete_file(self, user_id: str, chat_id: str, path_or_id: str) -> StoredFile:
        return await asyncio.to_thread(self._delete_file_sync, user_id, chat_id, path_or_id)

    def _sync_to_directory_sync(
        self,
        user_id: str,
        chat_id: str,
        dest_dir: str | Path,
        *,
        allowed_suffixes: set[str] | None = None,
        max_total_bytes: int = 128 * 1024 * 1024,
    ) -> list[Path]:
        target_dir = Path(dest_dir).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        files = sorted(self._all_files_sync(user_id, chat_id), key=lambda item: item.created_at)
        written: list[Path] = []
        total = 0
        for meta in files:
            if allowed_suffixes is not None and Path(meta.filename).suffix.lower() not in allowed_suffixes:
                continue
            if total + meta.size_bytes > max_total_bytes:
                raise ValueError(f"Tổng dung lượng tệp đồng bộ vượt quá {max_total_bytes} bytes.")
            raw = self._r2.get_bytes(meta.r2_key, max_bytes=max_total_bytes - total)
            total += len(raw)
            out_path = target_dir / Path(meta.filename).name
            out_path.write_bytes(raw)
            written.append(out_path)
        return written

    async def sync_to_directory(
        self,
        user_id: str,
        chat_id: str,
        dest_dir: str | Path,
        *,
        allowed_suffixes: set[str] | None = None,
        max_total_bytes: int = 128 * 1024 * 1024,
    ) -> list[Path]:
        """Tải tệp của phiên `(user_id, chat_id)` từ R2 về thư mục cục bộ (dùng cho sandbox/CSV tools)."""
        return await asyncio.to_thread(
            self._sync_to_directory_sync,
            user_id,
            chat_id,
            dest_dir,
            allowed_suffixes=allowed_suffixes,
            max_total_bytes=max_total_bytes,
        )
