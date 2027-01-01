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

from pydantic import BaseModel, ConfigDict

MAX_OUTPUT_BYTES = 8192
MAX_INPUT_BYTES = 128 * 1024 * 1024
IMAGE = "jnexus-sandbox:1"


class ExecutionResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool


class ExecutionSession:
    """Backend-owned conversation. Never share an instance between users."""

    def __init__(self, root: str | Path, *, idle_seconds: int = 900):
        if not root or idle_seconds < 1:
            raise ValueError("Cần thư mục dữ liệu và thời gian chờ dương.")
        self.root = Path(root).resolve()
        self.idle_seconds = idle_seconds
        self.journal: Path | None = None
        self._lock = asyncio.Lock()
        self._process = None
        self._name = None
        self._idle = None

    def _command(self):
        return [
            "docker", "run", "--rm", "--init", "-i", "--pull=never", "--name", self._name,
            "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--user=65534:65534", "--cpus=1", "--memory=512m", "--memory-swap=512m",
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
            if path.name.startswith(".") or path.suffix.lower() not in {".csv", ".tsv"}:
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
            stderr=asyncio.subprocess.DEVNULL, limit=128 * 1024,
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

    async def _execute(self, kind, code, timeout, *, replay=False):
        if self._idle:
            self._idle.cancel()
            self._idle = None
        if self.journal is None:
            self.journal = Path(tempfile.mkdtemp(prefix="jnexus-")) / "history.jsonl"
        record = {"kind": kind, "code": code, "timeout": timeout, "replay": replay}
        try:
            async with asyncio.timeout(timeout):
                if self._process is None or self._process.returncode is not None:
                    await self._start()
                await self._send({"kind": kind, "code": code})
                line = await self._process.stdout.readline()
                if not line:
                    raise RuntimeError("Worker đã dừng. Kiểm tra Docker và image jnexus-sandbox:1.")
                result = ExecutionResult.model_validate_json(line)
                if max(len(result.stdout), len(result.stderr)) > MAX_OUTPUT_BYTES:
                    raise RuntimeError("Phản hồi worker vượt giới hạn.")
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
