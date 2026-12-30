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

    status: Literal[
        "running",
        "completed",
        "stopped",
        "failed"
    ] = "running"

    stop_reason: str | None = None
    last_error: str | None = None

    def record_tool_result(self, call: dict, result: str) -> None:
        self.tool_calls_count += 1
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
