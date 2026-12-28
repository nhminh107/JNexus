from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

from source.tools.registry import default_registry, tool

_WEEKDAYS_VI = (
    "Thứ Hai",
    "Thứ Ba",
    "Thứ Tư",
    "Thứ Năm",
    "Thứ Sáu",
    "Thứ Bảy",
    "Chủ Nhật",
)


class GetCurrentTimeInput(BaseModel):
    """Schema đầu vào cho tool lấy thời gian hiện tại."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    timezone: str = Field(
        default="Asia/Ho_Chi_Minh",
        min_length=1,
        description="Tên múi giờ chuẩn IANA, ví dụ 'Asia/Ho_Chi_Minh' hoặc 'UTC'.",
    )


class CurrentTimeResult(BaseModel):
    timezone: str
    iso: str
    date: str
    time: str
    weekday: str


@tool(
    description=(
        "Lấy ngày, giờ và thứ hiện tại theo múi giờ chỉ định. "
        "Dùng khi người dùng hỏi về hôm nay, thời gian hiện tại hoặc cần mốc thời gian."
    ),
    args_schema=GetCurrentTimeInput,
)
async def get_current_time(
    timezone: str = "Asia/Ho_Chi_Minh",
    *,
    now: datetime | None = None,
) -> CurrentTimeResult:
    """Trả về ngày giờ hiện tại theo múi giờ IANA được yêu cầu."""
    params = GetCurrentTimeInput(timezone=timezone.strip())
    try:
        tz = ZoneInfo(params.timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Múi giờ không hợp lệ: '{params.timezone}'.") from exc

    current = now.astimezone(tz) if now is not None else datetime.now(tz)
    return CurrentTimeResult(
        timezone=params.timezone,
        iso=current.isoformat(timespec="seconds"),
        date=current.strftime("%Y-%m-%d"),
        time=current.strftime("%H:%M:%S"),
        weekday=_WEEKDAYS_VI[current.weekday()],
    )


def get_current_time_tool_spec() -> dict:
    """Trả về mô tả tool `get_current_time` dạng JSON Schema cho LLM SDK."""
    return default_registry.get_spec("get_current_time")
