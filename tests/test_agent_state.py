import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from source.core.agent_loop import PurePythonAgent, SYSTEM_PROMPT
from source.core.state import AgentState
from source.memory.context import SUMMARY_PREFIX


def response(content="", calls=None):
    message = SimpleNamespace(content=content, tool_calls=calls)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=SimpleNamespace(total_tokens=10),
    )


def read_page(call_id, doc_id):
    call = Mock()
    call.model_dump.return_value = {
        "id": call_id,
        "type": "function",
        "function": {
            "name": "get_doc_page",
            "arguments": json.dumps({"doc_id": doc_id, "page": 1}),
        },
    }
    return call


class TestAgentState(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = Mock()
        self.create = AsyncMock()
        self.client.chat.completions.create = self.create
        self.agent = PurePythonAgent(client=self.client, max_steps=2)

    async def test_history_across_turns(self):
        self.create.side_effect = [response("ok") for _ in range(7)]
        history = []
        for i in range(6):
            reply = await self.agent.agent_loop(str(i), history, set())
            self.assertEqual(reply, "ok")
        self.assertEqual(history[0], {"role": "system", "content": SYSTEM_PROMPT})
        self.assertTrue(history[1]["content"].startswith(SUMMARY_PREFIX))
        self.assertEqual([m["content"] for m in history if m["role"] == "user"],
                         ["1", "2", "3", "4", "5"])

    async def test_tools_then_answer_on_last_step(self):
        state = AgentState()
        calls = [read_page("a", "agent-harness"), read_page("b", "private")]
        self.create.side_effect = [response(calls=calls), response("done")]
        reply = await self.agent.run_turn("read", state, {"agent-harness"})
        self.assertEqual(reply, "done")
        self.assertEqual((state.status, state.stop_reason), ("completed", "final_answer"))
        self.assertEqual((state.current_step, state.total_tokens, state.tool_calls_count), (2, 20, 2))
        self.assertEqual(state.sources, [{"doc_id": "agent-harness", "page": 1}])
        self.assertIn("Không có quyền", state.last_error)
        self.assertEqual([m["role"] for m in state.messages],
                         ["system", "user", "assistant", "tool", "tool", "assistant"])
        self.assertEqual([m["tool_call_id"] for m in state.messages[3:5]], ["a", "b"])

    async def test_stop_after_last_tool(self):
        state = AgentState()
        self.agent.max_steps = 1
        self.create.return_value = response(calls=[read_page("a", "agent-harness")])
        await self.agent.run_turn("read", state, {"agent-harness"})
        self.create.assert_awaited_once()
        self.assertEqual(state.messages[-1]["tool_call_id"], "a")
        self.assertEqual((state.status, state.stop_reason), ("stopped", "max_steps"))

    async def test_failure_is_propagated(self):
        state = AgentState()
        self.create.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            await self.agent.run_turn("hello", state, set())
        self.assertEqual((state.status, state.last_error), ("failed", "TimeoutError"))
