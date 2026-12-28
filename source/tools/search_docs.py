import asyncio
import re
from pydantic import BaseModel, ConfigDict, Field

from source.tools.registry import default_registry, tool


class SearchDocsInput(BaseModel):
    """Schema đầu vào gửi cho LLM. Không chứa quyền truy cập vì backend tự gắn."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(
        ...,
        min_length=1,
        description="Câu truy vấn ngắn gọn bằng từ khóa hoặc câu hỏi để tìm trong tài liệu.",
    )
    top_k: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Số đoạn trích tối đa cần trả về.",
    )


class DocChunk(BaseModel):
    doc_id: str
    page: int
    content: str
    score: float


# Dữ liệu mẫu tạm thời cho Mốc 1; sau này thay phần tìm kiếm bằng pipeline RAG thật.
SAMPLE_CHUNKS: list[dict] = [
    {
        "doc_id": "agent-harness",
        "page": 1,
        "content": (
            "Mục tiêu bản đầu là chat nhiều lượt, đặt câu hỏi về tài liệu và nhận "
            "câu trả lời kèm nguồn. Agent tự chọn khi nào cần truy xuất, còn backend "
            "kiểm soát quyền, số bước và chi phí."
        ),
    },
    {
        "doc_id": "agent-harness",
        "page": 2,
        "content": (
            "Cấu hình thử nghiệm ban đầu: tối đa 6 lần gọi model mỗi lượt, "
            "timeout 15 giây cho mỗi lần tìm tài liệu và tối đa 1 lần thử lại."
        ),
    },
    {
        "doc_id": "agent-harness",
        "page": 3,
        "content": (
            "Thứ tự mở rộng công cụ: 1 là RAG với hàm search_docs, 2 là Web Search, "
            "3 là File Operations trên S3 hoặc MinIO, 4 là MCP và 5 là Code Sandbox."
        ),
    },
    {
        "doc_id": "finance-internal",
        "page": 1,
        "content": "Ngân sách quý 4 nội bộ của công ty là 2 tỷ đồng, chỉ ban giám đốc được xem.",
    },
]


def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


@tool(
    description=(
        "Tìm kiếm thông tin trong kho tài liệu nội bộ. "
        "Chỉ gọi khi cần tra cứu nội dung tài liệu để trả lời kèm nguồn."
    ),
    args_schema=SearchDocsInput,
)
async def search_docs(
    query: str,
    top_k: int = 3,
    *,
    allowed_doc_ids: set[str],
    max_snippet_chars: int = 600,
) -> list[DocChunk]:
    """Tìm các đoạn tài liệu phù hợp trong phạm vi `allowed_doc_ids` do backend cấp."""
    params = SearchDocsInput(query=query.strip(), top_k=top_k)
    if not allowed_doc_ids:
        return []

    query_tokens = _tokenize(params.query)
    if not query_tokens:
        return []

    scored: list[DocChunk] = []
    for chunk in SAMPLE_CHUNKS:
        if chunk["doc_id"] not in allowed_doc_ids:
            continue

        chunk_tokens = _tokenize(chunk["content"])
        overlap = len(query_tokens & chunk_tokens)
        if overlap == 0:
            continue

        score = round(overlap / len(query_tokens), 4)
        scored.append(
            DocChunk(
                doc_id=chunk["doc_id"],
                page=chunk["page"],
                content=chunk["content"][:max_snippet_chars],
                score=score,
            )
        )

    scored.sort(key=lambda item: item.score, reverse=True)
    return scored[: params.top_k]


def search_docs_tool_spec() -> dict:
    """Trả về mô tả tool dạng JSON Schema để truyền trực tiếp cho LLM SDK."""
    return default_registry.get_spec("search_docs")


if __name__ == "__main__":
    results = asyncio.run(
        search_docs(
            query="timeout tìm tài liệu bao nhiêu giây",
            top_k=2,
            allowed_doc_ids={"agent-harness"},
        )
    )
    for item in results:
        print(item.model_dump())
