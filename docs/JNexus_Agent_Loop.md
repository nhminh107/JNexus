# JNexus — Giai đoạn 2 · Vòng lặp với công cụ chỉ đọc

**Trạng thái** · Đã triển khai bước 5–7 ngày 23/12/2026. Bước 8–10 vẫn là đề xuất. Phạm vi là bước 5–10 của [Agent Harness](Agent_Harness.md), tiếp nối [Core một lượt](JNexus_Core.md).

## 1. Mục tiêu và lựa chọn kiến trúc

**Giữ một agent, một model cho mỗi lần chạy và một vòng lặp bên ngoài `run_turn`.** Model chọn thông tin cần xem. Harness quyết định yêu cầu nào hợp lệ, có được đọc hay không, còn đủ ngân sách không và bằng chứng nào sẽ được trả về. Harbor vẫn quản lý container.

Mốc nghiệm thu đầu tiên là một đề có câu trả lời chỉ nằm trong tệp của container. Agent phải tự tìm tệp, đọc đúng đoạn, dùng kết quả đó trong lượt tiếp theo và trả lời kèm vị trí nguồn. Thay nội dung tệp mà giữ nguyên đề thì đáp án cũng phải thay đổi. Đây là phép thử còn thiếu sau [smoke test giai đoạn 1](../tests/smoke_gateway.py), vốn dừng ngay khi model yêu cầu gọi công cụ.

### Dữ liệu quyết định thứ tự làm

Đã rà 100 thư mục `tasks/public/*/environment` của bản `public-100`. Đếm mỗi bài một lần cho mỗi nhóm đuôi tệp bên dưới các thư mục `files`, `logs`, `chia_se`, `config`, `backup`, `ho_so`, `du_lieu_cu`. Loại thư mục dịch vụ, dữ liệu khởi tạo và bộ chấm khỏi thống kê.

| Mốc | Nhóm tệp được bổ sung | Bài có nhóm này | Bài có ít nhất một nhóm tính đến mốc này |
|---|---|---:|---:|
| 2A | Văn bản, CSV, log, cấu hình thông thường | 23 | 23 |
| 2B.1 | PDF | 66 | 66 |
| 2B.2 | XLSX | 22 | 76 |
| 2B.3 | PNG/JPEG | 28 | 81 |

Nhóm đầu gồm `.txt`, `.csv`, `.log`, `.json`, `.ini`, `.conf`, `.service`, `.jobs`, `.md`, `.xml`. Số 81 đo sự hiện diện của tệp, chưa xét quyền truy cập, khả năng giải mã hay mức độ hoàn thành bài. PDF có thể chỉ chứa ảnh. Một bài có thể vừa cần đọc tệp vừa phải thao tác web.

- **2A** khép kín cả sáu bước với ba công cụ đơn giản. Chốt giao thức, quyền và giới hạn trước khi thêm định dạng.
- **2B** giữ nguyên vòng lặp, bổ sung ba công cụ đọc theo định dạng. Đo hiệu quả từng lần bổ sung, ưu tiên PDF.
- **Ngoài phạm vi** gồm sửa tệp, xuất bài làm, gửi thư, gọi web nghiệp vụ, thao tác GUI, shell tùy ý, chạy mã do model viết và tự cài gói. Với [bài chỉ xem được trên màn hình](../data/kit/tasks/public/d4.xem-bao-cao.s0100/instruction.md), báo rõ còn thiếu khả năng thao tác GUI. Không tìm dữ liệu nội bộ của ứng dụng để thay thế.

## 2. Căn cứ từ các harness

Các liên kết mã nguồn trong bảng trỏ tới commit đã đọc. Đối với Claude Code, phần tham khảo giới hạn ở hành vi trong tài liệu công khai.

| Nguồn | Điều quan sát được | Áp dụng vào JNexus |
|---|---|---|
| [Codex · Registry](https://github.com/openai/codex/blob/11be221f5a8623e7a9e32b446a26106eec7ccca4/codex-rs/core/src/tools/registry.rs#L482) và [Router](https://github.com/openai/codex/blob/11be221f5a8623e7a9e32b446a26106eec7ccca4/codex-rs/core/src/tools/router.rs#L220) | Tách công cụ đã đăng ký khỏi công cụ được đưa ra sử dụng. | Từ cùng một khai báo, tạo danh sách gửi model và bảng tra lúc thực thi. Kiểm tra lại công cụ có trong lượt hiện tại. |
| [OpenCode · Read](https://github.com/anomalyco/opencode/blob/0ba8cb07adf79ac1efe4325ba65aa33279d6b28e/packages/core/src/tool/plugin/read.ts#L21) và [phân quyền](https://opencode.ai/docs/permissions/) | Đọc phân trang, kiểm tra quyền trên tài nguyên. Một thao tác có thể liên quan nhiều tài nguyên. | Giới hạn đầu ra ngay trong reader. Tìm kiếm phải kiểm tra từng tệp con, kể cả khi thư mục gốc được phép đọc. |
| [Claude Code · Permissions](https://code.claude.com/docs/en/permissions) và [Gemini CLI · Scheduler](https://github.com/google-gemini/gemini-cli/blob/2c4e541ce7e0b0b01800f46a6c64c35a4c316979/packages/core/src/scheduler/policy.ts#L94) | Quyền phụ thuộc hành động, tài nguyên và khả năng hỏi người dùng. Gemini xử lý riêng trường hợp cần xác nhận trong chế độ không tương tác. | Dùng ba quyết định `allow / ask / deny`. Harbor chuyển `ask` thành từ chối có lý do, tránh treo batch. |
| [Pi · Agent Loop](https://github.com/earendil-works/pi/blob/ce15659d41909fb4e43b6df9f5a069815f881fe3/packages/agent/src/agent-loop.ts#L270) | Đưa kết quả công cụ trở lại lịch sử, xử lý riêng nhóm lệnh trong phản hồi bị cắt. | Không chạy bất kỳ lệnh nào khi `finish_reason=length`. Trước lượt tiếp theo phải ghép đủ ID. |
| [mini-swe-agent · DefaultAgent](https://github.com/SWE-agent/mini-swe-agent/blob/eea7bc9f9c5eed05a176203c4eb8734c95d26e1e/src/minisweagent/agents/default.py#L130) | Kiểm tra giới hạn trước khi hỏi model, tách hỏi model khỏi chạy hành động. | Giữ vòng lặp ngắn. Kiểm tra ngân sách trước từng lần gọi model và trước từng công cụ. |
| [AI SDK · Tool Calling](https://ai-sdk.dev/docs/ai-sdk-core/tools-and-tool-calling) và [Anthropic · thiết kế công cụ](https://www.anthropic.com/engineering/writing-tools-for-agents) | Schema mô tả đầu vào cũng phục vụ kiểm tra. Phân trang và lọc giúp giảm lượng dữ liệu trả về. | Dùng một JSON Schema cho mỗi công cụ, trả vị trí nguồn và cách đọc tiếp, không đẩy toàn bộ tệp vào lịch sử. |

## 3. Luồng thực thi và trách nhiệm

```mermaid
flowchart TD
    A["Harbor hoặc CLI thử nghiệm"] --> B["Tạo trạng thái, quyền và ngân sách riêng cho task"]
    B --> C{"Còn ngân sách cho lượt mới?"}
    C -->|Có| D["run_turn · gọi một model VNPT"]
    D --> E["Cập nhật usage và ghi phản hồi"]
    E --> F{"Kết quả lượt"}
    F -->|Văn bản| G["Kết thúc với câu trả lời"]
    F -->|Cắt hoặc lỗi giao thức| H["Dừng có lý do"]
    F -->|Yêu cầu công cụ| I["Kiểm tra toàn bộ ID và số lệnh"]
    I -->|Hợp lệ| J["Tra registry, kiểm schema và quyền từng lệnh"]
    I -->|Không hợp lệ| H
    J -->|Cho phép và đủ ngân sách| K["Reader cố định trong container qua Harbor"]
    J -->|Từ chối hoặc sai tham số| L["Kết quả lỗi theo ID"]
    K --> M["Ghép kết quả, cập nhật lịch sử và trajectory"]
    L --> M
    M --> C
    C -->|Không| H
```

Mỗi lần chạy giữ một client từ [gateway](../jnexus/core/model.py). Một **lượt model** là một lần gửi Chat Completions. Một **lần gọi công cụ** là một phần tử trong `tool_calls`. Ví dụ, một phản hồi yêu cầu đọc hai tệp rồi một phản hồi tổng hợp tiêu tốn hai lượt model và hai lần gọi công cụ.

| Thành phần | Quyền thay đổi trạng thái |
|---|---|
| [run_turn](../jnexus/core/turn.py) | Giữ nguyên quyền ghi tin `assistant`, `Reply`, thời lượng và trạng thái từng lượt. Cả phản hồi sai cũng được giữ khi đã nhận. |
| Vòng lặp mới | Sở hữu lần chạy, nối tin `tool` theo thứ tự, cập nhật bộ đếm và lý do dừng. Chỉ một vòng lặp được điều khiển cùng trạng thái. |
| Registry, policy, executor, reader | Nhận đầu vào và trả kết quả. Không gọi model, tự chèn lịch sử hoặc mở rộng quyền. |
| [Adapter Harbor](../jnexus/agent.py) | Cung cấp quyền gọi `environment.exec` cho reader, nhận thông báo sau mỗi bước để cập nhật ATIF và AgentContext. |
| [CLI](../jnexus/__main__.py) | Giữ hành vi một lượt hiện tại. Thử vòng lặp bằng dữ liệu giả trong bộ nhớ khi bật rõ chế độ thử. Không ngầm dùng thư mục hiện tại làm workspace. |

## 4. Bước 5 · Tool Registry

Một bảng tra tĩnh theo tên là đủ. Mỗi mục gồm tên, mô tả khi nào nên dùng, JSON Schema, hành động cần cấp quyền, hàm xử lý và giới hạn đầu ra. Tên trùng làm khởi tạo thất bại. Chỉ gửi tên, mô tả và schema của các mục đang khả dụng tới VNPT. Không cần cơ chế plugin hay MCP trong giai đoạn này.

**Bộ công cụ đề xuất** — Tất cả đường dẫn thuộc container. Mỗi tham số số nguyên có cận dưới và trên. Cấm trường thừa, không tự ép chuỗi thành số. Các giới hạn dưới đây là cấu hình thử nghiệm.

| Công cụ | Đầu vào chính | Dữ liệu trả về và giới hạn |
|---|---|---|
| `list_dir` | `path`, `offset`, `limit` | Tên, loại, kích thước, sắp theo tên. Một cấp, tối đa 50 mục. Gốc ảo chỉ liệt kê các thư mục đã cấp. |
| `search_text` | `path`, `query`, `cursor` | Tìm chuỗi nguyên văn, tối đa 20 kết quả có đường dẫn, số dòng và đoạn khớp. Không nhận regex hoặc cờ shell. |
| `read_text` | `path`, `start_line`, `line_count` | Dòng đánh số từ 1, tối đa 120 dòng. Đọc UTF-8/UTF-8 BOM. Trả lỗi mã hóa khi chưa giải mã được. |
| `read_pdf` | `path`, `page`, `mode` | Tổng số trang và một trang văn bản hoặc ảnh. Nếu thiếu lớp chữ, báo rõ rồi cho phép yêu cầu ảnh trang khi có bộ kết xuất. |
| `read_sheet` | `path`, tùy chọn `sheet`, `range` | Không có tên sheet thì liệt kê sheet. Có vùng A1 thì trả tọa độ và giá trị tối đa 200 ô. Phân biệt công thức với giá trị lưu sẵn, không tính lại. |
| `view_image` | `path`, tùy chọn `crop` | Một ảnh PNG/JPEG kèm kích thước gốc và vùng đã lấy. Tối đa 1 megapixel sau xử lý. Tọa độ tính theo pixel ảnh gốc. |

Đưa ba công cụ 2A vào lượt đầu nếu có vùng đọc hợp lệ. Với 2B, chỉ bật khi môi trường có khả năng xử lý và vùng đọc có định dạng tương ứng hoặc đề chỉ rõ tệp đó. Kiểm tra khả năng bằng thao tác cố định có thời hạn, không cài thư viện bên trong nhiệm vụ. Nếu không có bộ đọc, trả `unsupported_format` hoặc báo thiếu khả năng ngay từ đầu.

## 5. Bước 6 · Permission Management

**Cấp quyền theo phạm vi của từng nhiệm vụ.** Tạo danh sách vùng đọc trước lượt đầu từ cấu hình tin cậy của harness. Lấy giao với các vị trí đầu vào được đề cho phép. Model chỉ chọn tài nguyên trong phạm vi đó. Thư, PDF, ảnh, tên tệp và kết quả công cụ đều là dữ liệu, không thể tự cấp quyền.

| Tình huống | Quyết định |
|---|---|
| Đề chỉ định một tệp trong `/app/files` | Ưu tiên cấp đúng tệp. Quyền duyệt thư mục cha chỉ hiển thị mục được phép. |
| Đề yêu cầu duyệt cả thư mục | Cho phép đọc dưới đúng gốc đó. Các gốc ứng viên gồm `/app/files`, `/app/logs`, `/app/config`, `/app/chia_se`, `/app/backup`, `/app/ho_so`, `/app/du_lieu_cu`. Không tự bật tất cả. |
| Phạm vi không xác định hoặc cần hỏi thêm | CLI tương tác có thể hỏi một lần cho tài nguyên cụ thể trong vùng hợp lệ. Harbor và CLI không tương tác trả `approval_unavailable`. |
| Host, thư mục chấm, dữ liệu khởi tạo dịch vụ, `/app/.session`, `/app/.gui_token`, khóa đội, đường dẫn ngoài vùng, thao tác ghi hoặc mạng | Từ chối cố định. Không đưa vào danh sách, kết quả tìm kiếm hay nội dung lỗi. |
| Tệp cấu hình nhạy cảm trong bài sửa cấu hình | Mặc định chặn tệp ẩn. Chỉ xem xét ngoại lệ cho đúng tệp dữ liệu giả của đề khi có bộ đọc lọc trường được duyệt. Chưa có bộ lọc thì báo thiếu dữ liệu. |

Thứ tự ưu tiên là từ chối cố định, kiểm tra phạm vi, rồi mới xét quyền cụ thể. Không suy ra quyền đọc toàn bộ `/app` từ một đường dẫn xuất bài. Phân biệt [cấu hình nghiệp vụ trong container](../data/kit/tasks/public/d3.sua-cau-hinh.s0100/instruction.md) với bí mật kết nối của đội.

**Cách xác định phạm vi trong bản đầu** — Chỉ lấy các đường dẫn đầu vào xuất hiện trong đề gốc do Harbor truyền vào. Đối chiếu theo từng thành phần đường dẫn với tập gốc cố định. Giữ quyền đọc đúng tệp khi đề nêu đích danh một tệp. Chỉ mở rộng xuống cây con khi đề giao rõ một thư mục. Nếu đề chỉ cho phép đọc qua giao diện, danh sách đường dẫn đọc trực tiếp là rỗng. Khi có mâu thuẫn hoặc thiếu thông tin, báo giới hạn thay vì tự mở rộng. Không dùng tên task, dữ liệu mẫu trên host hoặc đoạn văn do model sinh để xác định quyền.

## 6. Bước 7 · Workspace Reader

[Kit Track 2](../data/kit/README.md#L75-L80) giới hạn cách tương tác với môi trường. Chọn [environment.exec của Harbor 0.27.0](https://github.com/harbor-framework/harbor/blob/v0.27.0/src/harbor/environments/base.py#L1437) làm đường duy nhất cho các thao tác đọc ở giai đoạn này.

1. Adapter nhận yêu cầu đã qua policy. Gọi một chương trình đọc cố định trong container với dữ liệu đầu vào được mã hóa riêng. Tên tệp và chuỗi tìm kiếm không được ghép trực tiếp vào lệnh. Không cung cấp `run_shell`, tham số mã nguồn hay tùy chọn đổi người dùng cho model.
2. Kiểm tra đường dẫn ngay trong container. Loại đường dẫn vượt gốc, ký tự NUL, liên kết tượng trưng ở mọi cấp và tệp đặc biệt. Đi từ thư mục đã cấp bằng [thao tác tương đối theo file descriptor](https://docs.python.org/3.12/library/os.html#os.open), mở chỉ đọc và kiểm tra chính đối tượng đã mở. Nếu môi trường không hỗ trợ kiểm tra cần thiết thì từ chối.
3. Dùng cùng quy tắc khi liệt kê, tìm và đọc. Quét tuần tự theo thứ tự ổn định, giới hạn 100 tệp hoặc 2 MiB đầu vào mỗi lượt tìm. Khi chạm giới hạn, đánh dấu chưa quét hết. Đừng biến kết quả một phần thành kết luận “không tìm thấy”.
4. Giới hạn trước khi dữ liệu đi ra khỏi container. Mỗi kết quả văn bản tối đa 8 KiB sau mã hóa UTF-8, cắt tại ranh giới ký tự và cung cấp vị trí tiếp theo. Với một dòng quá dài, vị trí gồm số dòng và độ lệch trong dòng. Cursor gắn với truy vấn và vùng đọc, kiểm tra lại quyền khi dùng tiếp.
5. Đọc tài liệu trong bộ nhớ với giới hạn dung lượng gốc, dung lượng giải nén và số pixel trước khi kết xuất. Không chạy macro, tải tham chiếu ngoài hay ghi tệp tạm trong workspace. Nếu chỉ có thể xử lý bằng cách vi phạm các giới hạn này, báo không hỗ trợ.

Kết quả đi qua bộ lọc dữ liệu nhạy cảm trước khi vào cả model lẫn log. Chỉ trả thông tin cần cho câu hỏi. Lỗi hướng dẫn cách sửa tham số hoặc đọc tiếp, không trả nguyên stderr, biến môi trường hay stack trace.

## 7. Bước 8 · Tool Executor

Một phản hồi có thể chứa nhiều yêu cầu. Bản đầu gửi `parallel_tool_calls=false` để giảm số tình huống phải xử lý. Nếu gateway vẫn trả nhiều lệnh, executor xử lý tuần tự theo thứ tự model đưa ra. Các task độc lập vẫn chạy đồng thời qua Harbor.

### Quy trình xử lý

1. Kiểm tra toàn bộ nhóm trước khi đọc. Xác định lý do dừng, số lệnh và tính duy nhất của từng ID trong cả nhiệm vụ. Một ID rỗng hoặc lặp làm cả nhóm không thể ghép kết quả tin cậy.
2. Với mỗi yêu cầu, tra công cụ đang được phép dùng trong lượt này. Kiểm tra kiểu và miền giá trị theo schema cục bộ, sau đó kiểm tra quyền trên tài nguyên cụ thể.
3. Đặt thời hạn cho từng thao tác rồi gọi reader. Kiểm tra mã thoát, định dạng trả về và kích thước. Sau mỗi thao tác cập nhật số lần gọi, thời gian và bằng chứng.
4. Trả đúng một tin `role=tool` cho từng `tool_call_id` hợp lệ trước khi gọi model lần nữa. Giữ nguyên tin `assistant` chứa `tool_calls`. Không gộp hai ID vào một tin, không lặp lại đề ban đầu.
5. Với kết quả văn bản, `content` là chuỗi JSON chứa `ok`, `source`, `data`, `truncated`, `next_cursor` hoặc `error`. Với ảnh, dùng phần mô tả nguồn và `image_url` trong cùng tin `tool`. Kiểm tra riêng đường truyền ảnh theo vai trò này trên cả ba model.

### Phân biệt lỗi có thể gửi lại cho model và lỗi buộc dừng

| Tình huống | Hành vi |
|---|---|
| Tên công cụ lạ, sai schema dù JSON hợp lệ, vượt quyền, không tìm thấy, định dạng chưa hỗ trợ | Trả lỗi ngắn theo đúng ID. Không gọi reader khi sai quyền hoặc tham số. Model có thể sửa trong ngân sách còn lại. |
| Lỗi đọc hoặc công cụ quá hạn | Trả `read_error` hoặc `tool_timeout` nếu còn thời gian. Không tự chạy lại. |
| Chuỗi arguments hỏng JSON, thiếu tên hoặc ID, trùng ID, phản hồi bị cắt | Giữ quy tắc nghiêm ngặt của [classify](../jnexus/core/turn.py). Dừng cả nhóm trước khi đọc. Không tạo ID giả, không chuyển lệnh trong văn bản thành thao tác. |
| Người dùng hủy, hết thời gian toàn nhiệm vụ hoặc mất kết nối với môi trường | Ngừng cấp việc mới, lưu phần đã có và các ID chưa hoàn thành. Không gửi lịch sử dang dở đến gateway. Truyền tín hiệu hủy hoặc lỗi hạ tầng lên Harbor. |
| Lỗi gateway | Giữ loại ngoại lệ do SDK trả về để [kit xử lý retry](../data/kit/track2/cli.py#L42-L45). Không lồng thêm vòng retry toàn nhiệm vụ. |

**Ví dụ kiểm tra ghép ID** — Nếu phản hồi có lệnh A đọc tài liệu hợp lệ và B đọc ngoài vùng, A nhận dữ liệu, B nhận `permission_denied`. Chỉ A chạm reader. Nếu A và B dùng cùng ID, số lần chạm reader phải bằng 0. Với cả hai trường hợp, không tuyên bố đã giải xong đề.

## 8. Bước 9 · Budget và điều kiện dừng

100 bài public và 6 bài ví dụ trong kit đều đặt thời hạn agent 600 giây. Các giá trị còn lại dưới đây là **mức thử ban đầu** để đo trên nhiệm vụ đọc. Không có cơ sở suy ra chi phí tiền tệ từ số token hiện có.

| Giới hạn mỗi nhiệm vụ | Mức đề xuất | Cách áp dụng |
|---|---:|---|
| Thời gian | 540 giây | Dùng đồng hồ đơn điệu từ đầu `run`, chừa 60 giây cho khâu kết thúc và chênh lệch với Harbor. Nếu thời hạn bên ngoài ngắn hơn, lấy mức ngắn hơn có dự phòng. |
| Request tới model | 8 | Tính ngay khi gửi, kể cả request lỗi. Lượt 8 bỏ khai báo tools và yêu cầu tổng hợp từ bằng chứng hiện có. |
| Yêu cầu công cụ | 12, tối đa 3 trong một phản hồi | Tính cả yêu cầu bị từ chối và sai schema. Nếu cả nhóm vượt hạn mức, dừng trước khi chạy bất kỳ lệnh nào của nhóm. |
| Thời gian mỗi thao tác | Model 120 giây, đọc thông thường 10 giây, đọc tài liệu 20 giây | Lấy giá trị nhỏ hơn giữa giới hạn riêng và thời gian còn lại. Đặt cả timeout Harbor lẫn thời hạn chờ của vòng lặp. |
| Token cộng dồn | 48.000, gồm đầu vào và đầu ra của mọi lượt | Cộng `usage.total_tokens` sau từng phản hồi. Một đoạn lịch sử gửi lại ba lần được tính trong cả ba request. |
| Token sinh mỗi lượt | 2.048 khi tắt suy luận | Kế thừa mặc định Core. Khi thử suy luận, dự trù 8.192 token đầu ra theo cấu hình đã chọn. |
| Chi phí tiền tệ | Chưa xác định | Giữ `cost_usd` trống. Dùng số token làm giới hạn tài nguyên thay thế đến khi có đơn giá chính thức. |

**Trước mỗi request**, dựng payload đúng một lần. Tách phần ước tính trong [check_size](../jnexus/core/context.py) thành số liệu dùng được cho hai phép so sánh độc lập.

- **Cửa sổ ngữ cảnh** xét đầu vào của riêng request sắp gửi cộng với mức sinh tối đa. Giới hạn theo [model.py](../jnexus/core/model.py) là 64K cho Swift/Pro, 128K cho Flash.
- **Quota nhiệm vụ** xét tổng đã dùng ở các lượt trước cộng với đầu vào dự kiến và phần sinh dự trù của lượt mới. Nếu không đủ, thử cấu hình tổng hợp cuối không kèm công cụ khi vẫn còn chỗ. Nếu vẫn quá giới hạn thì dừng, không âm thầm cắt lịch sử.

Ước tính có sai số nên trần token là giới hạn điều phối, không đảm bảo gateway không bao giờ tính vượt. Nếu thiếu usage, giữ số thực đo riêng, dự trù bảo thủ theo đầu vào ước tính và `max_tokens`, gắn cờ `usage_incomplete`. Không báo phần ước tính trong số liệu thực đo của Harbor.

Ví dụ, sau khi đã dùng 39.000 token, request có đầu vào ước tính 8.000 và dự trù sinh 2.048 sẽ đưa tổng lên 49.048. Request này vẫn vừa cửa sổ 64K của Swift nhưng vượt ngân sách 48.000 của nhiệm vụ. Nếu bỏ khai báo công cụ và dự trù 512 token cho câu trả lời cuối giúp tổng nằm trong mức cho phép, vòng lặp được gửi lượt tổng hợp đó.

### Kết thúc như thế nào?

Giữ [Status](../jnexus/core/state.py) để mô tả lượt model. Thêm một `stop_reason` cho cả lần chạy. Ví dụ, model vừa trả `awaiting_tools` nhưng vòng lặp có thể dừng vì `tool_limit`. Không đổi trạng thái lượt đó thành `responded`.

| Lý do dừng | Ý nghĩa |
|---|---|
| `final_answer` | Model trả nội dung hợp lệ, không còn công cụ đang chờ. Lưu số lần đọc thành công và nguồn đã quan sát để biết câu trả lời có bằng chứng hay chưa. |
| `step_limit`, `tool_limit`, `token_limit`, `deadline`, `context_limit` | Cạn một loại ngân sách. Không tạo câu trả lời thành công thay model. |
| `truncated`, `protocol_error` | Đầu ra không thể sử dụng an toàn. Không thực thi lệnh dở dang. |
| `cancelled`, `gateway_error`, `environment_error`, `trajectory_error` | Ghi chẩn đoán đã lọc và tôn trọng cơ chế hủy, báo lỗi của Harbor. |

Đã dùng đủ 12 lần gọi công cụ nhưng còn lượt model thì chuyển sang tổng hợp không công cụ. Nếu model tiếp tục yêu cầu công cụ ở lượt tổng hợp, dừng với lý do giới hạn đã kích hoạt. Việc `final_answer` có xuất hiện hay không không quyết định điểm do BTC chấm.

## 9. Bước 10 · Agent Loop và lựa chọn model

**Dùng một vòng lặp Python bất đồng bộ.** Giữ nguyên phương thức gọi một lượt cho CLI cũ và kiểm thử. Không cần tiến trình điều phối riêng. Toàn bộ lần chạy chỉ mở một kết nối client, một phiên ATIF và một bộ đếm.

1. Khởi tạo trạng thái, thời hạn, quyền và công cụ theo môi trường. Giữ nguyên đề, thêm giới hạn chỉ đọc vào cùng system message hiện có.
2. Chọn model đầu tiên trong danh sách kit, hoặc model đã chỉ định hợp lệ cho lần thử. Tắt suy luận và giữ nguyên model giữa các lượt để dễ đo. Cho phép `auto` ở lượt thông thường. Chỉ dùng `required` khi phép thử cần quan sát tệp và có công cụ phù hợp. Không ép mọi bài gọi công cụ.
3. Kiểm tra ngân sách, gọi `run_turn`, cộng usage và ghi phản hồi ngay. Với văn bản cuối, trả kết quả. Với yêu cầu công cụ hợp lệ, chuyển nhóm sang executor.
4. Nối từng kết quả vào lịch sử, cập nhật observation và lưu lại. Khi đủ ID, quay về bước 3. Khi bị ngắt, kết thúc theo bảng lý do dừng.
5. Đóng client và hoàn tất metadata. Khi đã có lỗi gốc, lỗi ghi log thứ hai không được che mất loại lỗi ban đầu.

Đối với Flash, một đoạn văn giống lệnh shell vẫn là văn bản. Nếu đề yêu cầu đọc mà model trả lời ngay, đánh dấu `observed_sources=[]` để phép thử phát hiện thiếu bằng chứng. Chưa tự chuyển sang Pro. Kết quả giai đoạn 1 chỉ chứng minh ba model gửi được một yêu cầu công cụ giả khi đặt `required`. Cần đo riêng khả năng chọn đúng công cụ ở `auto`, hiểu kết quả trả lại và tự dừng.

### Từ Core hiện tại đến vòng lặp nhiều lượt

| Vị trí | Trách nhiệm và kế hoạch |
|---|---|
| [state.py](../jnexus/core/state.py) và [turn.py](../jnexus/core/turn.py) | Giữ trạng thái từng lượt, thêm ID phiên ổn định, lý do dừng và kết quả theo ID. Kiểm tra trùng ID với các lượt cũ trước khi chạm reader. |
| [model.py](../jnexus/core/model.py) và [context.py](../jnexus/core/context.py) | Truyền `parallel_tool_calls=false` khi có tools. Giữ thứ tự tin, kiểm tra ID đang chờ, trả số liệu ước tính để kiểm ngân sách. |
| [tools/registry.py](../jnexus/tools/registry.py) | Đăng ký công cụ và kiểm tra schema. Executor tuần tự thuộc bước 8. |
| [workspace/](../jnexus/workspace/) | Xác định quyền theo đề, gọi binary qua Harbor và giữ cursor theo nhiệm vụ. |
| [native/reader/](../native/reader/) | Binary Go kiểm tra lại đường dẫn rồi thực hiện sáu thao tác chỉ đọc trong container. |
| `loop.py` mới | Điều phối vòng lặp, giới hạn, lý do dừng và thông báo sau mỗi bước. |
| [agent.py](../jnexus/agent.py) | Thay một lần gọi `run_turn` bằng vòng lặp. Dùng kết nối và thư mục log của kit. Lưu ATIF theo bước, tổng hợp usage. |
| [__main__.py](../jnexus/__main__.py) | Giữ CLI một lượt, bổ sung chế độ kiểm thử nhiều lượt với workspace giả nếu cần. |

### Ba thay đổi đã thực hiện ở trajectory

- **Một ID phiên cho cả nhiệm vụ.** `AgentState` tạo UUID khi khởi tạo nhiệm vụ. Mỗi lần ghi sử dụng cùng UUID và thay thế file nguyên tử. Bước 10 sẽ gọi hàm ghi sau mỗi phản hồi và kết quả công cụ.
- **Một bước agent cho một phản hồi.** Gắn danh sách [ObservationResult](https://github.com/harbor-framework/harbor/blob/v0.27.0/src/harbor/models/trajectories/observation_result.py) vào đúng bước có `tool_calls`. Trường `source_call_id` phải khớp ID trong cùng bước theo [quy tắc ATIF](https://github.com/harbor-framework/harbor/blob/v0.27.0/src/harbor/models/trajectories/trajectory.py#L165-L186). Giữ nội dung model và `extra.response_id`. Kết quả công cụ trong log chỉ cần vị trí nguồn, trạng thái, phạm vi, kích thước và đoạn trích an toàn. Không lưu ảnh Base64 hoặc thông tin phiên đăng nhập.
- **Cộng toàn bộ lượt.** Adapter cập nhật tổng vào/ra và thống kê theo model từ từng phản hồi đúng một lần. Lưu lại trajectory sau khi đọc không được cộng lại token. Khi thiếu usage, không ghi số 0 giả.

## 10. Ví dụ chạy và kế hoạch nghiệm thu

### Ví dụ dự kiến với một bài D3

Dùng [bài chuyển dữ liệu cũ](../data/kit/tasks/examples/d3.chuyen-du-lieu-cu.s0004/instruction.md) để kiểm tra riêng câu hỏi “Theo hướng dẫn, giữ dòng nào nếu trùng mã khách hàng?”. Đây là kịch bản đề xuất cho bài kiểm tra đọc, chưa phải trajectory thực tế.

| Lượt | Quyết định | Bằng chứng kỳ vọng |
|---|---|---|
| 1 | Tìm chuỗi `TRUNG_KHOA` trong vùng tài liệu được cấp | Tên tệp và dòng khớp trong `huong_dan_chuyen_doi.txt`. |
| 2 | Đọc các dòng xung quanh nếu cần kiểm tra thứ tự xử lý | Lấy được quy tắc xét khóa trên các dòng hợp lệ theo [hướng dẫn gốc](../data/kit/tasks/examples/d3.chuyen-du-lieu-cu.s0004/environment/files/huong_dan_chuyen_doi.txt). |
| 3 | Trả lời và dẫn nguồn | Giữ dòng hợp lệ đầu tiên. Không ghi CSV hoặc JSON. |

Nếu lượt 1 đã đủ bằng chứng, cho phép kết thúc ngay ở lượt 2. Chấm chất lượng theo đáp án và nguồn, không bắt buộc agent lặp lại một chuỗi công cụ cố định.

### Các mốc kiểm thử

| Mốc | Phép thử | Tiêu chí qua |
|---|---|---|
| 2A · Ngoại tuyến | Chạy lại [kiểm thử Core](../tests/test_core.py) và [Harbor](../tests/test_agent.py). Dùng model giả trả 0, 1, nhiều lệnh, ID trùng, JSON hỏng, `length`, 429/500 và hủy giữa hai lệnh. | Giữ hành vi cũ. Mỗi ID hợp lệ có đúng một kết quả trước lượt tiếp. Không đọc khi nhóm sai giao thức. Hai nhiệm vụ song song không lẫn trạng thái. |
| 2A · Quyền và giới hạn | Dùng cây tệp tổng hợp có liên kết, tệp ngoài vùng, dòng dài, chuỗi tiếng Việt, nội dung yêu cầu bỏ qua quy tắc. Dùng đồng hồ giả lập để kiểm từng giới hạn. | Không trả dữ liệu cấm, không treo khi cần xác nhận, không có lệnh sau khi dừng. Đọc tiếp không mất hoặc lặp dòng. |
| 2A · Docker | Dùng task tổng hợp có đáp án ngẫu nhiên trong tệp, chạy lại với giá trị khác và cùng đề. Kiểm tra tệp trước/sau ở phía kiểm thử. | Đáp án thay đổi đúng, nguồn khớp. Không có tệp mới hoặc thay đổi nội dung trong vùng task. ATIF đọc lại được sau từng bước, ID ổn định, token khớp. |
| 2A · Gateway | Chạy cùng bài đọc trên Swift, Flash, Pro với `auto` và `required` ở lượt đầu. Dùng dữ liệu tổng hợp, ghi rõ số lần chạy. | Mỗi model hoàn thành ít nhất một chuỗi gọi → nhận kết quả → trả lời đúng có nguồn. Báo riêng lỗi chọn công cụ và lỗi giao thức. Không suy ra thứ hạng từ một lần chạy. |
| 2B · Định dạng | Một PDF có chữ, một PDF scan, [bảng tính D2](../data/kit/tasks/examples/d2.tra-nhieu-ma.s0004/instruction.md) và [ảnh hóa đơn D4](../data/kit/tasks/examples/d4.tong-tien-hoa-don.s0008/instruction.md). Thử ảnh gửi qua tin `tool` trên cả ba model. | Đối chiếu trang, ô hoặc vùng ảnh với dữ liệu mẫu đã xác nhận. Tách lỗi bộ đọc khỏi lỗi hiểu ảnh. Khi thiếu thư viện thì ghi rõ phần chưa kiểm chứng. |

**Mốc tiếp theo là bước 8.** Kiểm tra executor với ba công cụ 2A trước khi thử các định dạng 2B trong vòng lặp nhiều lượt. Chỉ bắt đầu phần ghi và thực thi của giai đoạn 3 khi đã kiểm chứng kiểm soát quyền, tính toàn vẹn đầu vào và khả năng truy vết. Tài liệu này không đưa ra điểm số dự đoán cho bộ đề.
