import json
import os
from pathlib import Path
from typing import Any

from openai import AsyncOpenAI

from source.tools import ToolContext, ToolRegistry, default_registry
from source.memory.context import compress_history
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
        if not history:
            history.append({"role": "system", "content": SYSTEM_PROMPT})
        history.append({"role": "user", "content": user_input})

        compressed_json = await compress_history(
            history,
            client=self.client,
            model=self.model,
        )
        history[:] = json.loads(compressed_json)
        
        effective_root = allowed_root if allowed_root is not None else self.allowed_root
        context = ToolContext(
            allowed_doc_ids=allowed_doc_ids,
            allowed_root=effective_root,
        )
        active_tools = self.tools.openai_schemas(context)

        for _ in range(1, self.max_steps + 1):
            resp = await self.client.chat.completions.create(
                model=self.model,
                messages=history,
                tools=active_tools,
            )

            msg = resp.choices[0].message
            assistant_msg: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}

            if msg.tool_calls:
                assistant_msg["tool_calls"] = [tc.model_dump() for tc in msg.tool_calls]
            history.append(assistant_msg)

            if not msg.tool_calls:
                return msg.content or ""

            for tc in msg.tool_calls:
                result = await self.tools.execute(tc.function.name, tc.function.arguments, context)
                history.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": result,
                    }
                )

        return "Đã đạt giới hạn số bước tối đa trước khi hoàn tất câu trả lời."
