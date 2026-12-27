# Xây dựng Agent Harness cho ứng dụng chat có RAG

**Mục tiêu bản đầu** — Người dùng chat nhiều lượt, đặt câu hỏi về tài liệu và nhận câu trả lời kèm nguồn. Agent tự chọn khi nào cần truy xuất. Backend kiểm soát quyền, số bước và chi phí. Đây là kiến trúc đề xuất cho trải nghiệm tương tự ChatGPT Web.

**Bắt đầu với** Python, LangGraph, FastAPI, PostgreSQL, một model hỗ trợ gọi công cụ và pipeline RAG hiện có. Dùng Docker Compose để chạy backend và database trên máy cá nhân. Thêm Next.js sau khi kiểm thử được vòng lặp qua API.

## 1. Luồng xử lý một lượt chat

```mermaid
flowchart TD
    A[Next.js] --> B[FastAPI]
    B --> C[Xác thực và nạp phiên]
    C --> D[Tạo ngữ cảnh]
    D --> E[Gọi LLM]
    E --> F{Quyết định}
    F -->|Trả lời| G[Lưu và gửi kết quả]
    F -->|Gọi công cụ| H{Kiểm tra quyền}
    H -->|Cho phép| I[Chạy công cụ]
    H -->|Cần duyệt| J[Chờ người dùng]
    J -->|Đồng ý| I
    J -->|Từ chối| K[Ghi kết quả hoặc lỗi]
    H -->|Cấm| K
    I --> K
    K --> L{Còn ngân sách?}
    L -->|Có| D
    L -->|Hết| G
```

**Phân chia trách nhiệm** — LLM đề xuất hành động. LangGraph điều phối các bước. Backend quyết định hành động nào được thực thi. Khi hết ngân sách, trả trạng thái dừng và phần kết quả đã xác minh.

## 2. Các thành phần cần xây trước

| Thành phần | Công nghệ | Cần triển khai | Vì sao cần |
|---|---|---|---|
| Web UI | Next.js + TypeScript | Danh sách phiên, ô chat, nút dừng, trạng thái công cụ và liên kết nguồn | Người dùng theo dõi và kiểm soát tác vụ |
| API và streaming | FastAPI + Pydantic + SSE | Xác thực, kiểm tra dữ liệu, tạo lượt chạy và phát sự kiện | Giữ khóa API ở server và hiển thị tiến độ |
| Session Manager | PostgreSQL + LangGraph AsyncPostgresSaver | Gắn mỗi cuộc trò chuyện với một `thread_id`. Kiểm tra chủ sở hữu trước khi đọc, chạy hoặc tiếp tục | Khôi phục đúng phiên sau khi khởi động lại |
| State | LangGraph MessagesState mở rộng | Lưu tin nhắn, bản tóm tắt, nguồn, số bước, token và trạng thái dừng | Các node dùng chung kết quả trung gian |
| Context Builder | Python + bộ đếm token theo model | Ghép chỉ dẫn hệ thống, lịch sử cần thiết, câu hỏi và bằng chứng. Chỉ khai báo công cụ được phép | Giảm nhiễu và kiểm soát kích thước đầu vào |
| Model | SDK của một nhà cung cấp + tool calling | Khai báo tên, mô tả và schema tham số từng công cụ. Đọc văn bản, yêu cầu gọi công cụ và mức sử dụng token | Cho phép model chọn hành động có cấu trúc |
| Action Router | LangGraph StateGraph + conditional edges | Kiểm tra ngân sách trước mỗi lần gọi. Có `tool_calls` thì kiểm quyền, nếu không thì hoàn tất | Tránh vòng lặp vô hạn |
| Permissions | Python + Pydantic | Kiểm tra tên công cụ, tham số và quyền trên từng tài nguyên. Mặc định từ chối quyền chưa cấp | Ngăn truy cập chéo tài khoản |
| Tool Executor | Hàm Python bất đồng bộ | Ánh xạ tên sang hàm đã đăng ký. Đặt timeout và chỉ tự thử lại thao tác đọc khi gặp lỗi tạm thời | Cô lập lỗi và tránh ghi trùng |
| Observation | ToolMessage | Trả một kết quả hoặc lỗi cho mỗi `tool_call_id`, kể cả khi bị từ chối. Lưu nguồn và giới hạn độ dài | Model biết công cụ nào đã chạy và có thể đổi cách tìm |
| Response Generator | FastAPI + LangGraph streaming | Chuyển câu trả lời cuối ra UI, kiểm tra ID của nguồn trích dẫn, lưu kết quả rồi phát `done` | Tránh gọi thêm LLM chỉ để lặp lại câu trả lời |

## 3. Dữ liệu và bộ nhớ

- **Theo phiên** — Dùng checkpoint PostgreSQL cho lịch sử và trạng thái ngắn hạn. Khi bắt đầu lượt mới, đặt lại bộ đếm bước và chi phí của lượt đó. Chỉ thêm Redis khi cần cache hoặc giới hạn tốc độ dùng chung giữa nhiều tiến trình.
- **Qua nhiều phiên** — Lưu tùy chọn người dùng đã đồng ý ghi nhớ vào bảng `user_preferences` theo `user_id`. Cho phép xem và xóa.
- **Truy xuất ngữ nghĩa** — Tận dụng kho vector hiện có. Nếu xây mới, chọn pgvector để dùng chung PostgreSQL. Cân nhắc Qdrant khi cần vận hành kho vector riêng. Lọc quyền ngay trong truy vấn.
- **Nén ngữ cảnh** — Trước mỗi lần gọi model, dành chỗ cho đầu ra và schema công cụ. Nếu vượt giới hạn, tóm tắt phần cũ, giữ mục tiêu, ràng buộc, ID tài liệu và các lượt gần nhất. Luôn giữ yêu cầu gọi công cụ đi cùng kết quả tương ứng.
- **Skills** — Lưu quy trình chuyên biệt trong Markdown có quản lý phiên bản, chẳng hạn cách so sánh hai paper. Chỉ nạp quy trình phù hợp với yêu cầu.

## 4. Công cụ và thứ tự mở rộng

| Thứ tự | Công cụ | Cách triển khai và mục đích |
|---|---|---|
| 1 | RAG | Bọc pipeline hiện có thành `search_docs(query, top_k)`. Backend tự gắn phạm vi truy cập. Trả trích đoạn, `doc_id`, trang và điểm xếp hạng để đối chiếu nguồn. |
| 2 | Web Search | Dùng API tìm kiếm khi cần dữ liệu mới. Trả tiêu đề, URL và đoạn trích. Xem nội dung web và tài liệu là dữ liệu không đáng tin cậy, không cho chúng thay đổi quyền. |
| 3 | File Operations | Lưu file trong kho S3 hoặc MinIO. Dùng `file_id` đã kiểm quyền để đọc và xuất file. Yêu cầu xác nhận trước khi ghi đè. |
| 4 | MCP | Dùng MCP client khi cần dùng chung công cụ với ứng dụng khác. Chỉ bật server và công cụ đã duyệt, kiểm quyền như với hàm nội bộ. |
| 5 | Code Sandbox | Chỉ thêm khi cần chạy code. Dùng môi trường dùng một lần, cách ly bằng microVM, giới hạn CPU, RAM và thời gian. Mặc định tắt mạng, không cấp khóa hoặc thư mục máy chủ. |

**Phê duyệt** — Dùng `interrupt()` trước thao tác cần duyệt. Hiển thị hành động, đích và tham số. Khi nhận `Command(resume=...)`, kiểm tra lại người duyệt và nội dung đã duyệt. Tách thao tác ghi sang node sau, dùng khóa chống thực thi trùng.

## 5. Giao diện giữa frontend và backend

| API đề xuất | Kết quả |
|---|---|
| `POST /threads` | Tạo phiên thuộc người dùng đang đăng nhập và trả `thread_id` |
| `POST /threads/{id}/runs` | Nhận câu hỏi và danh sách file, trả `run_id` |
| `GET /runs/{id}/events` | Phát SSE gồm `tool_start`, `tool_end`, `approval_required`, `answer_delta`, `done` hoặc `error` |
| `POST /runs/{id}/decision` | Nhận quyết định cho đúng yêu cầu đang chờ duyệt |
| `POST /runs/{id}/cancel` | Đặt cờ hủy, dừng tác vụ đang chạy nếu hỗ trợ và chặn bước tiếp theo |

Mỗi API đều kiểm tra quyền sở hữu. Chỉ phát nội dung dành cho người dùng. Lưu kết quả cuối để UI có thể tải lại sau khi mất kết nối.

## 6. Kiểm thử trước khi mở rộng

**Cấu hình thử nghiệm** — Bắt đầu với tối đa 6 lần gọi model mỗi lượt, timeout 15 giây cho mỗi lần tìm tài liệu và tối đa 1 lần thử lại. Điều chỉnh sau khi đo trên dữ liệu thực.

| Mốc | Cách kiểm tra đạt yêu cầu |
|---|---|
| 1. Vòng lặp bằng Python | Câu chào không gọi RAG. Câu hỏi về tài liệu gọi RAG và dẫn đúng trang. Khi không có bằng chứng, Agent nêu rõ phần còn thiếu. |
| 2. Phiên và giao diện | Tải lại trang vẫn thấy lịch sử. Sau khi restart backend, câu hỏi tiếp nối vẫn dùng đúng ngữ cảnh. Tài khoản khác không đọc được phiên. |
| 3. Kiểm soát lỗi | Giả lập timeout, gọi lặp và từ chối ghi file. Agent dừng đúng hạn, báo lỗi rõ và không sửa file khi chưa được duyệt. |
| 4. Đánh giá | Dùng pytest chạy cùng bộ câu hỏi cho RAG cố định và Agentic RAG. Giữ nguyên model và kho tài liệu để so sánh. |

**Theo dõi bằng LangSmith hoặc log JSON** — Ghi theo `run_id` tên node, tên công cụ, độ trễ, lỗi, token và chi phí. Loại bỏ khóa và dữ liệu nhạy cảm. So sánh tỷ lệ hoàn thành đúng, tỷ lệ trích dẫn đúng, độ trễ p95 và chi phí trung bình mỗi lượt trước khi thêm công cụ.

### Tài liệu triển khai

[LangGraph — Checkpoint](https://docs.langchain.com/oss/python/langgraph/persistence) · [Phê duyệt](https://docs.langchain.com/oss/python/langgraph/interrupts) · [Streaming](https://docs.langchain.com/oss/python/langgraph/streaming) · [OWASP — Phòng ngừa prompt injection](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html)
