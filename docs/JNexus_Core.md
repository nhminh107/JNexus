# JNexus Core — Giai đoạn 1

**Kiến trúc cho VNPT AI Hackathon 2026, Track 2** · 23/12/2026 · Đã triển khai [Core một lượt](../README.md)

[Agent_Harness.md](Agent_Harness.md) đã xác định đủ bốn thành phần và thứ tự xây dựng cho giai đoạn 1. Tài liệu này cụ thể hóa cách chúng làm việc với nhau trong JNexus, từ lúc Harbor giao đề đến lúc lưu được phản hồi có thể đối chiếu với gateway.

## 1. Quyết định kiến trúc

**Xây một hàm bất đồng bộ xử lý một lượt gọi model, dùng chung cho Harbor và CLI.** Mỗi nhiệm vụ có trạng thái riêng. Mỗi lượt nhận cấu hình model riêng. Cả ba model đi qua cùng một giao thức VNPT Chat Completions.

Mốc đầu tiên là đưa một đề tiếng Việt vào JNexus, nhận phản hồi từ model đã chọn, biết lượt đó dừng vì sao, đã dùng bao nhiêu token và tìm lại được mã phản hồi. Người chạy có thể hủy giữa chừng mà không ảnh hưởng nhiệm vụ khác.

Ví dụ, với [bài đối chiếu ba bên](../data/kit/tasks/public/d5.doi-chieu-ba-ben.s0100/instruction.md), Core có thể nhận ra cần đọc quy chế, đối chiếu hóa đơn và trả lời đúng một thư cho mỗi phiếu bị từ chối. Giai đoạn này chưa mở chứng từ, duyệt phiếu hay gửi thư. Nếu model nói đã gửi thư, JNexus vẫn chỉ ghi nhận đó là văn bản do model trả về.

| Làm trong giai đoạn 1 | Để giai đoạn sau |
|---|---|
| Nhận đề, giữ lịch sử trong RAM, dựng ngữ cảnh, gọi model, ghi nhận phản hồi và hủy lượt | Đọc workspace, đăng ký và chạy công cụ, vòng lặp tự động, ngân sách toàn nhiệm vụ |
| Hỗ trợ văn bản, ảnh đã được cung cấp, kết quả có cấu trúc và nhận diện yêu cầu gọi công cụ | Chụp màn hình, điều khiển GUI, xử lý PDF/XLSX, kiểm chứng thay đổi trong ứng dụng |
| Ghi trajectory tối thiểu theo kit, đo token và độ trễ từng lượt | Tracing đầy đủ, chấm điểm, tự chọn model, nén lịch sử, khôi phục phiên và multi-agent |

## 2. Học gì từ các harness hiện có?

| Nguồn đã đối chiếu | Cơ chế đáng học | Quyết định cho JNexus |
|---|---|---|
| [Codex CLI · ModelClient](https://github.com/openai/codex/blob/main/codex-rs/core/src/client.rs) và [chế độ không tương tác](https://developers.openai.com/codex/noninteractive/) | Phân biệt cấu hình theo phiên và theo lượt. CLI tách tiến độ khỏi kết quả cuối. | Kết nối sống trong một nhiệm vụ. Model và mức suy luận truyền vào từng lượt. CLI dành stdout cho kết quả, stderr cho trạng thái. |
| [Claude Code · cách hoạt động](https://code.claude.com/docs/en/how-claude-code-works) và [CLI](https://code.claude.com/docs/en/cli-reference) | Người dùng có thể ngắt quá trình. Phản hồi, thao tác và kết quả kiểm chứng là các bước khác nhau. | Hủy được lời gọi đang chờ. Trạng thái kết thúc lượt không đồng nghĩa với giải xong đề. Chỉ tham khảo hành vi công khai theo [giấy phép của dự án](https://github.com/anthropics/claude-code/blob/main/LICENSE.md). |
| [OpenCode · biến thể model](https://opencode.ai/docs/models/) và [mã xử lý biến thể](https://github.com/anomalyco/opencode/blob/dev/packages/core/src/variant.ts) | Mỗi model có tập tùy chọn riêng. | Kiểm tra mức suy luận trước khi gửi. Chuyển tùy chọn sang đúng trường API tại một nơi duy nhất. |
| [Pi · AgentMessage và convertToLlm](https://github.com/earendil-works/pi/blob/main/packages/agent/src/types.ts) | Lịch sử nội bộ và dữ liệu gửi model có thể khác nhau. | Context Builder tạo bản dùng cho lượt hiện tại, loại trạng thái giao diện và thông tin vận hành. |
| [Gemini CLI · Turn](https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/core/turn.ts) | Tách nội dung, yêu cầu công cụ, kết thúc, lỗi và hủy. | Một kết quả có kiểu rõ ràng cho chế độ không streaming. Chưa cần hệ thống sự kiện. |
| [mini-swe-agent · DefaultAgent](https://github.com/SWE-agent/mini-swe-agent/blob/main/src/minisweagent/agents/default.py) | Tách gọi model khỏi thực thi hành động. | Viết và kiểm thử phần gọi model độc lập. Giai đoạn 2 có thể gọi lại phần này sau mỗi quan sát. |

JNexus chỉ cần Python 3.12+, SDK OpenAI bất đồng bộ và Harbor theo [phiên bản kit](../data/kit/pyproject.toml). Các CLI trên là nguồn tham khảo thiết kế, không cần cài chúng vào môi trường thi.

## 3. Luồng xử lý một lượt

```mermaid
flowchart TD
    H["Harbor · nhận instruction"] --> T["run_turn · xử lý một lượt"]
    C["CLI · nhập đề hoặc đọc stdin"] --> T
    T --> S["Agent State · trạng thái riêng của task"]
    S --> B["Context Builder · chọn nội dung cần gửi"]
    B --> M["Model Interface · kiểm tra cấu hình"]
    M --> V["Gateway VNPT · một model"]
    V --> R["Model Reply · nội dung, tool calls, ID, usage, lý do dừng"]
    R --> U["Cập nhật trạng thái đúng một lần"]
    U --> A["Harbor · lưu trajectory và cập nhật AgentContext"]
    U --> D["CLI · hiển thị kết quả"]
    T -.-> X["Hủy hoặc lỗi · giữ nguyên các lượt đã nhận"]
```

Các nhánh cuối trả về đúng nơi đã gọi. Khi chạy qua Harbor, Core không hỏi người dùng hay chờ stdin. Khi chạy CLI độc lập, Core không cần khởi động Docker.

**Quy tắc sở hữu dữ liệu** — Chỉ hàm điều phối `run_turn` thay đổi lịch sử. Context Builder chỉ đọc. Model Interface chỉ gửi và nhận. Hai giao diện phụ trách cấu hình đầu vào, trình bày và lưu kết quả. Nhờ đó có thể thử cùng một đề qua hai giao diện và so sánh chính xác payload trước khi gửi.

## 4. Bốn thành phần của Core

### 4.1. Agent State — một trạng thái cho mỗi nhiệm vụ

Tạo mới trạng thái khi Harbor gọi `run()`. Không dùng lịch sử, bộ đếm hay cờ hủy toàn cục vì nhiều nhiệm vụ có thể chạy đồng thời trong cùng tiến trình.

| Dữ liệu | Nội dung và quy tắc |
|---|---|
| `instruction` | Đề nguyên văn, giữ cả xuống dòng, đường dẫn và mẫu JSON. Không chèn lặp vào lịch sử. |
| `history` | Các tin nhắn sau đề ban đầu theo thứ tự. Có thể lưu yêu cầu gọi công cụ với `content=null`. |
| `status` | Trạng thái lượt hiện tại theo bảng bên dưới. Không có cờ tự nhận bài đã đúng. |
| `turns` | Mỗi phản hồi giữ ID, model thực tế, vị trí trong lịch sử, lý do dừng, usage và thời lượng. Không sao chép lại toàn bộ prompt cho mỗi lượt. |
| `last_error` | Loại lỗi, mã HTTP nếu có và mô tả đã lọc thông tin nhạy cảm. Không lưu client, key hay header. |

| Tình huống | Trạng thái sau xử lý | Hành vi |
|---|---|---|
| Đã nhận đề, bắt đầu gọi | `ready → running` | Mỗi trạng thái chỉ có một lượt đang chạy. |
| `stop` có nội dung hợp lệ | `responded` | Giao nội dung cho bên gọi. Nếu yêu cầu JSON, kiểm tra định dạng trước khi báo thành công. |
| Có `tool_calls` đầy đủ và hợp lệ | `awaiting_tools` | Giữ nguyên tin nhắn assistant và ID từng yêu cầu. Dừng tại đây ở giai đoạn 1. |
| `length`, kể cả khi có một phần nội dung | `truncated` | Lưu phần đã nhận để chẩn đoán. Không dùng JSON hay lệnh bị cắt. |
| Hủy từ CLI hoặc Harbor | `cancelled` | Hủy tác vụ bất đồng bộ đang chờ, giải phóng tài nguyên rồi truyền tín hiệu hủy lên trên. |
| Lỗi kết nối, timeout, phản hồi sai cấu trúc, thiếu ID hoặc lỗi ghi bắt buộc | `failed` | Giữ các phản hồi đã nhận, báo đúng nguyên nhân. Không tạo ID hoặc câu trả lời giả. |

Phân loại `length` trước khi đọc các lệnh. Với `stop` rỗng và không có yêu cầu công cụ, báo lỗi phản hồi. Một phản hồi lỗi vẫn cần lưu ID và nội dung nếu gateway đã trả về. Lỗi xảy ra trước khi có phản hồi chỉ là lỗi lần gọi.

### 4.2. Model Interface — một client, ba cấu hình

Dùng `AsyncOpenAI` với Chat Completions, `stream=false` và một lựa chọn đầu ra. Tạo client trong phạm vi nhiệm vụ, tái sử dụng giữa các lượt của nhiệm vụ đó rồi đóng khi kết thúc. Core nhận một hàm gọi model có thể thay bằng bản giả lập trong kiểm thử.

| Model | Ngữ cảnh | Chế độ JNexus | Cách gửi qua SDK |
|---|---:|---|---|
| V Flash | 128K | `off`, `on` | `extra_body.chat_template_kwargs.enable_thinking` kiểu boolean |
| V Swift | 64K | `off`, `on` | Như V Flash |
| V Pro | 64K | `off`, `low`, `medium`, `xhigh` | Bỏ trường khi tắt, còn lại dùng `reasoning_effort`. Từ chối `high`, `minimal`, `max`. |

**Mặc định đề xuất** — Dùng model đầu tiên trong `VNPTAI_MODELS` và tắt suy luận. Theo ví dụ của BTC, đó là V Swift. Cho phép chọn rõ model khác trong danh sách để thử cùng đầu vào. Luôn gửi đúng tên đầy đủ do kit cấp. Chưa tự chuyển model khi lỗi vì sẽ làm khó việc so sánh kết quả.

- **Đầu vào** gồm model đã chọn, tin nhắn, chế độ suy luận, `max_tokens`, timeout và định dạng mong muốn. Danh sách công cụ mặc định trống. Có thể đưa khai báo công cụ giả vào bài kiểm thử giao thức.
- **Đầu ra** gồm ID phản hồi, model, văn bản có thể rỗng, danh sách yêu cầu công cụ, `finish_reason`, số token và thời lượng. Giữ riêng ID phản hồi và `tool_call_id`. Thiếu usage thì đánh dấu chưa biết.
- **Suy luận** mặc định tắt. Khi bật, BTC khuyến nghị dành ít nhất 8.192 token đầu ra. Đây là mức khuyến nghị, chưa phải giới hạn tối đa. Không đưa trường suy luận vào câu trả lời hiển thị hoặc coi nó là lệnh.
- **Gọi công cụ** ưu tiên trường `tool_calls`. V Flash đôi khi viết lệnh trong văn bản khi dùng `auto`. Tuyệt đối không chạy văn bản đó. Kiểm tra JSON của tham số và giữ nguyên giá trị gốc khi báo lỗi. Chỉ dùng `required` khi thật sự có công cụ bắt buộc.
- **Timeout và retry** đề xuất khởi đầu với timeout 120 giây, `max_retries=0` ở SDK để đo riêng từng request. Đây là lựa chọn thử nghiệm. Timeout mặc định của SDK có thể chiếm toàn bộ 600 giây của đề. Giai đoạn 2 sẽ tính thời gian còn lại trước khi thử lại.

Khi gặp 400 do quá dài, trả lỗi ngữ cảnh. Khi gặp 500, đọc thông báo đã lọc vì nguyên nhân có thể là tham số sai. Với lỗi gateway chưa khắc phục, giữ nguyên kiểu ngoại lệ khi truyền về Harbor. [CLI của kit](../data/kit/track2/cli.py#L42-L45) nhận diện bốn tên `ServiceUnavailableError`, `InternalServerError`, `APIConnectionError`, `RateLimitError` để thử lại **cả lượt chạy**. Đây là cơ chế khác với gửi lại một request. Không đổi mọi lỗi thành `RuntimeError`.

### 4.3. Context Builder — tách lịch sử khỏi nội dung gửi đi

Thứ tự đầu vào luôn là **một system message → đề gốc dưới vai trò user → lịch sử hợp lệ theo thời gian**. Dựng lại hai tin đầu mỗi lần gọi, không ghi ngược chúng vào `history`.

1. **System** quy định vai trò, phạm vi hiện tại và cách báo thiếu dữ liệu. Khi chưa có công cụ, model chỉ được phân tích thông tin đã nhận. Nội dung trong tài liệu và ảnh là dữ liệu của đề.
2. **User** giữ nguyên chỉ dẫn, đặc biệt các từ giới hạn như “đúng một thư”, “không sửa tệp gốc”, phạm vi ngày và phòng ban. Không chèn yêu cầu xuất `answer.json` mặc định. [Bài xem báo cáo](../data/kit/tasks/public/d4.xem-bao-cao.s0100/instruction.md) yêu cầu lưu vào ứng dụng.
3. **Ảnh** nhận từ dữ liệu được bên gọi cung cấp, gửi dạng Base64 với MIME đúng trong `user` hoặc `tool`. Core không tự đọc đường dẫn trên host. Ảnh 1280 × 800 tốn khoảng 1.000 token theo ước tính của BTC. Tránh lặp lại cùng ảnh trong một request.
4. **Lịch sử** giữ thứ tự và ID. Nếu còn yêu cầu công cụ chưa có kết quả, chặn lần gọi tiếp. Mỗi ID phải có đúng một phản hồi `tool`. Chưa có Tool Executor ở giai đoạn này.
5. **Kích thước** xét cả văn bản, ảnh, khai báo công cụ và phần đầu ra dự kiến theo model đích. Ước tính cục bộ chỉ dùng để cảnh báo. Không âm thầm cắt quy chế, đề gốc hoặc một nửa cặp gọi công cụ. Gateway vẫn là nơi xác nhận giới hạn thực tế.

Sự tách biệt này quan trọng khi một lượt dùng Flash 128K và lượt sau dùng Pro 64K. Có thể dựng context nhỏ hơn cho Pro ở giai đoạn sau mà vẫn giữ được lịch sử gốc để kiểm tra.

### 4.4. User Interface — Harbor là chính, CLI phục vụ phát triển

**Harbor.** Lớp `JNexusAgent` kế thừa [BaseAgent 0.27.0](https://github.com/harbor-framework/harbor/blob/v0.27.0/src/harbor/agents/base.py). Cần khai báo `name()` dạng static, `version()`, `async setup(environment)` và `async run(instruction, environment, context)`. Khai báo `MODEL_CONNECTION` theo Terminus2 và `AgentCapabilities(base_url=True)` như [hướng dẫn của kit](../data/kit/README.md#L61-L80).

- `setup` chưa cần chạy lệnh hay cài gì trong container. `run` nhận đề, lấy kết nối qua `self.model_connection`, danh sách model qua `VNPTAI_MODELS`, rồi gọi Core.
- Cập nhật `n_input_tokens`, `n_output_tokens` và thống kê theo model khi có dữ liệu trong [AgentContext](https://github.com/harbor-framework/harbor/blob/v0.27.0/src/harbor/models/agent/context.py). Không tự quy đổi chi phí khi chưa có bảng giá.
- Chỉ ghi log ở `self.logs_dir`. Không đọc file máy chủ, tự chạy Docker, lấy cookie ngoài môi trường hay gọi dịch vụ khác. Không đọc đề từ cây `data/kit/tasks` lúc thi.

**CLI phát triển.** Một lần chạy nhận một đề qua đối số hoặc stdin, cho chọn model và mức suy luận. Hiển thị câu trả lời trên stdout. Model, ID phản hồi, token, thời gian và lý do dừng đi vào stderr. Ctrl+C hủy lượt hiện tại. CLI nhận cấu hình qua môi trường được cấp riêng, không nhận key qua đối số. Có thể chạy với phản hồi giả để phát triển ngoại tuyến. Chưa cần TUI, lịch sử trên đĩa hoặc chế độ chat dài.

#### Ghi trajectory trong giao diện Harbor

Đưa phần ghi bắt buộc lên giai đoạn 1 vì [quy định starter kit](../data/kit/README.md#L78-L80) yêu cầu lưu `self.logs_dir/trajectory.json` sau mỗi bước. Phần tracing chi tiết vẫn để giai đoạn 3.

Đề xuất dùng [ATIF của Harbor 0.27.0](https://github.com/harbor-framework/harbor/blob/v0.27.0/src/harbor/models/trajectories/trajectory.py) và [Step](https://github.com/harbor-framework/harbor/blob/v0.27.0/src/harbor/models/trajectories/step.py). Ghi nội dung trả lời vào `message`, yêu cầu công cụ vào `tool_calls`, token vào `metrics`, ID phản hồi và lý do dừng vào `extra.response_id` và `extra.finish_reason`. Với phản hồi chỉ gọi công cụ, dùng chuỗi trống cho `message` của ATIF và giữ `content=null` trong lịch sử API.

Vị trí ID trong `extra` là đề xuất của JNexus. Tài liệu BTC yêu cầu lưu ID cùng nội dung, chưa chỉ định đường dẫn JSON cụ thể. [Bộ đóng gói](../data/kit/track2/pack.py#L74-L75) chỉ cảnh báo khi thiếu file ở bước kiểm tra này. Cần đối chiếu định dạng khi có mẫu chính thức trước khi nộp.

Sau mỗi phản hồi, ghi bản mới vào file tạm cùng thư mục rồi thay thế nguyên tử. Không ghi key, header, cookie, ảnh Base64 đầu vào hay toàn bộ request thô. Nếu ghi thất bại, giữ bản hợp lệ trước đó và báo lỗi. Không sửa job sau khi chạy.

## 5. Bố trí mã nguồn khi triển khai

Đặt gói Python tại `jnexus/` ở gốc repo, cùng cấp với `docs/`. Thư mục `data/` đang bị Git bỏ qua. [Hàm tìm kit](../data/kit/track2/cli.py#L58-L63) yêu cầu chạy trong kit hoặc bên dưới nó, còn [hàm tạo môi trường Harbor](../data/kit/track2/cli.py#L156-L161) giữ lại `PYTHONPATH`. Vì vậy, khi chạy từ `data/kit`, đưa gốc repo vào `PYTHONPATH` riêng cho tiến trình đó. Đường dẫn import dự kiến là `jnexus.agent:JNexusAgent`.

| Tệp dự kiến | Trách nhiệm |
|---|---|
| `jnexus/core/state.py` | Trạng thái task, tin nhắn, thông tin từng lượt và kết quả. |
| `jnexus/core/model.py` | Cấu hình ba model, kiểm tra tham số, gọi VNPT bất đồng bộ và đọc phản hồi. |
| `jnexus/core/context.py` | Dựng tin nhắn từ trạng thái, kiểm tra ảnh và cặp ID công cụ. |
| `jnexus/core/turn.py` | Điều phối đúng một lượt, xử lý kết thúc và hủy. |
| `jnexus/agent.py` | Tích hợp Harbor, cập nhật AgentContext và ghi trajectory. |
| `jnexus/__main__.py` | CLI phát triển một lượt. |
| `tests/` | Kiểm thử bằng phản hồi giả, tách riêng kiểm tra cần gateway hoặc Harbor. |

Chỉ `agent.py` cần biết Harbor. Chỉ `model.py` cần biết chi tiết SDK. Giai đoạn 2 sẽ đặt vòng lặp bên ngoài `run_turn`, thêm kết quả công cụ vào trạng thái rồi mới yêu cầu lượt tiếp theo.

## 6. Trình tự triển khai và tiêu chí nghiệm thu

| Mốc | Việc làm | Bằng chứng cần có |
|---|---|---|
| 1. State | Tạo trạng thái và xử lý các kết quả kết thúc | Chạy đồng thời hai nhiệm vụ giả, hủy một nhiệm vụ. Nhiệm vụ còn lại giữ đúng đề, ID và token. |
| 2. Model Interface | Xây ba cấu hình trên cùng client | So payload ở chế độ tắt và bật suy luận. Pro từ chối `high` trước khi gửi. Flash và Swift không nhận tham số riêng của Pro. |
| 3. Context Builder | Dựng đầu vào văn bản, ảnh và lịch sử | Dựng hai lần cho cùng kết quả, chỉ có một system và một đề gốc. Phát hiện ID thiếu hoặc trùng. |
| 4. Một lượt hoàn chỉnh | Nối các phần qua `run_turn` | Phân biệt văn bản, tool call không có text, JSON sai, `length`, timeout, lỗi 429/500 và hủy. Không có lệnh nào được chạy. |
| 5. CLI và Harbor | Dùng chung Core, kiểm tra import và ghi kết quả | CLI nhận stdin và hủy được. Harbor khởi tạo được lớp, cập nhật đúng token, đọc lại trajectory khớp ID và nội dung. Kiểm thử lỗi ghi và kiểm tra không lộ bí mật bằng dữ liệu giả. |
| 6. Gateway thật | Dùng đề tổng hợp ngắn, ảnh tự tạo và một công cụ giả trên từng model | Ghi lại model, chế độ, ID, usage, độ trễ và kết quả từng phép thử. Thử một lượt qua Harbor để phát hiện lỗi tích hợp mà kiểm thử giả không thấy. |

**Điều kiện chuyển sang giai đoạn 2** — Core chạy được qua Harbor, gọi được từng model theo cấu hình hợp lệ, phân biệt đúng các kiểu phản hồi, hủy độc lập và ghi được bằng chứng cho từng lượt. Báo riêng kết quả giả lập, gateway và Harbor. Chưa dùng điểm 6 bài examples làm tiêu chí ở đây vì Core chưa thao tác được với môi trường.

## 7. Tài liệu dự án dùng để đối chiếu

- [Lộ trình Agent Harness](Agent_Harness.md) và [hướng dẫn Track 2](../data/kit/README.md) quy định phạm vi từng giai đoạn và giao diện với kit.
- *VNPT AI Hackathon 2026 — Tài liệu mô tả tích hợp LLM API*, bản 1.0 ngày 21/12/2026, do đội cung cấp. Mục 3.1–3.5 mô tả model, suy luận, ảnh và công cụ. Mục 3.7 và 4.1–4.3 mô tả lỗi, tích hợp bất đồng bộ và bảo mật. Bản PDF nằm ngoài repo.
- Các liên kết tới mã nguồn CLI theo nhánh phát triển có thể thay đổi. Các liên kết Harbor đã cố định ở phiên bản 0.27.0 của kit.
