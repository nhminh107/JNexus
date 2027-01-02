import asyncio
from datetime import datetime, timezone
import json
import os
import sys
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from source.tools import (
    ExecutionSession,
    SessionManager,
    ToolContext,
    ToolRegistry,
    calculate,
    default_registry,
    get_current_time,
    get_doc_page,
    list_docs,
    list_files,
    read_file,
    tool,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = REPO_ROOT / "docs"


class TestDocReaderTools(unittest.IsolatedAsyncioTestCase):
    async def test_list_docs_respects_allowed_doc_ids(self) -> None:
        docs = await list_docs(allowed_doc_ids={"agent-harness"})
        self.assertEqual([d.doc_id for d in docs], ["agent-harness"])
        self.assertEqual(docs[0].pages, [1, 2, 3])
        self.assertEqual(docs[0].page_count, 3)

    async def test_list_docs_empty_when_no_permission(self) -> None:
        self.assertEqual(await list_docs(allowed_doc_ids=set()), [])

    async def test_get_doc_page_success_and_access_control(self) -> None:
        page = await get_doc_page("agent-harness", 2, allowed_doc_ids={"agent-harness"})
        self.assertEqual(page.doc_id, "agent-harness")
        self.assertEqual(page.page, 2)
        self.assertIn("timeout 15 giây", page.content)

        with self.assertRaises(PermissionError):
            await get_doc_page("finance-internal", 1, allowed_doc_ids={"agent-harness"})

        with self.assertRaises(LookupError):
            await get_doc_page("agent-harness", 99, allowed_doc_ids={"agent-harness"})


class TestCalculatorTool(unittest.IsolatedAsyncioTestCase):
    async def test_valid_expressions(self) -> None:
        self.assertEqual((await calculate("(6 * 15) / 60")).result, 1.5)
        self.assertEqual((await calculate("round(2000000000 * 0.15, 2)")).result, 300000000.0)
        self.assertEqual((await calculate("sqrt(16) + max(2, 5)")).result, 9.0)
        self.assertAlmostEqual((await calculate("round(pi, 2)")).result, 3.14)

    async def test_blocks_unsafe_or_invalid_expressions(self) -> None:
        for bad_expr in [
            "__import__('os').system('ls')",
            "True + 1",
            "10 ** 10000",
            "pow(10, 10000)",
            "1 / 0",
            "open('.env')",
        ]:
            with self.subTest(expr=bad_expr):
                with self.assertRaises((ValueError, ZeroDivisionError)):
                    await calculate(bad_expr)


class TestDatetimeTool(unittest.IsolatedAsyncioTestCase):
    async def test_get_current_time_fixed_moment(self) -> None:
        fixed_utc = datetime(2026, 12, 28, 15, 30, 0, tzinfo=timezone.utc)
        vn_time = await get_current_time("Asia/Ho_Chi_Minh", now=fixed_utc)
        self.assertEqual(vn_time.date, "2026-12-28")
        self.assertEqual(vn_time.time, "22:30:00")
        self.assertEqual(vn_time.weekday, "Thứ Hai")

        utc_time = await get_current_time("UTC", now=fixed_utc)
        self.assertEqual(utc_time.time, "15:30:00")

    async def test_invalid_timezone(self) -> None:
        with self.assertRaises(ValueError):
            await get_current_time("Mars/Olympus")


class TestFileOpsTools(unittest.IsolatedAsyncioTestCase):
    async def test_list_and_read_docs_dir(self) -> None:
        entries = await list_files(allowed_root=DOCS_DIR)
        paths = [e.path for e in entries]
        self.assertIn("Agent_Harness.md", paths)

        result = await read_file("Agent_Harness.md", start_line=1, max_lines=5, allowed_root=DOCS_DIR)
        self.assertEqual(result.path, "Agent_Harness.md")
        self.assertEqual(result.start_line, 1)
        self.assertEqual(result.end_line, 5)
        self.assertTrue(result.truncated)
        self.assertIn("Agent Harness", result.content)

    async def test_denies_missing_root_and_traversal_and_hidden_files(self) -> None:
        with self.assertRaises(PermissionError):
            await list_files(allowed_root=None)

        with self.assertRaises(PermissionError):
            await read_file("../.env", allowed_root=DOCS_DIR)

        with self.assertRaises(PermissionError):
            await read_file("/etc/passwd", allowed_root=DOCS_DIR)

        with self.assertRaises(PermissionError):
            await read_file(".env", allowed_root=REPO_ROOT)

        repo_entries = await list_files(allowed_root=REPO_ROOT)
        self.assertFalse(any(e.path.startswith(".") for e in repo_entries))


class TestExecutionTools(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.ctx = ToolContext(execution_root=self.root)
        self.addAsyncCleanup(self.ctx.session.close)
        self.worker_count = 0
        if os.getenv("JNEXUS_DOCKER_TESTS") != "1":
            # Only fixed test fixtures run locally. Production has no host fallback.
            spawn = asyncio.create_subprocess_exec

            async def local_worker(*args, **kwargs):
                self.assertEqual(args[0], "docker")
                if args[1] == "rm":
                    return await spawn(sys.executable, "-c", "pass", **kwargs)
                self.assertEqual(args[1], "run")
                self.worker_count += 1
                cwd = self.root / f"worker-{self.worker_count}"
                cwd.mkdir()
                return await spawn(
                    sys.executable, "-I", "-u", str(REPO_ROOT / "sandbox/worker.py"), args[-1],
                    cwd=cwd, env={"PATH": os.defpath}, **kwargs,
                )

            self.enterContext(patch("asyncio.create_subprocess_exec", local_worker))

    async def test_execution_requires_separate_permission(self):
        ctx = ToolContext(allowed_root=DOCS_DIR)
        names = {s["function"]["name"] for s in default_registry.openai_schemas(ctx)}
        for name, args in [("run_python", {"code": "print(1)"}), ("run_bash", {"command": "pwd"})]:
            self.assertNotIn(name, names)
            denied = await default_registry.execute(name, args, ctx)
            self.assertEqual(json.loads(denied)["code"], 403)
            injected = await default_registry.execute(name, dict(args, execution_root="/"), ctx)
            self.assertEqual(json.loads(injected)["code"], 400)

    async def test_python_and_bash_share_working_directory(self):
        code = "from pathlib import Path\nfor i in range(1):\n    Path('data').write_text('abc')\n    print('Đã ghi')"
        result = json.loads(await default_registry.execute("run_python", {"code": code}, self.ctx))
        self.assertEqual(result["stdout"], "Đã ghi\n")
        self.assertEqual(result["exit_code"], 0)
        command = "cat data | tr a-z A-Z; echo error >&2; exit 7"
        result = json.loads(await default_registry.execute("run_bash", {"command": command}, self.ctx))
        self.assertEqual(
            result,
            {"stdout": "ABC", "stderr": "error\n", "exit_code": 7, "truncated": False, "artifacts": []},
        )

    async def test_output_limit_and_environment(self):
        with patch.dict("os.environ", {"TEST_PRIVATE_VALUE": "hidden"}):
            code = "import os; assert 'TEST_PRIVATE_VALUE' not in os.environ; print('a' * 200000)"
            result = json.loads(await default_registry.execute("run_python", {"code": code}, self.ctx))
        self.assertEqual(result["exit_code"], 0)
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["stdout"]), 8192)

    async def test_timeout_per_call(self):
        for name, args in [("run_bash", {"command": "pwd"}), ("run_python", {"code": "print(1)"})]:
            schema = default_registry.get_spec(name)["parameters"]
            self.assertEqual(schema["properties"]["timeout"]["default"], 120)
            self.assertEqual(schema["properties"]["timeout"]["maximum"], 300)
            for invalid in (0, -1, 301, True, None, float("inf")):
                result = await default_registry.execute(name, dict(args, timeout=invalid), self.ctx)
                self.assertEqual(json.loads(result)["code"], 400)
            for params, expected in [(dict(args, timeout=300), 300), (args, 120)]:
                with patch("source.tools.sandbox.asyncio.timeout", wraps=asyncio.timeout) as timer:
                    result = await default_registry.execute(name, params, self.ctx)
                    self.assertEqual(json.loads(result)["exit_code"], 0)
                    timer.assert_any_call(expected)

    async def test_timeout_without_retry(self):
        for name, args in [
            ("run_bash", {"command": "echo start >> log; sleep 5 | cat"}),
            ("run_python", {"code": "import time; time.sleep(5)"}),
        ]:
            await self.ctx.session.run("python", "x = 1")
            result = await default_registry.execute(name, dict(args, timeout=0.2), self.ctx)
            self.assertEqual(json.loads(result)["code"], 504)
            self.assertIn("0.2s", json.loads(result)["error"])
        records = self.ctx.session.journal.read_text().splitlines()
        self.assertEqual([json.loads(r).get("error") for r in records], [None, "TimeoutError"] * 2)
        self.assertIsNone(self.ctx.session._process)

    async def test_agent_keeps_worker_across_turns(self):
        from unittest.mock import AsyncMock, Mock
        from source.core.agent_loop import PurePythonAgent
        from tests.test_agent_state import response, verdict

        client = Mock()
        agent = PurePythonAgent(client=client, execution_root=self.root)
        self.addAsyncCleanup(agent.session.close)
        history = []
        for index, code in enumerate(["x = 42", "print(x)"]):
            call = Mock()
            call.model_dump.return_value = {
                "id": str(index), "type": "function",
                "function": {"name": "run_python", "arguments": json.dumps({"code": code})},
            }
            client.chat.completions.create = AsyncMock(
                side_effect=[response(calls=[call]), response("ok"), verdict()]
            )
            await agent.agent_loop(code, history, set())
        outputs = [json.loads(m["content"]) for m in history if m["role"] == "tool"]
        self.assertEqual(outputs[-1]["stdout"], "42\n")

    async def test_manager_across_requests(self):
        from unittest.mock import AsyncMock, Mock
        from source.core.agent_loop import PurePythonAgent
        from tests.test_agent_state import response, verdict

        manager = SessionManager()
        self.addAsyncCleanup(manager.close_all)

        async def request(user, conversation, code):
            async with manager.acquire(user, conversation, execution_root=self.root) as session:
                client = Mock()
                agent = PurePythonAgent(client=client, session=session)
                call = Mock()
                call.model_dump.return_value = {
                    "id": "1", "type": "function",
                    "function": {"name": "run_python", "arguments": json.dumps({"code": code})},
                }
                client.chat.completions.create = AsyncMock(
                    side_effect=[response(calls=[call]), response("ok"), verdict()]
                )
                history = []
                await agent.agent_loop(code, history, set())
                return next(json.loads(m["content"]) for m in history if m["role"] == "tool")

        self.assertEqual((await request("a", "1", "x = 42"))["exit_code"], 0)
        self.assertEqual((await request("a", "1", "print(x)"))["stdout"], "42\n")
        for user, chat in [("b", "1"), ("a", "2")]:
            result = await request(user, chat, "print(x)")
            self.assertIn("NameError", result["stderr"])
        await manager.close("a", "1")
        self.assertIn("NameError", (await request("a", "1", "print(x)"))["stderr"])

    async def test_manager_serializes_only_matching_requests(self):
        manager = SessionManager()
        self.addAsyncCleanup(manager.close_all)

        async def next_request():
            async with manager.acquire("a", "1", execution_root=self.root) as session:
                return session

        async with manager.acquire("a", "1", execution_root=self.root) as first:
            waiting = asyncio.create_task(next_request())
            await asyncio.sleep(0)
            self.assertFalse(waiting.done())
            async with manager.acquire("b", "1", execution_root=self.root) as other:
                self.assertIsNot(first, other)
        self.assertIs(await waiting, first)
        with self.assertRaises(PermissionError):
            async with manager.acquire("a", "1", execution_root=self.root.parent):
                self.fail("Thư mục mới phải bị từ chối")
        with self.assertRaises(ValueError):
            async with manager.acquire("", "1", execution_root=self.root):
                self.fail("Thiếu user_id")
        await manager.close_all()
        with self.assertRaises(RuntimeError):
            await next_request()

    async def test_manager_expiry(self):
        manager = SessionManager(idle_seconds=1)
        self.addAsyncCleanup(manager.close_all)
        async with manager.acquire("a", "1", execution_root=self.root) as first:
            await first.run("python", "x = 1")
        await asyncio.sleep(1.6)
        self.assertIsNone(first._process)
        async with manager.acquire("a", "1", execution_root=self.root) as second:
            self.assertIsNot(first, second)

    async def test_state_replay_and_isolation(self):
        (self.root / "sales.csv").write_text("n\n42\n")
        (self.root / ".private.csv").write_text("private")
        (self.root / "link.csv").symlink_to(self.root / ".private.csv")
        (self.root / "secret.txt").write_text("private")
        session = self.ctx.session
        other = ExecutionSession(self.root)
        self.addAsyncCleanup(other.close)
        code = "import csv; n=int(next(csv.DictReader(open('sales.csv')))['n'])"
        self.assertEqual((await session.run("python", code)).exit_code, 0)
        self.assertEqual((await session.run("python", "print(n)")).stdout, "42\n")
        self.assertEqual((await other.run("python", "print(n)")).exit_code, 1)
        checks = "test ! -e .private.csv && test ! -e link.csv && test ! -e secret.txt && echo x > local"
        self.assertEqual((await session.run("bash", checks)).exit_code, 0)
        self.assertFalse((self.root / "local").exists())
        self.assertEqual((await other.run("bash", "test ! -e local")).exit_code, 0)
        await session.close()
        self.assertEqual((await session.run("python", "print(n)")).exit_code, 1)
        for _ in range(2):
            results = await session.replay()
            self.assertEqual(len(results), 3)
            self.assertEqual(results[1].stdout, "42\n")
        self.assertEqual((await session.run("python", "print(n + 1)")).stdout, "43\n")

    async def test_worker_death_does_not_repeat_code(self):
        session = self.ctx.session
        await session.run("python", "x = 9")
        with self.assertRaises(RuntimeError):
            await session.run("python", "import os; os._exit(3)")
        self.assertEqual((await session.run("python", "print(x)")).exit_code, 1)
        await session.replay()
        self.assertEqual((await session.run("python", "print(x)")).stdout, "9\n")

    async def test_idle_and_serial_calls(self):
        session = ExecutionSession(self.root, idle_seconds=1)
        self.addAsyncCleanup(session.close)
        await asyncio.gather(*(session.run("python", code) for code in ["x = 1", "x += 1"]))
        self.assertEqual((await session.run("python", "print(x)")).stdout, "2\n")
        await asyncio.sleep(1.5)
        self.assertIsNone(session._process)
        self.assertEqual((await session.run("python", "print(x)")).exit_code, 1)

    async def test_additional_input_formats_and_artifacts(self):
        (self.root / "records.json").write_text('[{"v": 10}, {"v": 20}]')
        (self.root / "table.xlsx").write_bytes(b"PK\x03\x04fake-xlsx")
        (self.root / "data.parquet").write_bytes(b"PAR1fake")
        (self.root / "secret.txt").write_text("hidden")
        (self.root / ".hidden.json").write_text("{}")

        out_dir = self.root / "host_outputs"
        manager = SessionManager()
        self.addAsyncCleanup(manager.close_all)
        async with manager.acquire("u1", "c1", execution_root=self.root, output_dir=out_dir) as session:
            code = """
import json
from pathlib import Path
assert not Path('secret.txt').exists()
assert not Path('.hidden.json').exists()
assert Path('table.xlsx').read_bytes().startswith(b'PK')
assert Path('data.parquet').read_bytes().startswith(b'PAR1')
rows = json.loads(Path('records.json').read_text())
total = sum(r['v'] for r in rows)
Path('scratch.txt').write_text('ignore-me')
Path('outputs/summary.csv').write_text(f'total\\n{total}\\n')
Path('outputs/chart.png').write_bytes(b'\\x89PNG\\r\\n\\x1a\\nfake')
Path('outputs/ignored.sh').write_text('echo nope')
Path('outputs/.secret.csv').write_text('no')
Path('outputs/link.csv').symlink_to(Path('../records.json'))
print(total)
"""
            res = await session.run("python", code)
            self.assertEqual(res.exit_code, 0, res.stderr)
            self.assertEqual(res.stdout, "30\n")
            self.assertEqual(res.artifacts, ["chart.png", "summary.csv"])
            self.assertEqual((out_dir / "summary.csv").read_text(), "total\n30\n")
            self.assertTrue((out_dir / "chart.png").read_bytes().startswith(b"\x89PNG"))
            self.assertFalse((out_dir / "scratch.txt").exists())
            self.assertFalse((out_dir / "ignored.sh").exists())
            self.assertFalse((out_dir / ".secret.csv").exists())
            self.assertFalse((out_dir / "link.csv").exists())

            # Second run with no new outputs should not re-emit unchanged artifacts.
            res2 = await session.run("python", "print('no-op')")
            self.assertEqual(res2.artifacts, [])

            # Journal records artifact names only, never raw base64 payloads.
            journal_entry = json.loads(session.journal.read_text().splitlines()[0])
            self.assertEqual(journal_entry["result"]["artifacts"], ["chart.png", "summary.csv"])
            self.assertNotIn("files", journal_entry["result"])

        with self.assertRaises(PermissionError):
            async with manager.acquire("u1", "c1", execution_root=self.root, output_dir=self.root / "other"):
                self.fail("Đổi output_dir của phiên đang mở phải bị từ chối")

    async def test_no_host_fallback(self):
        with patch("asyncio.create_subprocess_exec", side_effect=FileNotFoundError("docker")) as start:
            raw = await default_registry.execute("run_python", {"code": "print(123)"}, self.ctx)
        self.assertEqual(json.loads(raw)["code"], 404)
        start.assert_awaited_once()
        args = start.await_args.args
        self.assertEqual(args[0], "docker")
        for option in ("--network=none", "--cpus=1", "--memory=1024m", "--read-only",
                       "--cap-drop=ALL", "--user=65534:65534", "--pids-limit=64"):
            self.assertIn(option, args)
        self.assertNotIn(str(self.root), " ".join(args))

    @unittest.skipUnless(os.getenv("JNEXUS_DOCKER_TESTS") == "1", "Requires local sandbox image")
    async def test_docker_runtime(self):
        (self.root / "sales.csv").write_text("x\n2\n4\n")
        result = await self.ctx.session.run("bash", """
            set -ex
            test "$(id -u)" = 65534
            test "$(cat /sys/fs/cgroup/memory.max)" = 1073741824
            test "$(cat /sys/fs/cgroup/pids.max)" = 64
            test "$(ls /sys/class/net)" = lo
            test ! -S /var/run/docker.sock
            grep -Eq '^[^ ]+ / [^ ]+ ro,' /proc/mounts
            read quota period < /sys/fs/cgroup/cpu.max
            test "$quota" = "$period"
            grep -Eq '^CapEff:[[:space:]]+0+$' /proc/self/status
            grep -Eq '^NoNewPrivs:[[:space:]]+1$' /proc/self/status
        """)
        self.assertEqual(result.exit_code, 0, result.stderr)
        result = await self.ctx.session.run("python", """
import duckdb, matplotlib.pyplot as plt, openpyxl, pandas as pd, pyarrow, scipy.stats, seaborn
df = pd.read_csv('sales.csv')
avg = duckdb.sql("SELECT avg(x) FROM 'sales.csv'").fetchone()[0]
assert avg == 3.0
fig, ax = plt.subplots()
ax.plot(df['x'])
fig.savefig('outputs/plot.png')
plt.close(fig)
""")
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(result.artifacts, ["plot.png"])
        self.assertTrue((self.ctx.session.output_dir / "plot.png").read_bytes().startswith(b"\x89PNG"))
        self.assertEqual((await self.ctx.session.run("python", "print(df.describe().loc['mean', 'x'])")).stdout, "3.0\n")


class TestDecoratorRegistry(unittest.IsolatedAsyncioTestCase):
    def test_default_registry_auto_registered_all_tools_without_leaking_permissions(self) -> None:
        tools = default_registry.openai_schemas()
        names = {t["function"]["name"] for t in tools}
        self.assertEqual(
            names,
            {
                "search_docs",
                "list_docs",
                "get_doc_page",
                "calculate",
                "csv_group_agg",
                "csv_pearson",
                "csv_preview",
                "csv_profile",
                "get_current_time",
                "list_files",
                "read_file",
                "run_python",
                "run_bash",
            },
        )
        for schema in tools:
            props = schema["function"]["parameters"].get("properties", {})
            self.assertNotIn("allowed_doc_ids", props)
            self.assertNotIn("allowed_root", props)
            self.assertNotIn("execution_root", props)
            self.assertNotIn("session", props)
            self.assertNotIn("user_id", props)
            self.assertNotIn("chat_id", props)
            self.assertNotIn("file_store", props)

    async def test_custom_tool_decorator_infers_schema_and_injects_context(self) -> None:
        custom_registry = ToolRegistry()

        @tool(registry=custom_registry)
        async def echo_with_scope(message: str, repeat: int = 1, *, allowed_doc_ids: set[str]) -> dict:
            """Lặp lại thông điệp kèm số lượng tài liệu được phép."""
            return {"text": message * repeat, "doc_count": len(allowed_doc_ids)}

        schemas = custom_registry.openai_schemas()
        self.assertEqual(len(schemas), 1)
        fn = schemas[0]["function"]
        self.assertEqual(fn["name"], "echo_with_scope")
        self.assertEqual(set(fn["parameters"]["properties"]), {"message", "repeat"})

        ctx = ToolContext(allowed_doc_ids={"doc-a", "doc-b"})
        raw_out = await custom_registry.execute(
            "echo_with_scope",
            '{"message": "hi", "repeat": 2}',
            ctx,
        )
        self.assertEqual(json.loads(raw_out), {"text": "hihi", "doc_count": 2})

        # Nếu LLM cố truyền giả `allowed_doc_ids`, tầng validation chặn ngay với mã 400.
        injected_out = json.loads(
            await custom_registry.execute(
                "echo_with_scope",
                '{"message": "hi", "allowed_doc_ids": ["hacked"]}',
                ctx,
            )
        )
        self.assertEqual(injected_out["code"], 400)
        self.assertIn("allowed_doc_ids", injected_out["error"])

        # Hàm gốc vẫn gọi trực tiếp bình thường.
        self.assertEqual(
            await echo_with_scope("ok", allowed_doc_ids={"doc-a"}),
            {"text": "ok", "doc_count": 1},
        )

    async def test_tool_arguments_validation_errors(self) -> None:
        ctx = ToolContext(allowed_doc_ids={"agent-harness"}, allowed_root=DOCS_DIR)

        # 1. Tham số sai tên / dư thừa -> 400
        unknown_arg = json.loads(await default_registry.execute("list_files", '{"dir": "docs"}', ctx))
        self.assertEqual(unknown_arg["code"], 400)
        self.assertIn("dir", unknown_arg["error"])

        # 2. Chuỗi toàn dấu cách bị cắt trắng -> fail min_length=1 với format gọn cho LLM
        blank_query = json.loads(await default_registry.execute("search_docs", '{"query": "   "}', ctx))
        self.assertEqual(blank_query["code"], 400)
        self.assertEqual(blank_query["details"][0]["field"], "query")
        self.assertEqual(blank_query["allowed_fields"], ["query", "top_k"])

        # 3. Giá trị vượt biên -> 400 kèm đúng tên field
        out_of_range = json.loads(
            await default_registry.execute("search_docs", '{"query": "rag", "top_k": 99}', ctx)
        )
        self.assertEqual(out_of_range["code"], 400)
        self.assertEqual(out_of_range["details"][0]["field"], "top_k")

        # 4. Không phải JSON object hoặc payload quá lớn -> 400
        not_object = json.loads(await default_registry.execute("calculate", "[1, 2, 3]", ctx))
        self.assertEqual(not_object["code"], 400)

        oversized = json.loads(
            await default_registry.execute("calculate", '{"expression": "' + ("1+" * 10000) + '1"}', ctx)
        )
        self.assertEqual(oversized["code"], 400)

        # 5. Schema gửi LLM có `additionalProperties: False`
        spec = default_registry.get_spec("search_docs")
        self.assertIs(spec["parameters"].get("additionalProperties"), False)

    async def test_execute_status_codes(self) -> None:
        ctx = ToolContext(allowed_doc_ids={"agent-harness"}, allowed_root=None)

        calc_out = json.loads(await default_registry.execute("calculate", '{"expression": "2 + 3 * 4"}', ctx))
        self.assertEqual(calc_out["result"], 14)

        denied_tool = json.loads(await default_registry.execute("shell_exec", "{}", ctx))
        self.assertEqual(denied_tool["code"], 403)

        denied_file = json.loads(await default_registry.execute("read_file", '{"path": "a.txt"}', ctx))
        self.assertEqual(denied_file["code"], 403)

        not_found = json.loads(
            await default_registry.execute("get_doc_page", '{"doc_id": "agent-harness", "page": 99}', ctx)
        )
        self.assertEqual(not_found["code"], 404)

        bad_json = json.loads(await default_registry.execute("calculate", "{invalid", ctx))
        self.assertEqual(bad_json["code"], 400)

    async def test_timeout_and_retry_behavior(self) -> None:
        registry = ToolRegistry(retry_delay_seconds=0.0)
        ctx = ToolContext()

        flaky_calls = 0

        @tool(registry=registry, timeout_seconds=0.03, max_retries=1, read_only=True)
        async def flaky_read() -> dict:
            """Giả lập tool đọc bị timeout lần đầu, thành công ở lần thử lại."""
            nonlocal flaky_calls
            flaky_calls += 1
            if flaky_calls == 1:
                await asyncio.sleep(0.1)
            return {"ok": True, "attempt": flaky_calls}

        flaky_out = json.loads(await registry.execute("flaky_read", "{}", ctx))
        self.assertEqual(flaky_out, {"ok": True, "attempt": 2})
        self.assertEqual(flaky_calls, 2)

        stuck_calls = 0

        @tool(registry=registry, timeout_seconds=0.03, max_retries=1, read_only=True)
        async def always_slow_read() -> dict:
            """Giả lập tool đọc luôn quá thời gian."""
            nonlocal stuck_calls
            stuck_calls += 1
            await asyncio.sleep(0.1)
            return {"ok": True}

        stuck_out = json.loads(await registry.execute("always_slow_read", "{}", ctx))
        self.assertEqual(stuck_out["code"], 504)
        self.assertEqual(stuck_calls, 2)

        write_calls = 0

        @tool(registry=registry, timeout_seconds=0.03, max_retries=2, read_only=False)
        async def slow_write() -> dict:
            """Giả lập tool ghi bị timeout — tuyệt đối không tự thử lại."""
            nonlocal write_calls
            write_calls += 1
            await asyncio.sleep(0.1)
            return {"written": True}

        write_out = json.loads(await registry.execute("slow_write", "{}", ctx))
        self.assertEqual(write_out["code"], 504)
        self.assertEqual(write_calls, 1)

    def test_openai_schemas_filters_file_tools_by_context(self) -> None:
        without_root = {
            t["function"]["name"]
            for t in default_registry.openai_schemas(ToolContext(allowed_doc_ids={"agent-harness"}))
        }
        self.assertNotIn("read_file", without_root)
        self.assertNotIn("list_files", without_root)

        with_root = {
            t["function"]["name"]
            for t in default_registry.openai_schemas(ToolContext(allowed_root=DOCS_DIR))
        }
        self.assertIn("read_file", with_root)
        self.assertIn("list_files", with_root)


if __name__ == "__main__":
    unittest.main()
