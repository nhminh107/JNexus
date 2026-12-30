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
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
        usage=SimpleNamespace(total_tokens=10),
    )


def verdict(completed=True, feedback=""):
    return response(json.dumps({"completed": completed, "feedback": feedback}))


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
        self.create.side_effect = [response("ok"), verdict()] * 5 + [response("summary"), response("ok"), verdict()]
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
        self.create.side_effect = [response(calls=calls), response("done"), verdict()]
        reply = await self.agent.run_turn("read", state, {"agent-harness"})
        self.assertEqual(reply, "done")
        judge = self.create.await_args_list[2].kwargs
        self.assertNotIn("tools", judge)
        payload = json.loads(judge["messages"][1]["content"])
        self.assertEqual(payload["draft"], "done")
        self.assertEqual(payload["history"], state.messages[:-1])
        self.assertEqual((state.status, state.stop_reason), ("completed", "final_answer"))
        self.assertEqual((state.current_step, state.total_tokens, state.tool_calls_count), (2, 30, 2))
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

    async def test_revision_after_rejection(self):
        state = AgentState()
        self.create.side_effect = [
            response("draft"), verdict(False, "missing source"),
            response("fixed"), verdict(),
        ]
        reply = await self.agent.run_turn("question", state, set())
        self.assertEqual(reply, "fixed")
        self.assertTrue(state.verified)
        self.assertEqual((state.judge_calls, state.current_step, state.total_tokens), (2, 2, 40))
        retry = self.create.await_args_list[2].kwargs["messages"]
        self.assertEqual(retry[-2]["content"], "draft")
        self.assertIn("missing source", retry[-1]["content"])
        self.assertEqual([m["content"] for m in state.messages], [SYSTEM_PROMPT, "question", "fixed"])

    async def test_rejected_twice(self):
        state = AgentState()
        self.agent.max_steps = 20
        self.create.side_effect = [response("draft"), verdict(False, "missing source")] * 2
        reply = await self.agent.run_turn("question", state, set())
        self.assertEqual((state.status, state.stop_reason), ("stopped", "verification_failed"))
        self.assertNotIn("draft", reply)
        self.assertEqual(state.messages[-1]["role"], "user")
        self.assertEqual(self.create.await_count, 4)

    async def test_no_revision_when_out_of_steps(self):
        state = AgentState()
        self.agent.max_steps = 1
        self.create.side_effect = [response("draft"), verdict(False, "missing source")]
        await self.agent.run_turn("question", state, set())
        self.assertEqual(state.stop_reason, "max_steps")
        self.assertFalse(state.verified)
        self.assertEqual(self.create.await_count, 2)

    async def test_invalid_judge_response(self):
        for invalid in [response("not json"), verdict("true"), verdict(False, " ")]:
            state = AgentState()
            self.create.side_effect = [response("draft"), invalid]
            with self.assertRaises(ValueError):
                await self.agent.run_turn("question", state, set())
            self.assertEqual(state.status, "failed")
            self.assertFalse(state.verified)
            self.assertEqual(state.messages[-1]["role"], "user")

    async def test_revision_can_use_tools(self):
        self.agent.max_steps = 3
        state = AgentState()
        self.create.side_effect = [
            response("draft"), verdict(False, "read page"),
            response(calls=[read_page("a", "agent-harness")]),
            response("fixed"), verdict(),
        ]
        await self.agent.run_turn("read", state, {"agent-harness"})
        retry = self.create.await_args_list[3].kwargs["messages"]
        self.assertIn("read page", retry[-3]["content"])
        self.assertEqual(retry[-1]["role"], "tool")
        self.assertEqual([m["role"] for m in state.messages],
                         ["system", "user", "assistant", "tool", "assistant"])
        self.assertTrue(state.verified)

    async def test_truncated_output_is_not_accepted(self):
        truncated = response("partial")
        truncated.choices[0].finish_reason = "length"
        for sequence in [[truncated], [response("draft"), truncated]]:
            state = AgentState()
            self.create.side_effect = sequence
            with self.assertRaises(ValueError):
                await self.agent.run_turn("question", state, set())
            self.assertFalse(state.verified)
            self.assertEqual(state.messages[-1]["role"], "user")

    async def test_loop_stops_before_third_call_and_closes_batch(self):
        state = AgentState()
        self.agent.max_steps = 5
        calls = [read_page(str(i), "agent-harness") for i in range(4)]
        calls[1].model_dump.return_value["function"]["arguments"] = '{"page":1,"doc_id":"agent-harness"}'
        self.create.side_effect = [
            response(calls=calls[:1]), response(calls=calls[1:2]), response(calls=calls[2:]),
        ]
        await self.agent.run_turn("read", state, {"agent-harness"})
        self.assertEqual((state.status, state.stop_reason), ("stopped", "loop_detected"))
        self.assertEqual((state.current_step, state.tool_calls_count, state.judge_calls), (3, 2, 0))
        results = [m for m in state.messages if m["role"] == "tool"]
        self.assertEqual([m["tool_call_id"] for m in results], ["0", "1", "2", "3"])
        for result in results[2:]:
            self.assertIn("skipped", result["content"])

    def test_alternating_loop(self):
        state = AgentState()
        for page in [1, 2, 1, 2, 1]:
            self.assertFalse(state.detect_loop({"name": "read", "arguments": json.dumps({"page": page})}))
        self.assertTrue(state.detect_loop({"name": "read", "arguments": '{"page":2}'}))
