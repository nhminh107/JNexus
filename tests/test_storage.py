from io import BytesIO
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock

from source.core.agent_loop import PurePythonAgent
from source.storage import (
    FirebaseR2FileStore,
    FirebaseUserStore,
    R2Config,
    R2Storage,
    extract_file_text,
)
from source.tools import ToolContext, default_registry, list_files, read_file
from tests.test_agent_state import response, verdict


class _FakeSnapshot:
    def __init__(self, doc_id: str, data: dict | None):
        self.id = doc_id
        self._data = dict(data) if data is not None else None
        self.exists = data is not None

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, store: dict, path: tuple[str, ...]):
        self._store = store
        self._path = path

    def collection(self, name: str):
        return _FakeCollectionRef(self._store, self._path + (name,))

    def get(self):
        return _FakeSnapshot(self._path[-1], self._store.get(self._path))

    def set(self, data: dict):
        if self._store.get("__fail_set__"):
            raise RuntimeError("Simulated Firestore write failure")
        self._store[self._path] = dict(data)

    def delete(self):
        self._store.pop(self._path, None)


class _FakeCollectionRef:
    def __init__(self, store: dict, path: tuple[str, ...]):
        self._store = store
        self._path = path

    def document(self, doc_id: str):
        return _FakeDocRef(self._store, self._path + (doc_id,))

    def stream(self):
        depth = len(self._path) + 1
        return [
            _FakeSnapshot(key[-1], val)
            for key, val in self._store.items()
            if isinstance(key, tuple) and len(key) == depth and key[:-1] == self._path
        ]


class _FakeFirestoreDB:
    def __init__(self):
        self.data: dict = {}

    def collection(self, name: str):
        return _FakeCollectionRef(self.data, (name,))


class _FakeS3Client:
    def __init__(self):
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str):
        self.objects[(Bucket, Key)] = (bytes(Body), ContentType)

    def get_object(self, *, Bucket: str, Key: str):
        if (Bucket, Key) not in self.objects:
            err = RuntimeError("NoSuchKey")
            err.response = {"Error": {"Code": "NoSuchKey"}}
            raise err
        data, content_type = self.objects[(Bucket, Key)]
        return {"Body": BytesIO(data), "ContentType": content_type}

    def delete_object(self, *, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)

    def generate_presigned_url(self, op: str, *, Params: dict, ExpiresIn: int):
        return f"https://r2.example/{Params['Bucket']}/{Params['Key']}?expires={ExpiresIn}"


class TestFirebaseR2Storage(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = _FakeFirestoreDB()
        self.s3 = _FakeS3Client()
        self.r2 = R2Storage("jnexus-test", self.s3)
        self.user_store = FirebaseUserStore(self.db)
        self.file_store = FirebaseR2FileStore(self.db, self.r2, user_store=self.user_store)

    async def test_user_config_and_auth_sync(self):
        profile = await self.user_store.authenticate_and_sync_user(
            "Bearer fake-token",
            verifier=lambda tok: {
                "user_id": "uid-1",
                "email": "alice@example.com",
                "display_name": "Alice",
            },
        )
        self.assertEqual(profile.user_id, "uid-1")
        self.assertEqual(profile.email, "alice@example.com")

        updated = await self.user_store.upsert_user(
            "uid-1",
            max_file_bytes=1024,
            max_files_per_chat=2,
            allowed_doc_ids=["agent-harness"],
            settings={"language": "vi"},
        )
        self.assertEqual(updated.max_file_bytes, 1024)
        self.assertEqual(updated.max_files_per_chat, 2)
        self.assertEqual(updated.settings["language"], "vi")

        loaded = await self.user_store.get_user("uid-1")
        self.assertEqual(loaded.allowed_doc_ids, ["agent-harness"])

        await self.user_store.ensure_chat("uid-1", "chat-1", title="Phân tích Q4")
        chats = await self.user_store.list_chats("uid-1")
        self.assertEqual([c.chat_id for c in chats], ["chat-1"])

    async def test_upload_list_read_isolation_and_rollback(self):
        await self.user_store.upsert_user("u1", max_file_bytes=100, max_files_per_chat=2)

        f1 = await self.file_store.upload_file("u1", "c1", "notes.txt", b"line1\nline2\nline3")
        f2 = await self.file_store.upload_file("u1", "c1", "report.md", b"# Title\nBody", subdir="docs")
        await self.file_store.upload_file("u2", "c1", "other.txt", b"secret-u2")
        await self.file_store.upload_file("u1", "c2", "other_chat.txt", b"secret-c2")

        # Enforces user limits
        with self.assertRaises(ValueError):
            await self.file_store.upload_file("u1", "c1", "too_big.txt", b"x" * 101)
        with self.assertRaises(ValueError):
            await self.file_store.upload_file("u1", "c1", "third.txt", b"ok")

        # Blocks sensitive/hidden filenames & traversal
        for bad_name in (".env", "id_rsa.key", "../escape.txt"):
            with self.assertRaises(PermissionError):
                await self.file_store.upload_file("u2", "c1", bad_name, b"x")

        # Listing is isolated to (user_id, chat_id) and supports virtual subdirs
        root_entries = await list_files(file_store=self.file_store, user_id="u1", chat_id="c1")
        self.assertEqual([(e.path, e.is_dir) for e in root_entries], [("docs", True), ("notes.txt", False)])

        sub_entries = await list_files(subdir="docs", file_store=self.file_store, user_id="u1", chat_id="c1")
        self.assertEqual([e.path for e in sub_entries], ["docs/report.md"])
        self.assertEqual(sub_entries[0].file_id, f2.file_id)

        # Reading by path or file_id works inside own scope only
        res_by_path = await read_file("notes.txt", start_line=2, max_lines=2, file_store=self.file_store, user_id="u1", chat_id="c1")
        self.assertEqual(res_by_path.content, "line2\nline3")
        self.assertEqual(res_by_path.file_format, "text")

        res_by_id = await read_file(f1.file_id, file_store=self.file_store, user_id="u1", chat_id="c1")
        self.assertEqual(res_by_id.path, "notes.txt")

        with self.assertRaises(FileNotFoundError):
            await read_file("other.txt", file_store=self.file_store, user_id="u1", chat_id="c1")
        with self.assertRaises(FileNotFoundError):
            await read_file("other_chat.txt", file_store=self.file_store, user_id="u1", chat_id="c1")

        # Sync to local directory for sandbox/data tools
        with TemporaryDirectory() as tmp:
            synced = await self.file_store.sync_to_directory("u1", "c1", tmp)
            self.assertEqual(sorted(p.name for p in synced), ["notes.txt", "report.md"])
            self.assertEqual((Path(tmp) / "notes.txt").read_bytes(), b"line1\nline2\nline3")

        # Delete removes both Firestore metadata and R2 object
        await self.file_store.delete_file("u1", "c1", f1.file_id)
        self.assertNotIn(("jnexus-test", f1.r2_key), self.s3.objects)

        # Rollback R2 upload if Firestore write fails
        before_keys = set(self.s3.objects.keys())
        self.db.data["__fail_set__"] = True
        with self.assertRaises(RuntimeError):
            await self.file_store.upload_file("u2", "c1", "rollback.txt", b"temp")
        self.db.data.pop("__fail_set__")
        self.assertEqual(set(self.s3.objects.keys()), before_keys)

    async def test_registry_schema_and_agent_loop_with_cloud_store(self):
        await self.file_store.upload_file("u1", "c1", "memo.txt", b"Doanh thu quy 4 tang 20%.")

        # Missing chat_id hides file tools and denies execution with 403
        incomplete_ctx = ToolContext(file_store=self.file_store, user_id="u1")
        incomplete_names = {s["function"]["name"] for s in default_registry.openai_schemas(incomplete_ctx)}
        self.assertNotIn("list_files", incomplete_names)
        self.assertNotIn("read_file", incomplete_names)
        denied = json.loads(await default_registry.execute("list_files", "{}", incomplete_ctx))
        self.assertEqual(denied["code"], 403)

        # Complete cloud context exposes file tools without needing allowed_root
        cloud_ctx = ToolContext(file_store=self.file_store, user_id="u1", chat_id="c1")
        cloud_names = {s["function"]["name"] for s in default_registry.openai_schemas(cloud_ctx)}
        self.assertIn("list_files", cloud_names)
        self.assertIn("read_file", cloud_names)
        self.assertNotIn("csv_preview", cloud_names)

        # LLM cannot spoof user_id or chat_id
        injected = json.loads(
            await default_registry.execute("list_files", '{"user_id": "u2"}', cloud_ctx)
        )
        self.assertEqual(injected["code"], 400)

        # End-to-end PurePythonAgent call using cloud file_store
        client = Mock()
        call_list = Mock()
        call_list.model_dump.return_value = {
            "id": "1",
            "type": "function",
            "function": {"name": "list_files", "arguments": "{}"},
        }
        call_read = Mock()
        call_read.model_dump.return_value = {
            "id": "2",
            "type": "function",
            "function": {"name": "read_file", "arguments": '{"path": "memo.txt"}'},
        }
        client.chat.completions.create = AsyncMock(
            side_effect=[response(calls=[call_list]), response(calls=[call_read]), response("Tăng 20%."), verdict()]
        )
        agent = PurePythonAgent(client=client, file_store=self.file_store)
        history = []
        answer = await agent.agent_loop("Đọc memo", history, set(), user_id="u1", chat_id="c1")
        self.assertEqual(answer, "Tăng 20%.")
        tool_outputs = [json.loads(m["content"]) for m in history if m["role"] == "tool"]
        self.assertEqual(tool_outputs[0][0]["path"], "memo.txt")
        self.assertIn("Doanh thu quy 4", tool_outputs[1]["content"])

    async def test_binary_and_image_extractors(self):
        img_text, img_fmt = extract_file_text("chart.png", b"\x89PNG\r\n\x1a\nfake", "image/png")
        self.assertEqual(img_fmt, "image")
        self.assertIn("chart.png", img_text)

        bin_text, bin_fmt = extract_file_text("table.parquet", b"PAR1\x00\x00fake")
        self.assertEqual(bin_fmt, "binary")
        self.assertIn("table.parquet", bin_text)

    @unittest.skipUnless(importlib.util.find_spec("pymupdf"), "Requires pymupdf")
    async def test_pdf_extraction_cloud_and_local(self):
        import pymupdf

        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Bao cao doanh thu 2026")
        pdf_bytes = doc.tobytes()
        doc.close()

        await self.file_store.upload_file("u1", "c1", "report.pdf", pdf_bytes, content_type="application/pdf")
        res = await read_file("report.pdf", file_store=self.file_store, user_id="u1", chat_id="c1")
        self.assertEqual(res.file_format, "pdf")
        self.assertIn("[Trang 1]", res.content)
        self.assertIn("Bao cao doanh thu 2026", res.content)

    @unittest.skipUnless(importlib.util.find_spec("docx"), "Requires python-docx")
    async def test_docx_extraction(self):
        import docx

        document = docx.Document()
        document.add_paragraph("Hop dong dich vu")
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "Hang muc"
        table.cell(0, 1).text = "Gia"
        table.cell(1, 0).text = "Cloud"
        table.cell(1, 1).text = "500"
        buf = BytesIO()
        document.save(buf)

        await self.file_store.upload_file("u1", "c1", "contract.docx", buf.getvalue())
        res = await read_file("contract.docx", file_store=self.file_store, user_id="u1", chat_id="c1")
        self.assertEqual(res.file_format, "docx")
        self.assertIn("Hop dong dich vu", res.content)
        self.assertIn("Cloud | 500", res.content)

    @unittest.skipUnless(importlib.util.find_spec("openpyxl"), "Requires openpyxl")
    async def test_xlsx_extraction_local(self):
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sales"
        ws.append(["region", "revenue"])
        ws.append(["Ha Noi", 1200])
        buf = BytesIO()
        wb.save(buf)

        with TemporaryDirectory() as tmp:
            (Path(tmp) / "sales.xlsx").write_bytes(buf.getvalue())
            res = await read_file("sales.xlsx", allowed_root=tmp)
            self.assertEqual(res.file_format, "xlsx")
            self.assertIn("[Sheet: Sales]", res.content)
            self.assertIn("Ha Noi\t1200", res.content)

    def test_r2_config_reads_from_dotenv(self):
        from unittest.mock import patch

        with TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "R2_ACCOUNT_ID=acc123\n"
                "R2_BUCKET_NAME=my-bucket\n"
                "R2_ACCESS_KEY_ID=key123\n"
                "R2_SECRET_ACCESS_KEY=sec123\n",
                encoding="utf-8",
            )
            with patch.dict("os.environ", {}, clear=True):
                cfg = R2Config.from_env(dotenv_path=str(env_file))
                self.assertEqual(cfg.bucket_name, "my-bucket")
                self.assertEqual(cfg.endpoint_url, "https://acc123.r2.cloudflarestorage.com")
                self.assertEqual(cfg.access_key_id, "key123")
                self.assertEqual(cfg.secret_access_key, "sec123")


if __name__ == "__main__":
    unittest.main()
