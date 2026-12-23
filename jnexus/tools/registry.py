from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial

from jsonschema import Draft202012Validator

from ..workspace.policy import TaskPolicy
from ..workspace.reader import WorkspaceReader
from .router import hybrid_tool, read, read_batch, run_tool
from .schemas import READERS
from .schemas.hybrid import HYBRID
from .schemas.runtime import RUNTIME
from .schemas.workspace import WORKSPACE, batch_schema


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


async def workspace_tools(instruction: str, execute: Callable, binary: str) -> ToolRegistry:
    policy = TaskPolicy.from_instruction(instruction)
    if not (policy.has_files or policy.origin or policy.desktop):
        return ToolRegistry([])
    reader = WorkspaceReader(execute, policy, binary)
    available = await reader.capabilities()
    if not policy.has_files:
        available &= {"web", "computer", "apply_patch", "verify_output"}
    tools = []
    validators = {}
    for name, (action, description, parameters) in READERS.items():
        if name in available:
            validator = Draft202012Validator(parameters)
            if name in WORKSPACE:
                validators[name] = validator
            handler = partial(read, reader, name, action, validator)
            tools.append(Tool(name, description, parameters, action, handler))
    if "read_batch" in available and validators:
        tools.append(Tool("read_batch", "Đọc tối đa 6 mục độc lập, tối đa 2 ảnh. Kết quả theo thứ tự. "
                          "Dùng cursor với tool đơn để đọc tiếp.", batch_schema(available),
                          "read", partial(read_batch, reader, validators)))
    for name, (description, parameters) in RUNTIME.items():
        if name in available:
            action = "write" if name == "apply_patch" else "execute"
            handler = partial(run_tool, reader, name, Draft202012Validator(parameters))
            tools.append(Tool(name, description, parameters, action, handler))
    for name, (description, parameters) in HYBRID.items():
        if name not in available:
            continue
        if name == "web":
            if not policy.origin:
                continue
            description += f" Dịch vụ {policy.origin}. " + ("GET và POST." if policy.web_write else "Chỉ GET.")
        if name == "computer" and not policy.desktop:
            continue
        action = {"web": "web", "computer": "desktop", "verify_output": "verify"}.get(name, "write")
        handler = partial(hybrid_tool, reader, name, Draft202012Validator(parameters))
        tools.append(Tool(name, description, parameters, action, handler))
    return ToolRegistry(tools)
