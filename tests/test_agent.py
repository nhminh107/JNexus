import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("harbor")

from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.trajectory import Trajectory

from jnexus.agent import JNexusAgent
from jnexus.state import ProtocolError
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
