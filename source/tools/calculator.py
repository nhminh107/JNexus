import ast
import math
import operator
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field

from source.tools.registry import default_registry, tool

MAX_AST_NODES = 100
MAX_EXPONENT = 1000

_BINARY_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_FUNCTIONS: dict[str, Callable[..., float]] = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sqrt": math.sqrt,
    "pow": math.pow,
    "ceil": math.ceil,
    "floor": math.floor,
    "log": math.log,
    "log10": math.log10,
}

_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
}


class CalculateInput(BaseModel):
    """Schema đầu vào cho tool tính toán biểu thức số học an toàn."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expression: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description=(
            "Biểu thức toán học cần tính, ví dụ '(6 * 15) / 60' hoặc 'round(2000000000 * 0.15, 2)'. "
            "Hỗ trợ +, -, *, /, //, %, **, hằng số pi, e và các hàm abs, round, min, max, sqrt, pow, ceil, floor, log, log10."
        ),
    )


class CalculationResult(BaseModel):
    expression: str
    result: int | float


def _check_power_bounds(base: int | float, exponent: int | float) -> None:
    if abs(exponent) > MAX_EXPONENT:
        raise ValueError(f"Số mũ quá lớn (giới hạn <= {MAX_EXPONENT}).")
    if abs(base) > 1e6 and abs(exponent) > 20:
        raise ValueError("Phép lũy thừa vượt quá giới hạn an toàn.")


def _eval_node(node: ast.AST) -> int | float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError("Chỉ hỗ trợ hằng số kiểu số.")
        return node.value

    if isinstance(node, ast.Name):
        if node.id not in _CONSTANTS:
            raise ValueError(f"Biến hoặc hằng số không được hỗ trợ: '{node.id}'.")
        return _CONSTANTS[node.id]

    if isinstance(node, ast.UnaryOp):
        op = _UNARY_OPS.get(type(node.op))
        if op is None:
            raise ValueError("Phép toán một ngôi không được hỗ trợ.")
        return op(_eval_node(node.operand))

    if isinstance(node, ast.BinOp):
        op = _BINARY_OPS.get(type(node.op))
        if op is None:
            raise ValueError("Phép toán hai ngôi không được hỗ trợ.")
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if isinstance(node.op, ast.Pow):
            _check_power_bounds(left, right)
        return op(left, right)

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.keywords:
            raise ValueError("Chỉ hỗ trợ gọi trực tiếp các hàm toán học cơ bản.")
        func = _FUNCTIONS.get(node.func.id)
        if func is None:
            raise ValueError(f"Hàm không được hỗ trợ: '{node.func.id}'.")
        args = [_eval_node(arg) for arg in node.args]
        if node.func.id == "pow" and len(args) == 2:
            _check_power_bounds(args[0], args[1])
        return func(*args)

    raise ValueError(f"Cú pháp không được phép trong biểu thức toán học: {type(node).__name__}.")


@tool(
    description=(
        "Tính toán chính xác các biểu thức số học, tỷ lệ, chi phí hoặc thống kê cơ bản. "
        "Dùng khi câu hỏi yêu cầu tính toán số liệu thay vì tự nhẩm."
    ),
    args_schema=CalculateInput,
)
async def calculate(expression: str) -> CalculationResult:
    """Tính giá trị biểu thức toán học bằng AST an toàn (không dùng eval)."""
    params = CalculateInput(expression=expression.strip())
    try:
        tree = ast.parse(params.expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Biểu thức không hợp lệ: {exc.msg}") from exc

    if sum(1 for _ in ast.walk(tree)) > MAX_AST_NODES:
        raise ValueError("Biểu thức quá phức tạp.")

    result = _eval_node(tree)
    if isinstance(result, complex) or not math.isfinite(result):
        raise ValueError("Kết quả không phải số thực hữu hạn.")

    return CalculationResult(expression=params.expression, result=result)


def calculate_tool_spec() -> dict:
    """Trả về mô tả tool `calculate` dạng JSON Schema cho LLM SDK."""
    return default_registry.get_spec("calculate")
