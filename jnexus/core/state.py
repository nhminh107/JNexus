from dataclasses import dataclass, field
from enum import StrEnum
from uuid import uuid4


class Status(StrEnum):
    READY = "ready"
    RUNNING = "running"
    RESPONDED = "responded"
    AWAITING_TOOLS = "awaiting_tools"
    TRUNCATED = "truncated"
    CANCELLED = "cancelled"
    FAILED = "failed"


class ProtocolError(ValueError):
    """Safe diagnostic without request or response data."""


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


@dataclass
class Reply:
    response_id: str | None
    model: str
    message: dict
    finish_reason: str | None
    usage: Usage | None = None
    elapsed: float = 0
    history_index: int = -1


@dataclass(frozen=True)
class Failure:
    kind: str
    detail: str
    http_status: int | None = None


@dataclass
class AgentState:
    instruction: str
    images: tuple[bytes, ...] = ()
    history: list[dict] = field(default_factory=list)
    turns: list[Reply] = field(default_factory=list)
    status: Status = Status.READY
    last_error: Failure | None = None
    session_id: str = field(default_factory=lambda: str(uuid4()))
