# JNexus

[![CI](https://github.com/nhminh107/JNexus/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/nhminh107/JNexus/actions/workflows/ci.yml)

JNexus là một **Agent Harness** viết bằng Python, dùng DeepSeek để trả lời câu hỏi và thực hiện tác vụ qua nhiều bước. Agent có thể tra cứu tài liệu, đọc tệp trong thư mục được cấp quyền, tính toán và xem giờ. Trước khi trả lời, hệ thống gọi model thêm một lần để kiểm tra bản nháp dựa trên yêu cầu và kết quả công cụ.

## Một lượt chat diễn ra thế nào?

```mermaid
flowchart TD
    U[Yêu cầu và lịch sử] --> C[Nén ngữ cảnh]
    C --> R{Action Router}
    R -->|model| M[LLM]
    M --> S[Cập nhật AgentState]
    R -->|tools| T[Kiểm tra và chạy công cụ]
    T --> S
    R -->|verify| V[LLM đánh giá bản nháp]
    V --> S
    S --> R
    R -->|finish| F[Trả câu trả lời đã duyệt]
    R -->|stop| X[Dừng và thông báo lý do]
```

Ví dụ, khi người dùng yêu cầu tính `123 × 456`, model đề xuất gọi `calculate`. JNexus thực thi phép tính, đưa kết quả `56088` vào lịch sử và gọi model để soạn câu trả lời. Nếu Judge duyệt bản nháp, router kết thúc lượt chat. Nếu Judge yêu cầu sửa, Agent có thể dùng thêm công cụ trước khi gửi bản mới để đánh giá.

## Các thành phần đã triển khai

| Thành phần | Cách hoạt động |
| --- | --- |
| [Agent Loop](source/core/agent_loop.py) | Điều phối các lời gọi model và công cụ bằng `asyncio`. Mặc định mỗi lượt có tối đa 20 bước gọi model chính. |
| [Context Management](source/memory/context.py) | Giữ 5 lượt hội thoại gần nhất, tóm tắt các lượt cũ và cập nhật lịch sử khi bắt đầu lượt mới. |
| [Agent State](source/core/state.py) | Theo dõi số bước, công cụ đã gọi, nguồn tài liệu, lỗi và lý do dừng. Bộ đếm token gồm model chính và Judge, chưa tính phần tóm tắt. |
| [Action Router](source/core/action_router.py) | Chọn hành động tiếp theo dựa trên trạng thái. Dừng khi hết bước, khi phát hiện chuỗi gọi công cụ lặp 3 lần liên tiếp hoặc khi cả hai bản nháp đều bị từ chối. |
| [Tool Registry](source/tools/registry.py) | Đăng ký công cụ bằng `@tool`, tạo schema cho model, kiểm tra tham số bằng Pydantic và áp dụng timeout. Chỉ thử lại công cụ đọc khi hết thời gian. |
| [Verifier](source/core/verifier.py) | Dùng cùng model để đánh giá bản nháp qua một yêu cầu riêng. Judge trả về `completed` và `feedback`. Agent được sửa tối đa một lần nếu còn bước. |

## Công cụ

- **Tài liệu** · `list_docs`, `search_docs` và `get_doc_page` tra cứu theo từ khóa và số trang trên [dữ liệu mẫu](source/tools/search_docs.py). Backend giới hạn tài liệu bằng `allowed_doc_ids`.
- **Tệp cục bộ** · `list_files` và `read_file` cho phép duyệt thư mục và đọc theo khoảng dòng khi được cấp `allowed_root`.
- **Phân tích CSV/TSV** · `csv_preview`, `csv_profile`, `csv_group_agg` và `csv_pearson` dùng `allowed_root`. Xem [cách bật Go và kết quả đo](docs/Data_Analysis.md).
- **Tính toán và thời gian** · `calculate` xử lý biểu thức số học. `get_current_time` trả về thời gian theo múi giờ.
- **Thực thi** · `run_python(code, timeout=120)` giữ biến Python giữa các lần gọi trong cùng phiên Docker. `run_bash(command, timeout=120)` dùng chung workspace. Hết giờ sẽ hủy container, trả mã 504 và không tự thử lại.

Hai tool mặc định tắt. Build image bằng `docker build -t jnexus-sandbox:1 sandbox`. Nếu backend tạo agent mới mỗi request, dùng chung [SessionManager](source/tools/session_manager.py) và truyền `PurePythonAgent(session=session)` để giữ sandbox theo cặp `(user_id, conversation_id)`. Với một agent dùng xuyên suốt hội thoại, vẫn có thể truyền `execution_root` trực tiếp. Backend chỉ sao chép CSV/TSV trực tiếp trong thư mục này vào workspace tạm. Xem [báo cáo sandbox, cách phát lại và giới hạn](docs/Code_Execution_Sandbox.md).

## Kiểm thử

GitHub Actions chạy các test offline cho mỗi lần push và pull request. Có thể chạy cùng bộ test trên Python 3.12 mà không cần API key.

```bash
python -m pip install -r requirements.txt
python -m unittest -v tests.test_agent_state tests.test_tools tests.test_data_analysis
```

[Test tích hợp DeepSeek](tests/test_agent_loop_live.py) chạy riêng, cần `DEEPSEEK_API_KEY` và có thể phát sinh phí. Test in yêu cầu, phản hồi, quyết định của router, kết quả công cụ và trạng thái cuối.

```bash
RUN_DEEPSEEK_TESTS=1 python -m unittest -v tests.test_agent_loop_live
```
