import json
import os
import re
from pathlib import Path
from uuid import uuid4

from harbor.agents.base import AgentCapabilities, BaseAgent
from harbor.agents.terminus_2.terminus_2 import Terminus2
from harbor.models.agent.context import AgentContext, ModelUsage
from harbor.models.trajectories.agent import Agent
from harbor.models.trajectories.metrics import Metrics
from harbor.models.trajectories.observation import Observation
from harbor.models.trajectories.observation_result import ObservationResult
from harbor.models.trajectories.step import Step
from harbor.models.trajectories.tool_call import ToolCall
from harbor.models.trajectories.trajectory import Trajectory

from . import __version__
from .core.model import Options, gateway
from .core.state import AgentState, Failure, ProtocolError, Reply, Status
from .core.turn import parse_object, run_turn
from .tools import workspace_tools
from .workspace.reader import ReaderUnavailable


def observation(messages: list[dict]) -> Observation | None:
    results = []
    for message in messages:
        if message["role"] != "tool":
            continue
        content = message["content"]
        if isinstance(content, list):
            content = " ".join(p["text"] for p in content if p["type"] == "text")
        results.append(ObservationResult(
            source_call_id=message["tool_call_id"],
            content=content[:512],
            extra={"length": len(content), "truncated": len(content) > 512},
        ))
    return Observation(results=results) if results else None


def agent_step(index: int, reply: Reply, results: list[dict]) -> Step:
    extra = {
        "response_id": reply.response_id,
        "finish_reason": reply.finish_reason,
        "elapsed_seconds": reply.elapsed,
    }
    calls = []
    for call in reply.message.get("tool_calls", []):
        if reply.finish_reason == "length":
            extra.setdefault("partial_tool_calls", []).append(call)
            continue
        fn = call.get("function") or {}
        try:
            arguments = parse_object(fn.get("arguments"))
        except ProtocolError:
            extra.setdefault("invalid_tool_calls", []).append(call)
            continue
        if not call.get("id") or not fn.get("name"):
            extra.setdefault("invalid_tool_calls", []).append(call)
            continue
        calls.append(ToolCall(tool_call_id=call["id"], function_name=fn["name"], arguments=arguments))
    usage = reply.usage
    return Step(
        step_id=index, source="agent", model_name=reply.model,
        message=reply.message.get("content") or "", tool_calls=calls or None, extra=extra,
        observation=observation(results),
        metrics=Metrics(
            prompt_tokens=usage.prompt_tokens, completion_tokens=usage.completion_tokens
        ) if usage else None,
    )


def redact(value, key: str):
    if isinstance(value, str):
        text = re.sub(r'(?i)\b(authorization|cookie|set-cookie)\s*:[^\r\n]*', "[REDACTED]", value)
        text = re.sub(r'data:image/[^;\s]+;base64,[A-Za-z0-9+/=]+', "[IMAGE]", text)
        return text.replace(key, "[REDACTED]")
    if isinstance(value, list):
        return [redact(item, key) for item in value]
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if k.lower() in {"authorization", "cookie", "set-cookie", "api_key"}
            else redact(v, key) for k, v in value.items()
        }
    return value


def write_trajectory(directory: Path, state: AgentState, key: str) -> None:
    steps = [Step(step_id=1, source="user", message=state.instruction)]
    for i, reply in enumerate(state.turns):
        end = state.turns[i + 1].history_index if i + 1 < len(state.turns) else len(state.history)
        steps.append(agent_step(i + 2, reply, state.history[reply.history_index + 1:end]))
    trajectory = Trajectory(
        session_id=state.session_id, agent=Agent(name=JNexusAgent.name(), version=__version__),
        steps=steps, extra={"status": state.status.value},
    )
    data = redact(trajectory.model_dump(mode="json", exclude_none=True), key)
    directory.mkdir(exist_ok=True, parents=True)
    temp = directory / "trajectory.json.tmp"
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temp.replace(directory / "trajectory.json")
    finally:
        temp.unlink(missing_ok=True)


def update_context(context: AgentContext, state: AgentState) -> None:
    # Recompute from replies so checkpointing a tool result never counts tokens twice.
    by_model = {}
    for reply in state.turns:
        if reply.usage is None:
            continue
        totals = by_model.setdefault(reply.model, ModelUsage())
        totals.n_input_tokens += reply.usage.prompt_tokens
        totals.n_output_tokens += reply.usage.completion_tokens
    context.model_usage = by_model or None
    if by_model:
        context.n_input_tokens = sum(m.n_input_tokens for m in by_model.values())
        context.n_output_tokens = sum(m.n_output_tokens for m in by_model.values())
    context.metadata = {**(context.metadata or {}), "status": state.status.value}
    if any(reply.usage is None for reply in state.turns):
        context.metadata["usage_incomplete"] = True


class JNexusAgent(BaseAgent):
    MODEL_CONNECTION = Terminus2.MODEL_CONNECTION
    capabilities = AgentCapabilities(base_url=True)

    @staticmethod
    def name() -> str:
        return "jnexus"

    def version(self) -> str:
        return __version__

    async def setup(self, environment) -> None:
        if environment is not None:
            self.reader_path = f"/tmp/jnexus-reader-{uuid4().hex}"
            await environment.upload_file(
                Path(__file__).parents[1] / "build" / "jnexus-reader", self.reader_path
            )

    async def run(self, instruction: str, environment, context: AgentContext) -> None:
        state = AgentState(instruction)
        connection = self.model_connection
        models = os.environ.get("VNPTAI_MODELS", "")
        async with gateway(connection.resolved_base_url, connection.api_key) as complete:
            try:
                tools = ()
                if environment is not None:
                    try:
                        registry = await workspace_tools(instruction, environment.exec, self.reader_path)
                        tools = registry.declarations()
                    except ReaderUnavailable:
                        context.metadata = {**(context.metadata or {}), "reader_error": "probe_failed"}
                options = Options(model=connection.model_id, tools=tools)
                await run_turn(state, complete, models, options)
            finally:
                update_context(context, state)
                try:
                    write_trajectory(self.logs_dir, state, connection.api_key)
                except OSError as error:
                    if state.status in (Status.CANCELLED, Status.FAILED):
                        # Preserve cancellation or a gateway error that Harbor can retry.
                        context.metadata["trajectory_error"] = type(error).__name__
                    else:
                        state.status = Status.FAILED
                        state.last_error = Failure(type(error).__name__, "Không ghi được trajectory.")
                        context.metadata["status"] = state.status.value
                        raise
