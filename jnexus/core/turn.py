import asyncio
import json
from collections.abc import Awaitable, Callable
from time import perf_counter

from .context import build_messages
from .model import Options, describe_error, request_payload
from .state import AgentState, ProtocolError, Reply, Status


def _reject_nonfinite(value: str):
    raise ValueError(value)


def parse_json(raw: str):
    try:
        return json.loads(raw, parse_constant=_reject_nonfinite)
    except (TypeError, ValueError):
        raise ProtocolError("JSON không hợp lệ.") from None


def parse_object(raw: str) -> dict:
    data = parse_json(raw)
    if not isinstance(data, dict):
        raise ProtocolError("Cần một JSON object.")
    return data


def classify(reply: Reply, options: Options, previous_ids: set[str] | None = None) -> Status:
    if not reply.response_id or not reply.response_id.strip() or not reply.model:
        raise ProtocolError("Phản hồi thiếu ID hoặc model.")
    if reply.finish_reason == "length":
        return Status.TRUNCATED
    calls = reply.message.get("tool_calls") or []
    if calls and reply.finish_reason in ("tool_calls", "stop"):
        ids = set(previous_ids or ())
        for call in calls:
            fn = call.get("function") or {}
            call_id = call.get("id")
            if (call.get("type") != "function" or not isinstance(call_id, str)
                    or not call_id.strip() or call_id in ids or not fn.get("name")):
                raise ProtocolError("Yêu cầu công cụ thiếu tên hoặc ID không hợp lệ.")
            ids.add(call_id)
            parse_object(fn.get("arguments"))
        return Status.AWAITING_TOOLS
    content = reply.message.get("content")
    if reply.finish_reason != "stop" or not isinstance(content, str) or not content.strip():
        raise ProtocolError("Phản hồi rỗng hoặc lý do dừng không hợp lệ.")
    if options.tool_choice == "required":
        raise ProtocolError("Model không trả yêu cầu công cụ bắt buộc.")
    fmt = options.response_format or {}
    if fmt.get("type") == "json_object":
        parse_object(content)
    elif fmt.get("type") == "json_schema":
        from jsonschema import Draft202012Validator
        from referencing import Registry

        schema = fmt["json_schema"]["schema"]
        # An empty registry prevents resolution of external URLs in a schema.
        validator = Draft202012Validator(schema, registry=Registry())
        if not validator.is_valid(parse_json(content)):
            raise ProtocolError("Kết quả không khớp JSON schema.")
    return Status.RESPONDED


async def run_turn(
    state: AgentState,
    complete: Callable[[dict], Awaitable[Reply]],
    models: str,
    options: Options = Options(),
) -> Reply:
    if state.status == Status.RUNNING:
        raise ProtocolError("Nhiệm vụ này đang chạy.")
    state.status = Status.RUNNING
    state.last_error = None
    try:
        payload = request_payload(build_messages(state), models, options)
        start = perf_counter()
        async with asyncio.timeout(options.timeout):
            reply = await complete(payload)
        reply.elapsed = perf_counter() - start
        reply.history_index = len(state.history)
        state.history.append(reply.message)
        state.turns.append(reply)
        previous_ids = {
            call["id"] for message in payload["messages"] if message["role"] == "assistant"
            for call in message.get("tool_calls") or []
        }
        state.status = classify(reply, options, previous_ids)
        return reply
    except asyncio.CancelledError:
        state.status = Status.CANCELLED
        raise
    except Exception as error:
        state.status = Status.FAILED
        state.last_error = describe_error(error)
        raise
