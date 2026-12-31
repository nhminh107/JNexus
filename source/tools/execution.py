import asyncio
from contextlib import suppress
import os
from pathlib import Path
import signal
import sys

from pydantic import BaseModel, ConfigDict, Field

from source.tools.registry import default_registry, tool

MAX_OUTPUT_BYTES = 8192
DEFAULT_TIMEOUT = 120


class ExecutionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timeout: float = Field(
        default=DEFAULT_TIMEOUT, gt=0, allow_inf_nan=False, strict=True,
        description="Thời gian tối đa cho lần chạy này, tính bằng giây.",
    )


class RunPythonInput(ExecutionInput):
    code: str = Field(min_length=1, pattern=r"\S")


class RunBashInput(ExecutionInput):
    command: str = Field(min_length=1, pattern=r"\S")


class ExecutionResult(BaseModel):
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool


async def _capture(stream: asyncio.StreamReader) -> tuple[str, bool]:
    # Continue draining after the limit so a full pipe cannot block the child.
    data = bytearray()
    while chunk := await stream.read(65536):
        data.extend(chunk[:MAX_OUTPUT_BYTES + 1 - len(data)])
    return data[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace"), len(data) > MAX_OUTPUT_BYTES


async def _run(execution_root: str | Path | None, *args: str) -> ExecutionResult:
    if not execution_root:
        raise PermissionError("Backend chưa cấp quyền thực thi lệnh.")
    root = Path(execution_root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Không tìm thấy thư mục thực thi: {root}")

    process = await asyncio.create_subprocess_exec(
        *args,
        cwd=root,
        env={"PATH": f"{Path(sys.executable).parent}:{os.defpath}", "LANG": "C.UTF-8"},
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    stdout = asyncio.create_task(_capture(process.stdout))
    stderr = asyncio.create_task(_capture(process.stderr))
    try:
        exit_code = await process.wait()
    finally:
        # Timeouts cancel this coroutine. Stop the whole process group.
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        async with asyncio.timeout(1):
            await process.wait()
            (out, out_cut), (err, err_cut) = await asyncio.gather(stdout, stderr)
    return ExecutionResult(exit_code=exit_code, stdout=out, stderr=err, truncated=out_cut or err_cut)


@tool(args_schema=RunPythonInput, read_only=False, max_retries=0, timeout_seconds=None)
async def run_python(
    code: str, timeout: float = DEFAULT_TIMEOUT, *, execution_root: str | Path | None,
) -> ExecutionResult:
    """Chạy mã Python trong tiến trình mới, dùng print để xuất kết quả. Tùy chỉnh timeout theo giây, mặc định 120."""
    async with asyncio.timeout(timeout):
        return await _run(execution_root, sys.executable, "-u", "-c", code)


@tool(args_schema=RunBashInput, read_only=False, max_retries=0, timeout_seconds=None)
async def run_bash(
    command: str, timeout: float = DEFAULT_TIMEOUT, *, execution_root: str | Path | None,
) -> ExecutionResult:
    """Chạy lệnh Bash hoặc pipeline trong thư mục do backend chọn. Tùy chỉnh timeout theo giây, mặc định 120."""
    async with asyncio.timeout(timeout):
        return await _run(execution_root, "/bin/bash", "--noprofile", "--norc", "-c", command)


def run_python_tool_spec() -> dict:
    return default_registry.get_spec("run_python")


def run_bash_tool_spec() -> dict:
    return default_registry.get_spec("run_bash")
