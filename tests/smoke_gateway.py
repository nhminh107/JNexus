"""Opt-in VNPT check. Run manually with python -m tests.smoke_gateway."""

import asyncio
import json
import os
from io import BytesIO

from PIL import Image

from jnexus.model import Options, describe_error, gateway
from jnexus.state import AgentState, Status
from jnexus.turn import run_turn


async def main() -> int:
    image = BytesIO()
    Image.new("RGB", (160, 160), "red").save(image, format="PNG")
    tool = {"type": "function", "function": {
        "name": "lookup", "description": "Tra mã thử nghiệm",
        "parameters": {"type": "object", "properties": {"code": {"type": "string"}},
                       "required": ["code"]},
    }}
    models = os.environ["VNPTAI_MODELS"]
    failures = 0
    async with gateway(os.environ["VNPTAI_BASE_URL"], os.environ["VNPTAI_API_KEY"]) as complete:
        for model in ("v-swift", "v-flash", "v-pro"):
            for case, state, options in [
                ("text", AgentState('Trả về JSON object có một trường total bằng 17 + 25, kiểu số.'),
                 Options(model, max_tokens=128, response_format={"type": "json_object"})),
                ("image", AgentState("Màu chủ đạo của ảnh là gì? Chỉ ghi tên màu.", (image.getvalue(),)),
                 Options(model, max_tokens=128)),
                ("tool", AgentState("Gọi công cụ lookup một lần với code là ABC."),
                 Options(model, max_tokens=128, tools=(tool,), tool_choice="required")),
            ]:
                result = {"model": model, "case": case, "reasoning": options.reasoning, "ok": False}
                try:
                    reply = await run_turn(state, complete, models, options)
                    if case == "tool":
                        calls = reply.message.get("tool_calls", [])
                        result["ok"] = (
                            state.status == Status.AWAITING_TOOLS and len(calls) == 1
                            and calls[0]["function"]["name"] == "lookup"
                            and json.loads(calls[0]["function"]["arguments"]) == {"code": "ABC"}
                        )
                    elif state.status == Status.RESPONDED:
                        text = reply.message["content"]
                        if case == "text":
                            result["ok"] = json.loads(text) == {"total": 42}
                        else:
                            result["ok"] = text.lower().strip(" .\n") in ("đỏ", "màu đỏ", "red")
                except Exception as error:
                    result["error"] = vars(describe_error(error))
                if state.turns:
                    reply = state.turns[-1]
                    result.update(response_id=reply.response_id, seconds=round(reply.elapsed, 3),
                                  usage=vars(reply.usage) if reply.usage else None,
                                  finish_reason=reply.finish_reason)
                print(json.dumps(result, ensure_ascii=False), flush=True)
                failures += not result["ok"]
                if result.get("error", {}).get("http_status") in (401, 403, 429):
                    return 1
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
