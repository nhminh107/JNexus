import base64
import json
import shlex
from collections.abc import Callable
from uuid import uuid4

from .policy import BLOCKED, ReadPolicy


DOCUMENT_TOOLS = {"read_sheet", "read_pdf", "view_image"}


class ReaderUnavailable(RuntimeError):
    pass


class WorkspaceReader:
    """The only transport is the task environment's asynchronous exec method."""

    def __init__(self, execute: Callable, policy: ReadPolicy, binary: str):
        self.execute = execute
        self.policy = policy
        self.binary = binary
        self._pages = {}

    async def capabilities(self) -> set[str]:
        result = await self.read("probe", {"path": "/app"})
        names = result.get("data")
        if not result.get("ok") or not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ReaderUnavailable("Không kiểm tra được reader trong container.")
        return set(names)

    async def read(self, name: str, arguments: dict) -> dict:
        args = arguments.copy()
        token = args.pop("cursor", None)
        position = None
        if token is not None:
            page = self._pages.get(token)
            if page is None or page[:2] != (name, args):
                return {"ok": False, "error": "invalid_cursor"}
            position = page[2]
        request = {
            "name": name, "args": args, "position": position, "blocked": BLOCKED,
            "files": self.policy.files, "dirs": self.policy.directories,
            "excluded": self.policy.excluded,
        }
        payload = base64.b64encode(json.dumps(request, ensure_ascii=False).encode()).decode()
        is_document = name in DOCUMENT_TOOLS
        command = shlex.join([self.binary, payload])
        try:
            output = await self.execute(command, cwd="/", timeout_sec=20 if is_document else 10)
        except TimeoutError:
            return {"ok": False, "error": "tool_timeout"}
        if output.return_code or not output.stdout:
            return {"ok": False, "error": "read_error"}
        try:
            result = json.loads(output.stdout)
        except ValueError:
            return {"ok": False, "error": "read_error"}
        if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
            return {"ok": False, "error": "read_error"}
        if "position" in result:
            cursor = uuid4().hex
            self._pages[cursor] = (name, args, result.pop("position"))
            result["next_cursor"] = cursor
        if "image" in result:
            url = "data:image/png;base64," + result.pop("image")
            result["image_url"] = {"url": url}
        return result
