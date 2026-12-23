import asyncio
import json
import signal
import subprocess
import sys
from io import BytesIO
from unittest.mock import AsyncMock

import openai
import pytest
from openai import AsyncOpenAI, BadRequestError, InternalServerError, RateLimitError
from PIL import Image

from jnexus.context import build_messages, image_part
from jnexus.model import Options, gateway, request_payload
from jnexus.state import AgentState, ProtocolError, Reply, Status, Usage
from jnexus.turn import run_turn


MODELS = "team/v-swift,team/v-pro,team/v-flash"


def reply(text="42", reason="stop", **fields):
    message = {"role": "assistant", "content": text, **fields}
    return Reply("answer-id", "team/v-swift", message, reason, Usage(10, 2, 12))


def call(call_id="tool-id", arguments='{"code":"ABC"}'):
    return {"id": call_id, "type": "function", "function": {"name": "lookup", "arguments": arguments}}


@pytest.mark.parametrize("model,level", [
    ("v-flash", "off"), ("v-flash", "on"), ("v-swift", "off"), ("v-swift", "on"),
    ("v-pro", "off"), ("v-pro", "low"), ("v-pro", "medium"), ("v-pro", "xhigh"),
])
def test_model_payload(model, level):
    payload = request_payload([], MODELS, Options(model, level))
    assert payload["model"] == "team/" + model
    assert payload["stream"] is False and payload["n"] == 1
    assert payload["max_tokens"] == (2048 if level == "off" else 8192)
    assert payload["timeout"] == 120 and "tools" not in payload
    if model == "v-pro":
        assert "extra_body" not in payload
        assert payload.get("reasoning_effort", "off") == level
    else:
        assert "reasoning_effort" not in payload
        assert payload["extra_body"]["chat_template_kwargs"]["enable_thinking"] == (level == "on")


@pytest.mark.parametrize("options", [
    Options("v-pro", "high"), Options("v-pro", "minimal"), Options("v-pro", "max"),
    Options("v-flash", "medium"), Options("outside/v-flash"), Options(timeout=0),
    Options(tool_choice="required"),
])
def test_bad_options_do_not_reach_gateway(options):
    complete = AsyncMock()
    with pytest.raises(ProtocolError):
        asyncio.run(run_turn(AgentState("test"), complete, MODELS, options))
    complete.assert_not_called()


def test_context_is_repeatable_and_checks_images():
    buf = BytesIO()
    Image.new("RGB", (1280, 800), "red").save(buf, format="PNG")
    data = buf.getvalue()
    state = AgentState("Không sửa\n  tệp gốc.\n", (data, data))
    messages = build_messages(state)
    assert messages == build_messages(state)
    assert state.history == []
    assert [m["role"] for m in messages] == ["system", "user"]
    text, part = messages[1]["content"]
    assert text["text"] == state.instruction
    assert part["image_url"]["url"].startswith("data:image/png;base64,")
    with pytest.warns(UserWarning):
        request_payload(messages, MODELS, Options(max_tokens=63500))
    request_payload(messages, MODELS, Options("v-flash", max_tokens=63500))
    assert messages == build_messages(state)
    with pytest.raises(OSError):
        image_part(b"not an image")


def test_tool_history_requires_one_result_per_id():
    state = AgentState("tra cứu")
    response = reply(None, "tool_calls", tool_calls=[call(), call("second")])
    asyncio.run(run_turn(state, AsyncMock(return_value=response), MODELS))
    assert state.status == Status.AWAITING_TOOLS
    assert state.history[0]["content"] is None
    assert response.response_id != state.history[0]["tool_calls"][0]["id"]
    result = {"role": "tool", "tool_call_id": "second", "content": "ok"}
    state.history.append(result)
    with pytest.raises(ProtocolError):
        build_messages(state)
    state.history.append(dict(result, tool_call_id="tool-id"))
    assert build_messages(state)[2:] == state.history
    state.history.append(result)
    with pytest.raises(ProtocolError):
        build_messages(state)


def test_length_takes_precedence_over_partial_command():
    state = AgentState("task")
    response = reply(None, "length", tool_calls=[call(arguments="{")])
    asyncio.run(run_turn(state, AsyncMock(return_value=response), MODELS))
    assert state.status == Status.TRUNCATED
    assert len(state.turns) == 1 and state.turns[0].history_index == 0


def test_repeated_id_rejected_before_return_to_caller():
    state = AgentState("task")
    first = reply(None, "tool_calls", tool_calls=[call("old")])
    asyncio.run(run_turn(state, AsyncMock(return_value=first), MODELS))
    state.history.append({"role": "tool", "tool_call_id": "old", "content": "ok"})
    duplicate = reply(None, "tool_calls", tool_calls=[call("new"), call("old")])
    with pytest.raises(ProtocolError):
        asyncio.run(run_turn(state, AsyncMock(return_value=duplicate), MODELS))
    assert state.status == Status.FAILED and state.turns[-1] is duplicate


@pytest.mark.parametrize("response", [
    reply(""), reply(None, "tool_calls"), reply(None, "tool_calls", tool_calls=[call(arguments="{")]),
    reply(None, "tool_calls", tool_calls=[call(), call()]),
    Reply(None, "team/v-pro", {"role": "assistant", "content": "ok"}, "stop"),
])
def test_invalid_reply_still_recorded(response):
    state = AgentState("task")
    with pytest.raises(ProtocolError):
        asyncio.run(run_turn(state, AsyncMock(return_value=response), MODELS))
    assert state.status == Status.FAILED
    assert state.turns == [response] and state.history == [response.message]


def test_structured_output():
    fmt = {"type": "json_schema", "json_schema": {"name": "result", "schema": {
        "type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"],
    }}}
    options = Options(response_format=fmt)
    for text in ('{"x":"1"}', "missing", "{}"):
        with pytest.raises(ProtocolError):
            asyncio.run(run_turn(AgentState("JSON"), AsyncMock(return_value=reply(text)), MODELS, options))
    valid = reply('{"x":1}')
    assert asyncio.run(run_turn(AgentState("JSON"), AsyncMock(return_value=valid), MODELS, options)) is valid


def test_cli_interrupt(monkeypatch, capsys):
    from jnexus import __main__ as cli

    async def interrupt(payload):
        signal.raise_signal(signal.SIGINT)
        await asyncio.sleep(0)

    monkeypatch.setattr(cli, "mock_reply", interrupt)
    monkeypatch.setattr(sys, "argv", ["jnexus", "--mock", "đề"])
    original = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        assert cli.main() == 130
    finally:
        signal.signal(signal.SIGINT, original)
    assert not capsys.readouterr().out


def test_cancel_one_task_in_parallel():
    async def scenario():
        a, b = AgentState("A"), AgentState("B")
        started = asyncio.Event()

        async def blocked(payload):
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(run_turn(a, blocked, MODELS))
        await started.wait()
        with pytest.raises(ProtocolError):
            await run_turn(a, blocked, MODELS)
        assert a.status == Status.RUNNING
        other = asyncio.create_task(run_turn(b, AsyncMock(return_value=reply()), MODELS))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await other
        assert a.status == Status.CANCELLED and not a.history and not a.turns
        assert b.status == Status.RESPONDED and len(b.turns) == 1
        assert b.turns[0].usage.total_tokens == 12
        assert b.turns[0].response_id == "answer-id"

    asyncio.run(scenario())


def test_timeout():
    state = AgentState("task")
    with pytest.raises(TimeoutError):
        asyncio.run(run_turn(state, lambda _: asyncio.sleep(5), MODELS, Options(timeout=0.01)))
    assert state.last_error.kind == "TimeoutError" and not state.turns


@pytest.mark.parametrize("code,expected", [
    (400, BadRequestError), (429, RateLimitError), (500, InternalServerError),
])
def test_sdk_error_type_and_redaction(monkeypatch, code, expected):
    if openai.__version__.startswith("3."):
        import httpx2 as httpx
    else:
        import httpx

    calls = []

    # Avoid SDK platform discovery on a worker thread in the offline sandbox.
    def client(**kwargs):
        instance = AsyncOpenAI(**kwargs)
        instance._platform = "Linux"
        return instance

    async def send(self, request, **kwargs):
        calls.append(json.loads(request.content))
        return httpx.Response(code, request=request, json={"error": {"message": "context secret-test"}})

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr("jnexus.model.AsyncOpenAI", client)
    state = AgentState("đề bài")

    async def scenario():
        async with gateway("https://test.invalid/v1", "secret-test") as complete:
            await run_turn(state, complete, MODELS)

    with pytest.raises(expected) as caught:
        asyncio.run(scenario())
    assert "secret-test" not in str(caught.value)
    assert len(calls) == 1 and calls[0]["model"] == "team/v-swift"
    assert state.last_error.http_status == code and not state.turns
    assert "secret-test" not in repr(state.last_error)
    if code == 400:
        assert "ngữ cảnh" in state.last_error.detail


def test_cli_stdin():
    result = subprocess.run(
        [sys.executable, "-m", "jnexus", "--mock", "--json"], text=True,
        input="Xin chào", capture_output=True, check=True, timeout=15,
    )
    assert json.loads(result.stdout) == {"mock": True}
    assert json.loads(result.stderr)["response_id"] == "mock-local"
