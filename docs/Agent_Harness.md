# Coding Agent Harness — Thứ tự xây dựng các thành phần

Các bước 1–16 tạo bản cơ sở có thể tự sửa mã và kiểm tra kết quả. Các bước 17–21 phục vụ tác vụ dài và đánh giá chất lượng. Nhóm cuối là các phần mở rộng độc lập.

## Giai đoạn 1 — Nhận nhiệm vụ và gọi được model

1. **Agent State** — Lưu mục tiêu, lịch sử hội thoại và trạng thái hiện tại của nhiệm vụ.
2. **Model Interface** — Gửi yêu cầu đến LLM và nhận văn bản, yêu cầu gọi công cụ, lý do dừng và số token.
3. **Context Builder** — Ghép chỉ dẫn hệ thống, yêu cầu người dùng và lịch sử thành đầu vào cho mỗi lượt gọi model.
4. **User Interface** — Nhận nhiệm vụ, hiển thị phản hồi và cho phép người dùng hủy tác vụ.

**Tham khảo** — [Pi – API model, Agent và giao diện terminal](https://github.com/earendil-works/pi).

## Giai đoạn 2 — Khép kín vòng lặp với công cụ chỉ đọc

5. **Tool Registry** — Khai báo tên, chức năng, tham số và quyền cần thiết của từng công cụ.
6. **Permission Management** — Xác định thao tác nào được phép, cần hỏi người dùng hoặc bị từ chối.
7. **Workspace Reader** — Liệt kê, tìm kiếm và đọc mã nguồn trong phạm vi được cấp.
8. **Tool Executor** — Kiểm tra tham số và quyền, gọi công cụ rồi ghép kết quả với đúng yêu cầu của model.
9. **Budget & Stop Conditions** — Giới hạn số bước, thời gian, token và chi phí của mỗi nhiệm vụ.
10. **Agent Loop** — Lặp chu trình gọi model, thực hiện yêu cầu công cụ và cập nhật trạng thái đến khi có lý do dừng.

**Tham khảo** — [mini-swe-agent – vòng lặp tối giản](https://github.com/SWE-agent/mini-swe-agent), [AI SDK – Tool Calling](https://ai-sdk.dev/docs/ai-sdk-core/tools-and-tool-calling), [Anthropic – thiết kế công cụ](https://www.anthropic.com/engineering/writing-tools-for-agents), [OpenCode – phân quyền](https://opencode.ai/docs/permissions/).

## Giai đoạn 3 — Sửa mã, chạy lệnh và xác minh kết quả

11. **Tracing & Logging** — Ghi lại từng hành động, kết quả, lỗi và thời lượng để truy vết các thay đổi.
12. **Sandbox & Isolation** — Giới hạn phạm vi truy cập tệp, mạng và tài nguyên của mã được thực thi.
13. **Code Editing & Diff** — Áp dụng thay đổi, phát hiện xung đột và hiển thị phần mã đã sửa.
14. **Execution Runtime** — Chạy lệnh và bộ kiểm thử, thu đầu ra, quản lý tiến trình và xử lý hủy.
15. **Verification** — Đối chiếu bản sửa cuối cùng với yêu cầu, phạm vi thay đổi và kết quả kiểm thử.
16. **Error Recovery** — Phân biệt lỗi công cụ với lỗi mã nguồn, phát hiện vòng lặp và chọn khi nào thử lại hoặc dừng.

**Tham khảo** — [OpenTelemetry – Traces](https://opentelemetry.io/docs/concepts/signals/traces/), [Docker – cách ly môi trường](https://docs.docker.com/engine/security/), [Go – quản lý tiến trình với os/exec](https://pkg.go.dev/os/exec).

## Giai đoạn 4 — Đo chất lượng bản cơ sở

17. **Evaluation Runner** — Chạy Harness trên cùng tập nhiệm vụ trong các môi trường độc lập.
18. **Grading & Metrics** — Chấm kết quả từng bài và tổng hợp tỷ lệ giải đúng, chi phí, số token và độ trễ để so sánh các phiên bản.

**Tham khảo** — [Anthropic – đánh giá Agent](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents), [SWE-bench – đánh giá bản vá trên repository thực](https://github.com/SWE-bench/SWE-bench).

## Giai đoạn 5 — Duy trì tiến độ khi nhiệm vụ kéo dài

19. **Planning & Task Management** — Chia mục tiêu thành việc nhỏ, theo dõi quan hệ phụ thuộc và tiêu chí hoàn thành.
20. **Session Persistence & Resume** — Lưu trạng thái và các thay đổi đã thực hiện để tiếp tục sau gián đoạn mà không lặp thao tác.
21. **Context Management** — Chọn thông tin cần giữ, nén lịch sử cũ và truy xuất lại mã nguồn khi gần hết cửa sổ ngữ cảnh.

**Tham khảo** — [Anthropic – Harness cho tác vụ dài](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents), [Anthropic – Context Engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents).

## Giai đoạn 6 — Mở rộng tùy nhu cầu

Các thành phần dưới đây không phụ thuộc lẫn nhau. Mỗi mục ghi rõ phần lõi cần có trước.

- **Skills** (sau bước 3) — Nạp hướng dẫn chuyên biệt khi nhiệm vụ phù hợp.
- **Hooks** (sau bước 10) — Kích hoạt logic bổ sung tại các sự kiện trong vòng đời Agent.
- **MCP Client** (sau bước 12) — Kết nối công cụ bên ngoài với cơ chế gọi công cụ và kiểm soát quyền hiện có.
- **Long-term Memory** (sau bước 20) — Lưu và truy xuất kiến thức có thể tái sử dụng giữa các phiên.
- **Multi-Agent Orchestration** (sau bước 21) — Phân công nhiệm vụ, chia ngân sách, tách ngữ cảnh và tổng hợp kết quả từ các Agent con.

**Tham khảo** — [Claude Code – Hooks](https://code.claude.com/docs/en/hooks), [MCP – kiến trúc giao thức](https://modelcontextprotocol.io/docs/learn/architecture), [Agent Skills – đặc tả](https://agentskills.io/specification), [Anthropic – hệ thống nhiều Agent](https://www.anthropic.com/engineering/multi-agent-research-system).
