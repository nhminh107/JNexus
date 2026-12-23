import argparse
import asyncio
import json
import os
import sys

from .core.model import Options, describe_error, gateway
from .core.state import AgentState, Reply, Status
from .core.turn import run_turn


async def mock_reply(payload: dict) -> Reply:
    text = '{"mock":true}' if payload.get("response_format") else "Phản hồi giả lập JNexus."
    return Reply("mock-local", payload["model"], {"role": "assistant", "content": text}, "stop")


async def run(args: argparse.Namespace) -> int:
    instruction = args.instruction if args.instruction is not None else sys.stdin.read()
    state = AgentState(instruction)
    options = Options(
        model=args.model, reasoning=args.reasoning, max_tokens=args.max_tokens, timeout=args.timeout,
        response_format={"type": "json_object"} if args.json else None,
    )
    try:
        if args.mock:
            reply = await run_turn(state, mock_reply, "mock/v-swift,mock/v-flash,mock/v-pro", options)
        else:
            async with gateway(os.getenv("VNPTAI_BASE_URL"), os.getenv("VNPTAI_API_KEY")) as complete:
                reply = await run_turn(state, complete, os.getenv("VNPTAI_MODELS", ""), options)
    except Exception as error:
        failure = state.last_error or describe_error(error)
        print(f"{failure.kind} {failure.http_status or ''} {failure.detail}", file=sys.stderr)
        return 1
    print(json.dumps({
        "status": state.status, "model": reply.model, "response_id": reply.response_id,
        "finish_reason": reply.finish_reason, "elapsed_seconds": round(reply.elapsed, 3),
        "usage": vars(reply.usage) if reply.usage else None,
    }), file=sys.stderr)
    if state.status == Status.RESPONDED:
        print(reply.message["content"])
        return 0
    if state.status == Status.AWAITING_TOOLS:
        print(json.dumps(reply.message["tool_calls"], ensure_ascii=False))
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description="JNexus · gọi model một lượt, không chạy công cụ.")
    parser.add_argument("instruction", nargs="?", help="Đề bài (mặc định đọc stdin)")
    parser.add_argument("--model", help="Tên đầy đủ hoặc v-swift, v-flash, v-pro")
    parser.add_argument("--reasoning", default="off", choices=["off", "on", "low", "medium", "xhigh"])
    parser.add_argument("--max-tokens", type=int)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--json", action="store_true", help="Yêu cầu kết quả JSON object")
    parser.add_argument("--mock", action="store_true", help="Phản hồi giả lập, không gọi gateway")
    try:
        return asyncio.run(run(parser.parse_args()))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
