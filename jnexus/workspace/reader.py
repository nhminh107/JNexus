import base64
import json
import shlex
from collections.abc import Callable
from copy import deepcopy
from uuid import uuid4

from .policy import BLOCKED, TaskPolicy


DOCUMENT_TOOLS = {"read_sheet", "read_pdf", "view_image", "inspect_file", "read_batch", "query_data"}


class ReaderUnavailable(RuntimeError):
    pass


class WorkspaceReader:
    """The only transport is the task environment's asynchronous exec method."""

    def __init__(self, execute: Callable, policy: TaskPolicy, binary: str):
        self.execute = execute
        self.policy = policy
        self.binary = binary
        self._pages = {}
        self._runtime_id = uuid4().hex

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
            "excluded": self.policy.excluded, "patterns": self.policy.patterns,
        }
        runtime = name in {"bash", "execute_code", "apply_patch", "web", "computer",
                           "write_sheet", "file_ops", "verify_output"}
        if runtime or name == "probe":
            request.update(runtime_id=self._runtime_id, outputs=self.policy.outputs,
                           output_dirs=self.policy.output_dirs, denied_outputs=self.policy.denied_outputs,
                           origin=self.policy.origin, web_write=self.policy.web_write, desktop=self.policy.desktop)
        raw = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) > 90 * 1024:
            return {"ok": False, "error": "input_limit"}
        payload = base64.b64encode(raw).decode()
        is_document = name in DOCUMENT_TOOLS
        command = shlex.join([self.binary, payload])
        mutating = ((name == "web" and args.get("method") == "POST")
                    or (name == "computer" and args.get("action") != "screenshot"))
        try:
            output = await self.execute(command, cwd="/", timeout_sec=20 if is_document or runtime else 10)
        except TimeoutError:
            return {"ok": False, "error": "action_unconfirmed_check_state" if mutating else "tool_timeout"}
        if output.return_code or not output.stdout:
            return {"ok": False, "error": "read_error"}
        try:
            result = json.loads(output.stdout)
        except ValueError:
            return {"ok": False, "error": "read_error"}
        if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
            return {"ok": False, "error": "read_error"}
        if name == "read_batch" and result["ok"]:
            rows = result.get("data")
            if not isinstance(rows, list) or len(rows) != len(args["items"]):
                return {"ok": False, "error": "read_error"}
            for item, row in zip(args["items"], rows):
                if not isinstance(row, dict) or not isinstance(row.get("ok"), bool):
                    return {"ok": False, "error": "read_error"}
                params = item.copy()
                self._decode(params.pop("tool"), params, row)
        return self._decode(name, args, result)

    def _decode(self, name: str, args: dict, result: dict) -> dict:
        if "position" in result:
            cursor = uuid4().hex
            self._pages[cursor] = (name, deepcopy(args), result.pop("position"))
            result["next_cursor"] = cursor
        if "image" in result:
            url = "data:image/png;base64," + result.pop("image")
            result["image_url"] = {"url": url}
        return result
