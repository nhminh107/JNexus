import json
from dataclasses import dataclass, field
from typing import Literal


@dataclass
class AgentState:
    messages: list[dict] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)

    current_step: int = 0
    total_tokens: int = 0
    tool_calls_count: int = 0
    tool_history: list[tuple[str, str]] = field(default_factory=list)
    loop_detected: bool = False
    judge_calls: int = 0
    verified: bool = False
    feedback: str = ""

    status: Literal[
        "running",
        "completed",
        "stopped",
        "failed"
    ] = "running"

    stop_reason: str | None = None
    last_error: str | None = None

    def detect_loop(self, function: dict) -> bool:
        arguments = function["arguments"]
        try:
            arguments = json.dumps(json.loads(arguments), sort_keys=True)
        except json.JSONDecodeError:
            pass  # The registry handles malformed arguments.
        calls = self.tool_history
        calls.append((function["name"], arguments))
        for size in range(1, len(calls) // 3 + 1):
            if calls[-3 * size:] == calls[-size:] * 3:
                self.loop_detected = True
                break
        return self.loop_detected

    def record_tool_result(self, call: dict, result: str) -> None:
        self.messages.append({
            "role": "tool",
            "tool_call_id": call["id"],
            "content": result,
        })

        data = json.loads(result)
        if isinstance(data, dict) and "error" in data:
            self.last_error = data["error"]
        elif call["function"]["name"] in ("search_docs", "get_doc_page"):
            items = data if isinstance(data, list) else [data]
            for item in items:
                source = {"doc_id": item["doc_id"], "page": item["page"]}
                if source not in self.sources:
                    self.sources.append(source)
