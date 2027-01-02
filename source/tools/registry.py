import asyncio
from dataclasses import dataclass, field
import inspect
import json
from pathlib import Path
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError, create_model

from source.tools.sandbox import ExecutionSession

F = TypeVar("F", bound=Callable[..., Any])

_CONTEXT_FIELDS = (
    "allowed_doc_ids",
    "allowed_root",
    "execution_root",
    "session",
    "user_id",
    "chat_id",
    "file_store",
)
MAX_RAW_ARGS_BYTES = 16_384


@dataclass(frozen=True)
class ToolContext:
    """Phạm vi quyền hạn do backend cấp cho một lượt chạy; không bao giờ lộ ra schema LLM."""

    allowed_doc_ids: set[str] = field(default_factory=set)
    allowed_root: str | Path | None = None
    execution_root: str | Path | None = None
    session: ExecutionSession | None = None
    user_id: str | None = None
    chat_id: str | None = None
    file_store: Any | None = None

    def __post_init__(self):
        if self.execution_root and self.session is None:
            object.__setattr__(self, "session", ExecutionSession(self.execution_root))

    @property
    def has_cloud_file_access(self) -> bool:
        return (
            self.file_store is not None
            and isinstance(self.user_id, str)
            and bool(self.user_id.strip())
            and isinstance(self.chat_id, str)
            and bool(self.chat_id.strip())
        )

    @property
    def has_file_access(self) -> bool:
        return self.allowed_root is not None or self.has_cloud_file_access


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    args_schema: type[BaseModel]
    func: Callable[..., Any]
    context_params: tuple[str, ...] = ()
    required_context: tuple[str, ...] = ()
    timeout_seconds: float | None = 15.0
    max_retries: int = 1
    read_only: bool = True

    def to_spec(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.args_schema.model_json_schema(),
        }

    def to_openai_tool(self) -> dict:
        return {"type": "function", "function": self.to_spec()}


def _build_args_schema(func: Callable[..., Any], excluded_params: set[str]) -> type[BaseModel]:
    sig = inspect.signature(func)
    fields: dict[str, Any] = {}
    for param_name, param in sig.parameters.items():
        if param_name in excluded_params or param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        annotation = param.annotation if param.annotation is not inspect.Parameter.empty else Any
        default = ... if param.default is inspect.Parameter.empty else param.default
        fields[param_name] = (annotation, default)
    return create_model(
        f"{func.__name__}_Args",
        __config__=ConfigDict(extra="forbid", str_strip_whitespace=True),
        **fields,
    )


def _format_validation_error(exc: ValidationError, schema: type[BaseModel]) -> dict:
    """Rút gọn lỗi Pydantic thành JSON ngắn gọn để LLM biết sai trường nào và tự sửa."""
    details = [
        {
            "field": ".".join(str(part) for part in err["loc"]) or "root",
            "message": err["msg"],
        }
        for err in exc.errors()
    ]
    return {
        "code": 400,
        "error": "Tham số tool không hợp lệ.",
        "details": details,
        "allowed_fields": list(schema.model_fields.keys()),
    }


def _serialize_result(result: Any) -> str:
    if isinstance(result, BaseModel):
        payload: Any = result.model_dump()
    elif isinstance(result, list):
        payload = [
            item.model_dump() if isinstance(item, BaseModel) else item
            for item in result
        ]
    else:
        payload = result
    return json.dumps(payload, ensure_ascii=False)


class ToolRegistry:
    """Quản lý tập trung cả handler lẫn JSON schema của các công cụ đã đăng ký bằng `@tool`."""

    def __init__(self, retry_delay_seconds: float = 0.2) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self.retry_delay_seconds = retry_delay_seconds

    def register(
        self,
        func: F,
        *,
        name: str | None = None,
        description: str | None = None,
        args_schema: type[BaseModel] | None = None,
        requires_context: tuple[str, ...] | None = None,
        timeout_seconds: float | None = 15.0,
        max_retries: int = 1,
        read_only: bool = True,
    ) -> F:
        tool_name = name or func.__name__
        tool_desc = (description or inspect.getdoc(func) or "").strip()
        if not tool_desc:
            raise ValueError(f"Tool '{tool_name}' cần có `description` hoặc docstring.")

        sig = inspect.signature(func)
        context_params = tuple(
            param_name
            for param_name in sig.parameters
            if param_name == "context" or param_name in _CONTEXT_FIELDS
        )
        schema = (
            args_schema
            if args_schema is not None
            else _build_args_schema(func, set(context_params))
        )
        req_ctx = (
            requires_context
            if requires_context is not None
            else tuple(p for p in context_params if p in ("allowed_root", "execution_root"))
        )

        self._tools[tool_name] = ToolDefinition(
            name=tool_name,
            description=tool_desc,
            args_schema=schema,
            func=func,
            context_params=context_params,
            required_context=req_ctx,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            read_only=read_only,
        )
        return func

    def tool(
        self,
        func: F | None = None,
        *,
        name: str | None = None,
        description: str | None = None,
        args_schema: type[BaseModel] | None = None,
        requires_context: tuple[str, ...] | None = None,
        timeout_seconds: float | None = 15.0,
        max_retries: int = 1,
        read_only: bool = True,
    ) -> Any:
        def decorator(target: F) -> F:
            return self.register(
                target,
                name=name,
                description=description,
                args_schema=args_schema,
                requires_context=requires_context,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
                read_only=read_only,
            )

        if func is not None:
            return decorator(func)
        return decorator

    def get(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)

    def get_spec(self, name: str) -> dict:
        tool_def = self._tools.get(name)
        if tool_def is None:
            raise KeyError(f"Tool chưa được đăng ký: {name}")
        return tool_def.to_spec()

    def names(self) -> list[str]:
        return list(self._tools.keys())

    def _is_available(self, tool_def: ToolDefinition, context: ToolContext | None) -> bool:
        if context is None:
            return True
        for field_name in tool_def.required_context:
            value = getattr(context, field_name)
            if isinstance(value, bool):
                if not value:
                    return False
            elif value is None:
                return False
        return True

    def openai_schemas(
        self,
        context: ToolContext | None = None,
        enabled_tools: set[str] | None = None,
    ) -> list[dict]:
        """Trả danh sách tool schema chuẩn OpenAI, tự ẩn tool chưa được cấp ngữ cảnh bắt buộc."""
        return [
            tool_def.to_openai_tool()
            for name, tool_def in self._tools.items()
            if (enabled_tools is None or name in enabled_tools)
            and self._is_available(tool_def, context)
        ]

    def validate_args(
        self,
        tool_def: ToolDefinition,
        raw_args: str | dict[str, Any],
    ) -> dict[str, Any]:
        """Parse và kiểm tra tham số đầu vào từ LLM trước khi chạy tool."""
        if isinstance(raw_args, str):
            if len(raw_args.encode("utf-8")) > MAX_RAW_ARGS_BYTES:
                raise ValueError(f"Tham số quá lớn (giới hạn {MAX_RAW_ARGS_BYTES} bytes).")
            parsed_args = json.loads(raw_args) if raw_args.strip() else {}
        else:
            parsed_args = raw_args

        if not isinstance(parsed_args, dict):
            raise ValueError("Tham số tool phải là đối tượng JSON.")

        allowed_fields = set(tool_def.args_schema.model_fields)
        unknown_fields = sorted(set(parsed_args) - allowed_fields)
        if unknown_fields:
            raise ValueError(
                f"Tham số không hợp lệ: {', '.join(unknown_fields)}. "
                f"Chỉ chấp nhận: {', '.join(sorted(allowed_fields)) or 'không có tham số'}."
            )

        validated = tool_def.args_schema.model_validate(parsed_args)
        return {
            field_name: getattr(validated, field_name)
            for field_name in tool_def.args_schema.model_fields
        }

    async def _invoke_once(
        self,
        tool_def: ToolDefinition,
        call_kwargs: dict[str, Any],
    ) -> Any:
        result = tool_def.func(**call_kwargs)
        if inspect.isawaitable(result):
            return await asyncio.wait_for(result, timeout=tool_def.timeout_seconds)
        return result

    async def execute(
        self,
        name: str,
        raw_args: str | dict[str, Any],
        context: ToolContext,
    ) -> str:
        """Validate tham số, gắn quyền từ `context`, chạy kèm timeout/retry và trả JSON."""
        tool_def = self._tools.get(name)
        if tool_def is None:
            return json.dumps(
                {"error": f"Tool không được phép: {name}", "code": 403},
                ensure_ascii=False,
            )

        try:
            call_kwargs = self.validate_args(tool_def, raw_args)
            for ctx_param in tool_def.context_params:
                call_kwargs[ctx_param] = (
                    context if ctx_param == "context" else getattr(context, ctx_param)
                )

            max_attempts = 1 + (tool_def.max_retries if tool_def.read_only else 0)
            for attempt in range(1, max_attempts + 1):
                try:
                    result = await self._invoke_once(tool_def, call_kwargs)
                    return _serialize_result(result)
                except TimeoutError:
                    timeout = tool_def.timeout_seconds
                    if timeout is None:
                        timeout = call_kwargs.get("timeout")
                    if attempt < max_attempts:
                        if self.retry_delay_seconds > 0:
                            await asyncio.sleep(self.retry_delay_seconds * attempt)
                        continue
                    return json.dumps(
                        {
                            "error": (
                                f"Tool '{name}' quá thời gian ({timeout}s) "
                                f"sau {attempt} lần thử."
                            ),
                            "code": 504,
                        },
                        ensure_ascii=False,
                    )
        except PermissionError as exc:
            return json.dumps({"error": str(exc), "code": 403}, ensure_ascii=False)
        except (FileNotFoundError, LookupError) as exc:
            return json.dumps({"error": str(exc), "code": 404}, ensure_ascii=False)
        except ValidationError as exc:
            return json.dumps(
                _format_validation_error(exc, tool_def.args_schema),
                ensure_ascii=False,
            )
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            return json.dumps({"error": str(exc), "code": 400}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"error": str(exc), "code": 500}, ensure_ascii=False)

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)


default_registry = ToolRegistry()


def tool(
    func: F | None = None,
    *,
    name: str | None = None,
    description: str | None = None,
    args_schema: type[BaseModel] | None = None,
    requires_context: tuple[str, ...] | None = None,
    timeout_seconds: float | None = 15.0,
    max_retries: int = 1,
    read_only: bool = True,
    registry: ToolRegistry = default_registry,
) -> Any:
    """Decorator tự động đăng ký cả handler lẫn schema của tool vào `registry`."""
    return registry.tool(
        func,
        name=name,
        description=description,
        args_schema=args_schema,
        requires_context=requires_context,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        read_only=read_only,
    )
