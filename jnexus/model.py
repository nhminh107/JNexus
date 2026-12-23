from contextlib import asynccontextmanager
from dataclasses import dataclass
from math import isfinite

from openai import APIError, AsyncOpenAI

from .context import check_size
from .state import Failure, ProtocolError, Reply, Usage


@dataclass(frozen=True)
class Options:
    model: str | None = None
    reasoning: str = "off"
    max_tokens: int | None = None
    timeout: float = 120
    response_format: dict | None = None
    tools: tuple[dict, ...] = ()
    tool_choice: str = "auto"


def request_payload(messages: list[dict], models: str, options: Options) -> dict:
    names = [name.strip() for name in models.split(",") if name.strip()]
    if not names:
        raise ProtocolError("Thiếu VNPTAI_MODELS.")
    selected = options.model or names[0]
    matches = [name for name in names if selected in (name, name.split("/")[-1])]
    if len(matches) != 1:
        raise ProtocolError("Model không thuộc danh sách được cấp hoặc tên không rõ ràng.")
    model = matches[0]
    family = model.split("/")[-1]
    reasoning = options.reasoning
    tokens = options.max_tokens
    if tokens is None:
        tokens = 2048 if reasoning == "off" else 8192
    if tokens < 1 or options.timeout <= 0 or not isfinite(options.timeout):
        raise ProtocolError("max_tokens và timeout phải dương, hữu hạn.")
    payload = {
        "model": model, "messages": messages, "stream": False, "n": 1,
        "max_tokens": tokens, "timeout": options.timeout,
    }
    if family == "v-pro":
        if reasoning not in ("off", "low", "medium", "xhigh"):
            raise ProtocolError("V Pro chỉ hỗ trợ off, low, medium, xhigh.")
        if reasoning != "off":
            payload["reasoning_effort"] = reasoning
    elif family in ("v-swift", "v-flash"):
        if reasoning not in ("off", "on"):
            raise ProtocolError("V Flash và V Swift chỉ hỗ trợ off, on.")
        payload["extra_body"] = {"chat_template_kwargs": {"enable_thinking": reasoning == "on"}}
    else:
        raise ProtocolError("Chưa hỗ trợ model này.")
    if options.response_format:
        payload["response_format"] = options.response_format
    if options.tool_choice == "required" and not options.tools:
        raise ProtocolError("Chưa khai báo công cụ bắt buộc.")
    if options.tools:
        payload.update(tools=list(options.tools), tool_choice=options.tool_choice)
    check_size(messages, list(options.tools), tokens, 128_000 if family == "v-flash" else 64_000)
    return payload


def describe_error(error: Exception) -> Failure:
    status = getattr(error, "status_code", None)
    detail = "Không hoàn tất được lượt gọi."
    if isinstance(error, ProtocolError):
        detail = str(error)
    elif isinstance(error, TimeoutError):
        detail = "Hết thời gian chờ phản hồi."
    elif isinstance(error, APIError):
        message = str(error).lower()
        if status == 400 and any(k in message for k in ("context", "ngữ cảnh", "too long")):
            detail = "Vượt giới hạn ngữ cảnh."
        elif status == 500 and any(k in message for k in ("invalid", "parameter", "tham số")):
            detail = "Gateway báo tham số không hợp lệ."
        else:
            detail = "Lỗi gọi gateway VNPT."
    return Failure(type(error).__name__, detail, status)


@asynccontextmanager
async def gateway(base_url: str, api_key: str):
    if not base_url or not api_key:
        raise ProtocolError("Thiếu cấu hình kết nối VNPT.")
    async with AsyncOpenAI(base_url=base_url, api_key=api_key, max_retries=0) as client:
        async def complete(payload: dict) -> Reply:
            try:
                response = await client.chat.completions.create(**payload)
            except APIError as error:
                # Harbor records exception text and uses the original class for retry.
                error.message = describe_error(error).detail
                error.args = (error.message,)
                raise error from None
            choice = response.choices[0] if response.choices else None
            message = choice.message if choice else None
            assistant = {"role": "assistant", "content": message.content if message else None}
            if message and message.tool_calls:
                assistant["tool_calls"] = [
                    call.model_dump(exclude_none=True) for call in message.tool_calls
                ]
            usage = response.usage
            return Reply(
                response.id, response.model, assistant, choice.finish_reason if choice else None,
                Usage(usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) if usage else None,
            )

        yield complete
