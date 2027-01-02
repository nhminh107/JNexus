from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from source.tools.registry import default_registry, tool
from source.tools.sandbox import ExecutionResult, ExecutionSession

DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 300


class ExecutionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timeout: float = Field(
        default=DEFAULT_TIMEOUT, gt=0, le=MAX_TIMEOUT, allow_inf_nan=False, strict=True,
        description=f"Thời gian tối đa cho lần chạy này, tính bằng giây (tối đa {MAX_TIMEOUT}).",
    )


class RunPythonInput(ExecutionInput):
    code: str = Field(min_length=1, pattern=r"\S")


class RunBashInput(ExecutionInput):
    command: str = Field(min_length=1, pattern=r"\S")


async def _run(kind, code, timeout, execution_root, session):
    if not execution_root:
        raise PermissionError("Backend chưa cấp quyền thực thi lệnh.")
    if session is not None:
        if session.root != Path(execution_root).resolve():
            raise PermissionError("Thư mục dữ liệu không thuộc phiên này.")
        return await session.run(kind, code, timeout)

    temporary = ExecutionSession(execution_root)
    try:
        return await temporary.run(kind, code, timeout)
    finally:
        await temporary.close()


@tool(args_schema=RunPythonInput, read_only=False, max_retries=0, timeout_seconds=None)
async def run_python(
    code: str, timeout: float = DEFAULT_TIMEOUT, *, execution_root: str | Path | None,
    session: ExecutionSession | None = None,
) -> ExecutionResult:
    """Chạy mã Python trong Docker (có sẵn pandas, numpy, scipy, duckdb, matplotlib, seaborn, openpyxl, pyarrow), giữ biến giữa các lần gọi cùng phiên, dùng print để xuất kết quả và lưu biểu đồ hoặc tệp kết quả vào thư mục outputs/. Tùy chỉnh timeout theo giây, mặc định 120, tối đa 300."""
    return await _run("python", code, timeout, execution_root, session)


@tool(args_schema=RunBashInput, read_only=False, max_retries=0, timeout_seconds=None)
async def run_bash(
    command: str, timeout: float = DEFAULT_TIMEOUT, *, execution_root: str | Path | None,
    session: ExecutionSession | None = None,
) -> ExecutionResult:
    """Chạy lệnh Bash hoặc pipeline trong Docker, dùng chung tệp và thư mục outputs/ với Python. Tùy chỉnh timeout theo giây, mặc định 120, tối đa 300."""
    return await _run("bash", command, timeout, execution_root, session)


def run_python_tool_spec() -> dict:
    return default_registry.get_spec("run_python")


def run_bash_tool_spec() -> dict:
    return default_registry.get_spec("run_bash")
