"""Run explicitly with RUN_DEEPSEEK_TESTS=1 python -m unittest -v tests.test_agent_loop_live."""

import json
import os
import unittest
from dataclasses import asdict
from unittest.mock import patch

from dotenv import load_dotenv
from openai import APIError, AsyncOpenAI

from source.core.action_router import next_action
from source.core.agent_loop import PurePythonAgent
from source.core.state import AgentState
from source.tools import CalculateInput, ToolRegistry, calculate


def trace(label, data):
    print(f"\n=== {label} ===", json.dumps(data, ensure_ascii=False, indent=2), flush=True)


@unittest.skipUnless(os.getenv("RUN_DEEPSEEK_TESTS") == "1", "Explicit opt-in required for paid calls")
class TestAgentLoopLive(unittest.IsolatedAsyncioTestCase):
    async def test_calculation_and_judge(self):
        load_dotenv()
        key = os.getenv("DEEPSEEK_API_KEY")
        if not key:
            self.skipTest("Missing DEEPSEEK_API_KEY")

        tools = ToolRegistry()
        tools.register(calculate, args_schema=CalculateInput, description="Evaluate an arithmetic expression.")
        state = AgentState()
        async with AsyncOpenAI(api_key=key, base_url="https://api.deepseek.com",
                               timeout=30, max_retries=0) as client:
            agent = PurePythonAgent(client=client, tools=tools, max_steps=5)
            create = client.chat.completions.create

            async def traced_create(**kwargs):
                label = "JUDGE" if "response_format" in kwargs else "AGENT"
                trace(label + " REQUEST", kwargs)
                try:
                    response = await create(**kwargs)
                except APIError as exc:
                    raise AssertionError(f"{label}: {type(exc).__name__}, HTTP {getattr(exc, 'status_code', None)}") from None
                choice = response.choices[0]
                trace(label + " RESPONSE", {
                    "model": response.model,
                    "finish_reason": choice.finish_reason,
                    "message": choice.message.model_dump(include={"role", "content", "tool_calls"}),
                    "usage": response.usage.model_dump() if response.usage else None,
                })
                return response

            def traced_router(state, max_steps):
                action = next_action(state, max_steps)
                trace("ROUTER -> " + action, asdict(state))
                return action

            with patch.object(client.chat.completions, "create", traced_create), \
                    patch("source.core.agent_loop.next_action", traced_router):
                try:
                    reply = await agent.run_turn(
                        "Use calculate to multiply 123 by 456. Return only the integer without separators.",
                        state, set(),
                    )
                    trace("FINAL ANSWER", reply)
                finally:
                    trace("FINAL STATE", asdict(state))

        self.assertEqual(reply.strip(), "56088")
        self.assertTrue(state.verified)
        self.assertEqual(state.status, "completed")
        self.assertGreaterEqual(state.tool_calls_count, 1)
        self.assertGreaterEqual(state.judge_calls, 1)
        self.assertGreater(state.total_tokens, 0)
