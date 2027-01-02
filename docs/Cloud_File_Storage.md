# Lưu trữ tệp theo User & Chat với Cloudflare R2 và Firebase

Tài liệu hướng dẫn cấu hình người dùng, tải tệp lên **Cloudflare R2**, lưu metadata trong **Firebase Firestore** và cho Agent liệt kê/đọc tệp đa định dạng qua Nhóm A (`list_files`, `read_file`).

## 1. Kiến trúc dữ liệu

- **Cloudflare R2** ([r2.py](../source/storage/r2.py)): Lưu nội dung nhị phân của tệp theo khóa tách biệt:
  `users/{user_id}/chats/{chat_id}/{file_id}/{filename}`
- **Firebase Firestore** ([firebase.py](../source/storage/firebase.py)): Lưu cấu hình người dùng, phiên hội thoại và metadata tệp:
  - `users/{user_id}` → `UserProfile` (`email`, `display_name`, `role`, `max_file_bytes`, `max_files_per_chat`, `allowed_doc_ids`, `settings`)
  - `users/{user_id}/chats/{chat_id}` → `ChatRecord`
  - `users/{user_id}/chats/{chat_id}/files/{file_id}` → `StoredFile` (`filename`, `path`, `r2_key`, `content_type`, `size_bytes`, `sha256`, `created_at`)
- **Tích hợp Tool Nhóm A** ([file_ops.py](../source/tools/file_ops.py), [registry.py](../source/tools/registry.py)):
  - `ToolContext` hỗ trợ song song **Local** (`allowed_root`) và **Cloud** (`file_store` + `user_id` + `chat_id`).
  - Các tham số `user_id`, `chat_id`, `file_store` bị ẩn khỏi JSON schema gửi cho LLM.
  - `read_file` hỗ trợ trích xuất nội dung cho **UTF-8 text/code/CSV/TSV/JSON**, **PDF** (`pymupdf`), **DOCX** (`python-docx`), **XLSX** (`openpyxl`) và trả thông báo metadata an toàn cho ảnh/tệp nhị phân khác.

## 2. Cấu hình môi trường

Cài thư viện cần thiết trong môi trường Python của dự án (`DL_Env`):

```bash
pip install firebase-admin boto3 pymupdf python-docx openpyxl
```

Sao chép [.env.example](../.env.example) sang `.env` (không commit `.env` hay file service account JSON lên Git):

1. **Firebase Console:**
   - Tạo project → bật **Cloud Firestore** (và **Authentication** nếu cần verify ID token).
   - Dùng Application Default Credentials (`gcloud auth application-default login`) kèm `FIREBASE_PROJECT_ID`, hoặc tải Service Account JSON (Project Settings → Service accounts → Generate new private key) lưu ngoài repo và trỏ `FIREBASE_CREDENTIALS_PATH` tới tệp đó.
   - Tệp cấu hình Firebase CLI và Security Rules nằm gọn tại [source/storage/firebase_config/](../source/storage/firebase_config/). Khi sửa [firestore.rules](../source/storage/firebase_config/firestore.rules), deploy bằng:
     ```bash
     cd source/storage/firebase_config && npx -y firebase-tools@latest deploy --only firestore
     ```
2. **Cloudflare R2:**
   - Tạo bucket (ví dụ `jnexus-uploads`) trong **R2 Object Storage**.
   - Tạo **R2 API Token** (quyền Object Read & Write cho bucket đó) và điền `R2_ACCOUNT_ID`, `R2_BUCKET_NAME`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` vào `.env`.

## 3. Cách sử dụng trong Backend

```python
import asyncio
from pathlib import Path

from source.core.agent_loop import PurePythonAgent
from source.storage import FirebaseR2FileStore, FirebaseUserStore


async def handle_upload_and_chat(id_token: str, chat_id: str, file_path: Path, message: str):
    user_store = FirebaseUserStore.from_env()
    file_store = FirebaseR2FileStore.from_env(user_store=user_store)

    # 1. Xác thực user từ Firebase Auth ID token (hoặc truyền user_id đã xác thực ở backend)
    user = await user_store.authenticate_and_sync_user(id_token)

    # 2. Upload tệp lên Cloudflare R2 và lưu metadata vào Firestore theo (user_id, chat_id)
    await file_store.upload_file(
        user.user_id,
        chat_id,
        file_path.name,
        file_path.read_bytes(),
    )

    # 3. Cho Agent liệt kê và đọc tệp đúng phiên (user_id, chat_id)
    agent = PurePythonAgent(file_store=file_store)
    history = []
    return await agent.agent_loop(
        message,
        history,
        allowed_doc_ids=set(user.allowed_doc_ids),
        user_id=user.user_id,
        chat_id=chat_id,
    )
```

### Đồng bộ tệp sang Docker Sandbox khi cần phân tích dữ liệu bảng

Backend có thể tải tệp của phiên `(user_id, chat_id)` từ R2 về thư mục tạm để truyền làm `execution_root` cho `SessionManager` / `ExecutionSession`:

```python
from source.tools.sandbox import ALLOWED_INPUT_SUFFIXES

await file_store.sync_to_directory(
    user.user_id,
    chat_id,
    session_data_dir,
    allowed_suffixes=ALLOWED_INPUT_SUFFIXES,
)
```
