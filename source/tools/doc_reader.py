from pydantic import BaseModel, ConfigDict, Field

from source.tools.registry import default_registry, tool
from source.tools.search_docs import SAMPLE_CHUNKS


class ListDocsInput(BaseModel):
    """Schema đầu vào cho tool liệt kê tài liệu. Quyền truy cập do backend tự gắn."""

    model_config = ConfigDict(extra="forbid")


class DocSummary(BaseModel):
    doc_id: str
    pages: list[int]
    page_count: int
    preview: str


class GetDocPageInput(BaseModel):
    """Schema đầu vào để đọc nội dung một trang cụ thể trong tài liệu."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    doc_id: str = Field(
        ...,
        min_length=1,
        description="Mã định danh của tài liệu cần đọc (lấy từ `list_docs` hoặc `search_docs`).",
    )
    page: int = Field(
        ...,
        ge=1,
        description="Số thứ tự trang cần đọc (bắt đầu từ 1).",
    )


class DocPage(BaseModel):
    doc_id: str
    page: int
    content: str


@tool(
    description=(
        "Liệt kê danh sách tài liệu nội bộ mà người dùng được phép xem, "
        "kèm số trang và đoạn xem trước. Dùng khi cần biết kho tài liệu có gì."
    ),
    args_schema=ListDocsInput,
)
async def list_docs(
    *,
    allowed_doc_ids: set[str],
    preview_chars: int = 120,
) -> list[DocSummary]:
    """Liệt kê các tài liệu hiện có trong phạm vi `allowed_doc_ids` do backend cấp."""
    if not allowed_doc_ids:
        return []

    grouped: dict[str, list[dict]] = {}
    for chunk in SAMPLE_CHUNKS:
        doc_id = chunk["doc_id"]
        if doc_id not in allowed_doc_ids:
            continue
        grouped.setdefault(doc_id, []).append(chunk)

    summaries: list[DocSummary] = []
    for doc_id in sorted(grouped):
        chunks = sorted(grouped[doc_id], key=lambda item: item["page"])
        pages = [chunk["page"] for chunk in chunks]
        first_content = chunks[0]["content"]
        preview = (
            first_content[:preview_chars] + "..."
            if len(first_content) > preview_chars
            else first_content
        )
        summaries.append(
            DocSummary(
                doc_id=doc_id,
                pages=pages,
                page_count=len(pages),
                preview=preview,
            )
        )
    return summaries


@tool(
    description=(
        "Đọc toàn bộ nội dung một trang cụ thể của tài liệu theo `doc_id` và `page`. "
        "Dùng khi cần xem đầy đủ ngữ cảnh sau khi tìm thấy bằng `search_docs` hoặc `list_docs`."
    ),
    args_schema=GetDocPageInput,
)
async def get_doc_page(
    doc_id: str,
    page: int,
    *,
    allowed_doc_ids: set[str],
    max_chars: int = 2000,
) -> DocPage:
    """Đọc nội dung một trang cụ thể của tài liệu sau khi kiểm tra quyền ở backend."""
    params = GetDocPageInput(doc_id=doc_id.strip(), page=page)
    if params.doc_id not in allowed_doc_ids:
        raise PermissionError(f"Không có quyền truy cập tài liệu: {params.doc_id}")

    for chunk in SAMPLE_CHUNKS:
        if chunk["doc_id"] == params.doc_id and chunk["page"] == params.page:
            return DocPage(
                doc_id=chunk["doc_id"],
                page=chunk["page"],
                content=chunk["content"][:max_chars],
            )

    raise LookupError(f"Không tìm thấy trang {params.page} của tài liệu '{params.doc_id}'.")


def list_docs_tool_spec() -> dict:
    """Trả về mô tả tool `list_docs` dạng JSON Schema cho LLM SDK."""
    return default_registry.get_spec("list_docs")


def get_doc_page_tool_spec() -> dict:
    """Trả về mô tả tool `get_doc_page` dạng JSON Schema cho LLM SDK."""
    return default_registry.get_spec("get_doc_page")
