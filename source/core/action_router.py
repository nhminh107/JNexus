from typing import Literal

from source.core.state import AgentState


def next_action(state: AgentState, max_steps: int) -> Literal["model", "tools", "verify", "finish", "stop"]:
    if state.loop_detected:
        state.status = "stopped"
        state.stop_reason = "loop_detected"
        return "stop"

    # Giải quyết phản hồi cuối cùng trước khi kiểm tra ngân sách gọi model tiếp theo.
    last = state.messages[-1]
    if last["role"] == "assistant":
        if last.get("tool_calls"):
            return "tools"
        if not state.verified:
            return "verify"
        state.status = "completed"
        state.stop_reason = "final_answer"
        return "finish"

    # Cho phép sửa một lần, kể cả khi còn nhiều bước gọi công cụ.
    if state.judge_calls >= 2:
        state.status = "stopped"
        state.stop_reason = "verification_failed"
        return "stop"

    if state.current_step >= max_steps:
        state.status = "stopped"
        state.stop_reason = "max_steps"
        return "stop"

    return "model"
