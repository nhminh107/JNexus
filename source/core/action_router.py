from typing import Literal

from source.core.state import AgentState


def next_action(state: AgentState, max_steps: int) -> Literal["model", "tools", "finish", "stop"]:
    # Giải quyết phản hồi cuối cùng trước khi kiểm tra ngân sách gọi model tiếp theo.
    last = state.messages[-1]
    if last["role"] == "assistant":
        if last.get("tool_calls"):
            return "tools"
        state.status = "completed"
        state.stop_reason = "final_answer"
        return "finish"

    if state.current_step >= max_steps:
        state.status = "stopped"
        state.stop_reason = "max_steps"
        return "stop"

    return "model"
