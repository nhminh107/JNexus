import json
import os
from pathlib import Path
from typing import Any

from openai import AsyncOpenAI

from source.core.action_router import next_action
from source.core.state import AgentState
from source.memory.context import compress_history
from source.tools import ToolContext, ToolRegistry, default_registry

SYSTEM_PROMPT_PATH = Path(__file__).resolve().parents[1] / "SYSTEM_PROMPT.md"


def load_system_prompt(path: Path = SYSTEM_PROMPT_PATH) -> str:
    return path.read_text(encoding="utf-8").strip()


SYSTEM_PROMPT = load_system_prompt()


class PurePythonAgent:
    def __init__(
        self,
        max_steps: int = 20,
        model: str = "deepseek-chat",
        allowed_root: str | Path | None = None,
        tools: ToolRegistry | None = None,
        client: Any | None = None,
    ):
        self.client = client or AsyncOpenAI(
            api_key=os.environ["DEEPSEEK_API_KEY"],
            base_url="https://api.deepseek.com",
            timeout=30.0,
        )
        self.tools = tools if tools is not None else default_registry
        self.allowed_root = allowed_root
        self.model = model
        self.max_steps = max_steps

    async def agent_loop(
        self,
        user_input: str,
        history: list[dict],
        allowed_doc_ids: set[str],
        allowed_root: str | Path | None = None,
    ) -> str:

        state = AgentState(messages=history)
        return await self.run_turn(user_input, state, allowed_doc_ids, allowed_root)

    async def run_turn(
        self,
        user_input: str,
        state: AgentState,
        allowed_doc_ids: set[str],
        allowed_root: str | Path | None = None,
    ) -> str:
        """Dùng một AgentState mới cho mỗi lượt để đọc được trạng thái sau khi chạy."""
        if not state.messages:
            state.messages.append({"role": "system", "content": SYSTEM_PROMPT})
        state.messages.append({"role": "user", "content": user_input})

        context = ToolContext(
            allowed_doc_ids=allowed_doc_ids,
            allowed_root=allowed_root if allowed_root is not None else self.allowed_root,
        )
        active_tools = self.tools.openai_schemas(context)

        try:
            compressed_json = await compress_history(
                state.messages, client=self.client, model=self.model,
            )
            state.messages[:] = json.loads(compressed_json)

            while True:
                action = next_action(state, self.max_steps)
                if action == "finish":
                    return state.messages[-1]["content"]
                if action == "stop":
                    return "Đã đạt giới hạn số bước tối đa trước khi hoàn tất câu trả lời."
                if action == "tools":
                    for call in state.messages[-1]["tool_calls"]:
                        function = call["function"]
                        result = await self.tools.execute(
                            function["name"], function["arguments"], context,
                        )
                        state.record_tool_result(call, result)
                    continue

                state.current_step += 1
                resp = await self.client.chat.completions.create(
                    model=self.model,
                    messages=state.messages,
                    tools=active_tools,
                )
                if resp.usage:
                    state.total_tokens += resp.usage.total_tokens

                msg = resp.choices[0].message
                assistant_msg: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
                if msg.tool_calls:
                    assistant_msg["tool_calls"] = [tc.model_dump() for tc in msg.tool_calls]
                state.messages.append(assistant_msg)
        except Exception as exc:
            state.status = "failed"
            state.stop_reason = "error"
            state.last_error = type(exc).__name__
            raise
