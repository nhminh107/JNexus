import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from source.tools.sandbox import DEFAULT_MEMORY_MB, ExecutionSession


@dataclass
class _Entry:
    session: ExecutionSession
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    timer: asyncio.TimerHandle | None = None


class SessionManager:
    """Share one manager across requests on the same backend event loop."""

    def __init__(self, *, idle_seconds: int = 900, memory_mb: int = DEFAULT_MEMORY_MB):
        if idle_seconds < 1 or memory_mb < 256:
            raise ValueError("Thời gian chờ phải dương và RAM tối thiểu 256 MiB.")
        self.idle_seconds = idle_seconds
        self.memory_mb = memory_mb
        self._entries: dict[tuple[str, str], _Entry] = {}
        self._closed = False

    @asynccontextmanager
    async def acquire(
        self,
        user_id: str,
        conversation_id: str,
        *,
        execution_root: str | Path,
        output_dir: str | Path | None = None,
    ):
        """Hold the conversation lock for the whole request, including all tool calls."""
        if not all(isinstance(value, str) and value.strip() for value in (user_id, conversation_id)):
            raise ValueError("Cần user_id và conversation_id.")
        if not execution_root:
            raise ValueError("Cần thư mục dữ liệu của phiên.")
        key = (user_id, conversation_id)
        root = Path(execution_root).resolve()
        resolved_output = Path(output_dir).resolve() if output_dir else None
        while not self._closed:
            entry = self._entries.get(key)
            if entry is None:
                entry = _Entry(
                    ExecutionSession(
                        root,
                        idle_seconds=self.idle_seconds,
                        memory_mb=self.memory_mb,
                        output_dir=resolved_output,
                    )
                )
                self._entries[key] = entry
            async with entry.lock:
                # A close or idle expiry may have won the lock while we waited.
                if self._entries.get(key) is not entry or self._closed:
                    continue
                if entry.session.root != root:
                    raise PermissionError("Không thể đổi thư mục dữ liệu của phiên đang mở.")
                if resolved_output is not None and entry.session.output_dir != resolved_output:
                    raise PermissionError("Không thể đổi thư mục đầu ra của phiên đang mở.")
                if entry.timer:
                    entry.timer.cancel()
                    entry.timer = None
                try:
                    yield entry.session
                finally:
                    timer = asyncio.get_running_loop().call_later(
                        self.idle_seconds,
                        lambda: asyncio.create_task(self._remove(key, entry, timer)),
                    )
                    entry.timer = timer
                return
        raise RuntimeError("SessionManager đã dừng.")

    async def _remove(self, key, entry, timer=None):
        async with entry.lock:
            if self._entries.get(key) is not entry:
                return
            if timer is not None and entry.timer is not timer:
                return
            if entry.timer:
                entry.timer.cancel()
            await entry.session.close()
            del self._entries[key]

    async def close(self, user_id: str, conversation_id: str):
        key = (user_id, conversation_id)
        entry = self._entries.get(key)
        if entry is not None:
            await self._remove(key, entry)

    async def close_all(self):
        """Stop accepting requests and release workers during application shutdown."""
        self._closed = True
        await asyncio.gather(*(self._remove(key, entry) for key, entry in self._entries.items()))
