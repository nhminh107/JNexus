import asyncio
import base64
from contextlib import suppress
import json
import logging
import os
from pathlib import Path
import stat
import tempfile
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

MAX_OUTPUT_BYTES = 8192
MAX_INPUT_BYTES = 128 * 1024 * 1024
MAX_ARTIFACTS_PER_RUN = 8
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
MAX_TOTAL_ARTIFACT_BYTES = 16 * 1024 * 1024
MAX_WORKER_LINE_BYTES = 32 * 1024 * 1024
DEFAULT_MEMORY_MB = 1024
ALLOWED_INPUT_SUFFIXES = {".csv", ".tsv", ".json", ".jsonl", ".xlsx", ".parquet"}
ALLOWED_OUTPUT_SUFFIXES = {
    ".png", ".svg", ".pdf", ".csv", ".tsv", ".json", ".jsonl", ".xlsx", ".parquet", ".txt", ".md",
}
IMAGE = "jnexus-sandbox:1"


class ExecutionResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool
    artifacts: list[str] = Field(default_factory=list)


class _WorkerArtifact(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str
    data: str


class _WorkerResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool
    files: list[_WorkerArtifact] = Field(default_factory=list)


class ExecutionSession:
    """Backend-owned conversation. Never share an instance between users."""

    def __init__(
        self,
        root: str | Path,
        *,
        idle_seconds: int = 900,
        memory_mb: int = DEFAULT_MEMORY_MB,
        output_dir: str | Path | None = None,
    ):
        if not root or idle_seconds < 1 or memory_mb < 256:
            raise ValueError("Cần thư mục dữ liệu, thời gian chờ dương và RAM tối thiểu 256 MiB.")
        self.root = Path(root).resolve()
        self.idle_seconds = idle_seconds
        self.memory_mb = memory_mb
        self.output_dir: Path | None = Path(output_dir).resolve() if output_dir else None
        self.journal: Path | None = None
        self._lock = asyncio.Lock()
        self._process = None
        self._name = None
        self._idle = None

    def _command(self):
        return [
            "docker", "run", "--rm", "--init", "-i", "--pull=never", "--name", self._name,
            "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--user=65534:65534", "--cpus=1",
            f"--memory={self.memory_mb}m", f"--memory-swap={self.memory_mb}m",
            "--pids-limit=64", "--ulimit=nofile=256:256", "--log-driver=none",
            "--tmpfs=/workspace:rw,nosuid,nodev,noexec,size=256m,uid=65534,gid=65534,mode=0700",
            "--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777",
            IMAGE, str(self.idle_seconds),
        ]

    async def _send(self, payload):
        self._process.stdin.write(json.dumps(payload).encode() + b"\n")
        await self._process.stdin.drain()

    async def _load_inputs(self):
        # Stream copies, never mount the backend directory or follow symlinks.
        remaining = MAX_INPUT_BYTES
        for path in sorted(self.root.iterdir()):
            if path.name.startswith(".") or path.suffix.lower() not in ALLOWED_INPUT_SUFFIXES:
                continue
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    continue
                while True:
                    chunk = file.read(65536)
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ValueError("Dữ liệu đầu vào vượt quá 128 MiB.")
                    await self._send({"kind": "input", "name": path.name,
                                      "data": base64.b64encode(chunk).decode()})
                    if not chunk:
                        break

    async def _start(self):
        if not self.root.is_dir():
            raise FileNotFoundError("Không tìm thấy thư mục dữ liệu của phiên.")
        self._name = "jnexus-" + uuid4().hex
        self._process = await asyncio.create_subprocess_exec(
            *self._command(), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=MAX_WORKER_LINE_BYTES,
        )
        await self._load_inputs()

    async def _stop(self):
        if self._idle:
            self._idle.cancel()
            self._idle = None
        process = self._process
        if process is None:
            return
        self._process = None
        process.stdin.close()
        if process.returncode is not None:
            return
        # EOF lets an idle worker exit via --rm. Busy workers need forced removal.
        try:
            async with asyncio.timeout(0.25):
                await process.wait()
            return
        except TimeoutError:
            pass

        try:
            async with asyncio.timeout(5):
                cleanup = await asyncio.create_subprocess_exec(
                    "docker", "rm", "-f", self._name,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                )
                if await cleanup.wait() and process.returncode is None:
                    logging.warning("Không xác nhận được việc thu hồi %s", self._name)
        finally:
            try:
                async with asyncio.timeout(1):
                    while await process.stdout.read(65536):
                        pass
                    await process.wait()
            except TimeoutError:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()

    async def close(self):
        async with self._lock:
            await self._stop()

    async def _expire(self, timer):
        async with self._lock:
            if self._idle is timer:
                await self._stop()

    def _save_artifacts(self, files: list[_WorkerArtifact]) -> list[str]:
        if not files:
            return []
        if len(files) > MAX_ARTIFACTS_PER_RUN:
            raise RuntimeError("Số lượng tệp đầu ra vượt giới hạn.")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        saved = []
        total = 0
        for item in files:
            name = Path(item.name).name
            if (
                name != item.name
                or not name
                or name.startswith(".")
                or Path(name).suffix.lower() not in ALLOWED_OUTPUT_SUFFIXES
            ):
                raise RuntimeError("Tên hoặc định dạng tệp đầu ra từ worker không hợp lệ.")
            try:
                raw = base64.b64decode(item.data, validate=True)
            except ValueError as exc:
                raise RuntimeError("Dữ liệu tệp đầu ra từ worker không hợp lệ.") from exc
            if len(raw) > MAX_ARTIFACT_BYTES or total + len(raw) > MAX_TOTAL_ARTIFACT_BYTES:
                raise RuntimeError("Dung lượng tệp đầu ra từ worker vượt giới hạn.")
            total += len(raw)
            target = self.output_dir / name
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
            saved.append(name)
        return saved

    async def _execute(self, kind, code, timeout, *, replay=False):
        if self._idle:
            self._idle.cancel()
            self._idle = None
        if self.journal is None:
            session_dir = Path(tempfile.mkdtemp(prefix="jnexus-"))
            self.journal = session_dir / "history.jsonl"
            if self.output_dir is None:
                self.output_dir = session_dir / "outputs"
        record = {"kind": kind, "code": code, "timeout": timeout, "replay": replay}
        try:
            async with asyncio.timeout(timeout):
                if self._process is None or self._process.returncode is not None:
                    await self._start()
                await self._send({"kind": kind, "code": code})
                line = await self._process.stdout.readline()
                if not line:
                    raise RuntimeError("Worker đã dừng. Kiểm tra Docker và image jnexus-sandbox:1.")
                payload = _WorkerResponse.model_validate_json(line)
                if max(len(payload.stdout), len(payload.stderr)) > MAX_OUTPUT_BYTES:
                    raise RuntimeError("Phản hồi worker vượt giới hạn.")
                artifacts = self._save_artifacts(payload.files)
                result = ExecutionResult(
                    exit_code=payload.exit_code,
                    stdout=payload.stdout,
                    stderr=payload.stderr,
                    truncated=payload.truncated,
                    artifacts=artifacts,
                )
                record["result"] = result.model_dump()
                loop = asyncio.get_running_loop()
                timer = loop.call_later(
                    self.idle_seconds, lambda: asyncio.create_task(self._expire(timer))
                )
                self._idle = timer
                return result
        except (Exception, asyncio.CancelledError) as exc:
            record["error"] = type(exc).__name__
            await self._stop()
            raise
        finally:
            with self.journal.open("a", encoding="utf-8") as log:
                log.write(json.dumps(record, ensure_ascii=False) + "\n")

    async def run(self, kind: str, code: str, timeout: float = 120):
        async with self._lock:
            return await self._execute(kind, code, timeout)

    async def replay(self):
        """Explicit backend action only. Replay successful cells in a fresh workspace."""
        async with self._lock:
            if self.journal is None:
                return []
            cells = []
            with self.journal.open(encoding="utf-8") as log:
                for line in log:
                    entry = json.loads(line)
                    if entry.get("result", {}).get("exit_code") == 0 and not entry.get("replay"):
                        cells.append((entry["kind"], entry["code"], entry["timeout"]))
            await self._stop()
            results = []
            for kind, code, timeout in cells:
                result = await self._execute(kind, code, timeout, replay=True)
                results.append(result)
                if result.exit_code:
                    break
            return results
