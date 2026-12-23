from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial

from jsonschema import Draft202012Validator

from ..workspace.policy import Decision, ReadPolicy
from ..workspace.reader import WorkspaceReader


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    action: str
    handler: Callable[..., Awaitable[dict]]
    max_text_bytes: int = 8192

    def declaration(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters,
        }}


def integer(low: int, high: int) -> dict:
    return {"type": "integer", "minimum": low, "maximum": high}


def schema(required=(), **properties) -> dict:
    return {
        "type": "object", "additionalProperties": False,
        "required": ["path", *required],
        "properties": {"path": {"type": "string", "minLength": 4, "maxLength": 1024}, **properties},
    }


CURSOR = {"type": "string", "pattern": "^[0-9a-f]{32}$"}
READERS = {
    "list_dir": ("list", "Liệt kê một cấp theo tên. Dùng /app để xem vùng được cấp.",
                 schema(offset=integer(0, 1_000_000), limit=integer(1, 50))),
    "read_text": ("read", "Đọc UTF-8 từ dòng 1 hoặc tiếp tục bằng cursor.",
                  schema(start_line=integer(1, 10_000_000), line_count=integer(1, 120), cursor=CURSOR)),
    "search_text": ("search", "Tìm chuỗi nguyên văn trong tệp hoặc cây thư mục. Tối đa 20 dòng.",
                    schema(["query"], query={"type": "string", "minLength": 1, "maxLength": 256,
                                             "pattern": r"^[^\r\n\x00]+$"}, cursor=CURSOR)),
    "read_pdf": ("read", "Đọc một trang PDF, số trang từ 1. Dùng image cho trang scan.",
                 schema(["page"], page=integer(1, 10000), mode={"enum": ["text", "image"]}, cursor=CURSOR)),
    "read_sheet": ("read", "Liệt kê sheet hoặc đọc vùng A1 tối đa 200 ô, không tính lại công thức.",
                   schema(sheet={"type": "string", "minLength": 1, "maxLength": 31},
                          range={"type": "string", "pattern": r"^[A-Z]{1,3}[1-9][0-9]{0,6}(:[A-Z]{1,3}[1-9][0-9]{0,6})?$"},
                          cursor=CURSOR)),
    "view_image": ("read", "Xem ảnh PNG/JPEG. crop là [x,y,rộng,cao] theo pixel ảnh gốc.",
                   schema(crop={"type": "array", "minItems": 4, "maxItems": 4,
                                "prefixItems": [integer(0, 32000)] * 2 + [integer(1, 32000)] * 2})),
}


class ToolRegistry:
    def __init__(self, tools):
        self._tools = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"Duplicate tool: {tool.name}")
            self._tools[tool.name] = tool

    def __getitem__(self, name: str) -> Tool:
        return self._tools[name]

    def declarations(self) -> tuple[dict, ...]:
        return tuple(tool.declaration() for tool in self._tools.values())


async def _read(reader, name, action, validator, /, **args):
    if not validator.is_valid(args):
        return {"ok": False, "error": "invalid_arguments"}
    path = args["path"].removesuffix("/") if action != "read" else args["path"]
    decision = reader.policy.decide(action, path)
    if decision == Decision.ASK:
        return {"ok": False, "error": "approval_unavailable"}
    if decision == Decision.DENY:
        return {"ok": False, "error": "permission_denied"}
    args["path"] = path
    return await reader.read(name, args)


async def workspace_tools(instruction: str, execute: Callable, binary: str) -> ToolRegistry:
    policy = ReadPolicy.from_instruction(instruction)
    if not (policy.files or policy.directories):
        return ToolRegistry([])
    reader = WorkspaceReader(execute, policy, binary)
    available = await reader.capabilities()
    tools = []
    for name, (action, description, parameters) in READERS.items():
        if name in available:
            handler = partial(_read, reader, name, action, Draft202012Validator(parameters))
            tools.append(Tool(name, description, parameters, action, handler))
    return ToolRegistry(tools)
