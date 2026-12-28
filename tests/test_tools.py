from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from source.core.agent_loop import PurePythonAgent, SYSTEM_PROMPT, SYSTEM_PROMPT_PATH
from source.tools import (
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


class TestDecoratorRegistryAndAgentLoop(unittest.IsolatedAsyncioTestCase):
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
                "get_current_time",
                "list_files",
                "read_file",
            },
        )
        for schema in tools:
            props = schema["function"]["parameters"].get("properties", {})
            self.assertNotIn("allowed_doc_ids", props)
            self.assertNotIn("allowed_root", props)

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

    async def test_agent_loop_uses_single_registry_and_context_filtering(self) -> None:
        recorded_tool_names: list[set[str]] = []

        class FakeToolCall:
            def __init__(self, call_id: str, name: str, arguments: str) -> None:
                self.id = call_id
                self.function = SimpleNamespace(name=name, arguments=arguments)

            def model_dump(self) -> dict:
                return {
                    "id": self.id,
                    "type": "function",
                    "function": {
                        "name": self.function.name,
                        "arguments": self.function.arguments,
                    },
                }

        responses = [
            SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="",
                            tool_calls=[
                                FakeToolCall("call_1", "calculate", '{"expression": "6 * 15"}'),
                                FakeToolCall(
                                    "call_2",
                                    "get_doc_page",
                                    '{"doc_id": "agent-harness", "page": 2}',
                                ),
                            ],
                        )
                    )
                ]
            ),
            SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="Tổng thời gian tối đa là 90 giây (agent-harness, trang 2).",
                            tool_calls=None,
                        )
                    )
                ]
            ),
        ]

        class FakeCompletions:
            async def create(self, **kwargs):
                recorded_tool_names.append({t["function"]["name"] for t in kwargs["tools"]})
                return responses.pop(0)

        fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
        agent = PurePythonAgent(max_steps=5, client=fake_client)
        self.assertFalse(hasattr(agent, "TOOLS"))
        self.assertFalse(hasattr(agent, "tool_registry"))
        history: list[dict] = []

        answer = await agent.agent_loop(
            user_input="Tối đa mất bao nhiêu giây nếu gọi đủ số bước tìm tài liệu?",
            history=history,
            allowed_doc_ids={"agent-harness"},
        )

        self.assertIn("90 giây", answer)
        self.assertEqual(history[0]["role"], "system")
        self.assertEqual(history[0]["content"], SYSTEM_PROMPT)
        self.assertEqual(SYSTEM_PROMPT, SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").strip())
        self.assertNotIn("read_file", recorded_tool_names[0])
        self.assertNotIn("list_files", recorded_tool_names[0])

        # Khi cấp `allowed_root`, tool tệp tự động xuất hiện trong schema.
        with_root_names = {
            t["function"]["name"]
            for t in agent.tools.openai_schemas(ToolContext(allowed_root=DOCS_DIR))
        }
        self.assertIn("read_file", with_root_names)
        self.assertIn("list_files", with_root_names)

        tool_messages = [m for m in history if m["role"] == "tool"]
        self.assertEqual(len(tool_messages), 2)
        self.assertEqual(json.loads(tool_messages[0]["content"])["result"], 90)
        self.assertEqual(json.loads(tool_messages[1]["content"])["page"], 2)


if __name__ == "__main__":
    unittest.main()
