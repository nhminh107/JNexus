import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("harbor")

from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.trajectory import Trajectory

from jnexus.agent import JNexusAgent, update_context, write_trajectory
from jnexus.core.state import AgentState, ProtocolError, Usage
from jnexus.core.turn import run_turn
from tests.test_core import MODELS, call, reply


@pytest.fixture
def harness(tmp_path, monkeypatch):
    key = "fake-secret-test"
    monkeypatch.setenv("VNPTAI_MODELS", MODELS)
    complete = AsyncMock()

    @asynccontextmanager
    async def fake_gateway(base_url, api_key):
        assert api_key == key and base_url == "https://test.invalid/v1"
        yield complete

    monkeypatch.setattr("jnexus.agent.gateway", fake_gateway)
    agent = JNexusAgent(
        logs_dir=tmp_path, model_name="openai/team/v-swift", base_url="https://test.invalid/v1",
        model_api_format="openai_chat_completions", model_api_key_name="VNPTAI_API_KEY",
        extra_env={"VNPTAI_API_KEY": key},
    )
    asyncio.run(agent.setup(None))
    return agent, complete, AgentContext(), tmp_path / "trajectory.json"


def test_harbor_atif(harness):
    agent, complete, context, path = harness
    complete.return_value = reply("42")
    asyncio.run(agent.run("17+25", None, context))
    payload = complete.call_args.args[0]
    assert payload["model"] == "team/v-swift" and payload["messages"][1]["content"] == "17+25"
    trajectory = Trajectory.model_validate_json(path.read_bytes())
    assert trajectory.agent.name == "jnexus"
    step = trajectory.steps[-1]
    assert step.message == "42" and step.extra["response_id"] == "answer-id"
    assert context.n_input_tokens == step.metrics.prompt_tokens == 10
    assert context.model_usage[step.model_name].n_output_tokens == step.metrics.completion_tokens == 2
    assert context.metadata["status"] == "responded"


@pytest.mark.parametrize("available", [True, False])
def test_harbor_reader_setup_and_declarations(harness, available):
    agent, complete, context, _ = harness
    environment = AsyncMock()
    environment.exec.return_value = SimpleNamespace(
        return_code=0, stdout='{"ok":true,"data":["read_text","list_dir"]}' if available else "[]"
    )
    asyncio.run(agent.setup(environment))
    local, remote = environment.upload_file.call_args.args
    assert local.name == "jnexus-reader" and remote.startswith("/tmp/jnexus-reader-")
    complete.return_value = reply()
    asyncio.run(agent.run("Đọc /app/files/one.txt", environment, context))
    environment.exec.assert_awaited_once()
    assert environment.exec.call_args.args[0].startswith(remote + " ")
    payload = complete.call_args.args[0]
    if available:
        assert [t["function"]["name"] for t in payload["tools"]] == ["list_dir", "read_text"]
    else:
        assert "tools" not in payload and context.metadata["reader_error"] == "probe_failed"


def test_harbor_redaction_and_tool_calls(harness):
    agent, complete, context, path = harness
    complete.return_value = reply(None, "tool_calls", tool_calls=[call()])
    asyncio.run(agent.run("fake-secret-test\nCookie: session=private\ndata:image/png;base64,aGVsbG8=", None, context))
    data = path.read_text()
    for value in ["fake-secret-test", "session=private", "aGVsbG8="]:
        assert value not in data
    step = Trajectory.model_validate_json(data).steps[-1]
    assert step.message == "" and step.tool_calls[0].arguments == {"code": "ABC"}
    assert step.tool_calls[0].tool_call_id == "tool-id"
    assert context.metadata["status"] == "awaiting_tools"


def test_harbor_records_malformed_response(harness):
    agent, complete, context, path = harness
    complete.return_value = reply(None, "tool_calls", tool_calls=[call(arguments="{")])
    with pytest.raises(ProtocolError):
        asyncio.run(agent.run("test", None, context))
    step = Trajectory.model_validate_json(path.read_bytes()).steps[-1]
    assert step.extra["invalid_tool_calls"][0]["function"]["arguments"] == "{"
    assert context.metadata["status"] == "failed"


def test_failed_replace_preserves_previous_trajectory(harness, monkeypatch):
    agent, complete, context, path = harness
    path.write_text("old")
    complete.return_value = reply()

    def fail(*args):
        raise OSError("test write failure")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="test write failure"):
        asyncio.run(agent.run("test", None, context))
    assert path.read_text() == "old" and not path.with_suffix(".json.tmp").exists()
    assert context.metadata["status"] == "failed"


def test_cancel_does_not_invent_gateway_id(harness):
    agent, complete, context, path = harness
    complete.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(agent.run("test", None, context))
    assert context.metadata["status"] == "cancelled"
    assert "response_id" not in path.read_text() and context.n_input_tokens is None


def test_checkpoint_keeps_session_and_links_observations(tmp_path):
    state = AgentState("read")
    first = reply(None, "tool_calls", tool_calls=[call("a"), call("b")])
    asyncio.run(run_turn(state, AsyncMock(return_value=first), MODELS))
    write_trajectory(tmp_path, state, "fake-key")
    path = tmp_path / "trajectory.json"
    before = Trajectory.model_validate_json(path.read_bytes())
    assert before.steps[-1].observation is None
    state.history.extend([
        {"role": "tool", "tool_call_id": "b", "content": "permission_denied"},
        {"role": "tool", "tool_call_id": "a", "content": [
            {"type": "text", "text": "page 1"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,hidden"}},
        ]},
    ])
    write_trajectory(tmp_path, state, "fake-key")
    after = Trajectory.model_validate_json(path.read_bytes())
    assert before.session_id == after.session_id == state.session_id
    assert AgentState("other").session_id != after.session_id
    assert "hidden" not in path.read_text()
    assert [(r.source_call_id, r.content) for r in after.steps[-1].observation.results] == [
        ("b", "permission_denied"), ("a", "page 1")
    ]


def test_usage_across_models_and_checkpoints():
    state = AgentState("read")
    context = AgentContext()
    for model, usage in [("v-swift", Usage(12, 3, 15)), ("v-pro", Usage(27, 5, 32)),
                         ("v-swift", Usage(33, 2, 35)), ("v-pro", None)]:
        result = reply()
        result.model = model
        result.usage = usage
        asyncio.run(run_turn(state, AsyncMock(return_value=result), MODELS))
        update_context(context, state)
    update_context(context, state)
    assert (context.n_input_tokens, context.n_output_tokens) == (72, 10)
    assert context.model_usage["v-swift"].n_input_tokens == 45
    assert context.model_usage["v-pro"].n_output_tokens == 5
    assert context.metadata["usage_incomplete"]
