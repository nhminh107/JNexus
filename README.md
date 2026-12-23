# JNexus

Harness cho VNPT AI Hackathon 2026, Track 2. Đã có [Core một lượt](docs/JNexus_Core.md) và [bước 5–7](docs/JNexus_Agent_Loop.md) gồm registry, phân quyền và 18 công cụ Go. Mười công cụ đọc dữ liệu, ba công cụ dùng [runtime cô lập](docs/JNexus_Agent_Loop.md#runtime-cô-lập) và [năm công cụ chuyên biệt](docs/JNexus_Agent_Loop.md#công-cụ-chuyên-biệt) cho web, desktop và file kết quả. Harbor gửi danh sách công cụ khả dụng tới model. Khi model yêu cầu gọi công cụ, agent dừng ở `awaiting_tools`. Việc thực thi lệnh từ model và chạy nhiều lượt thuộc bước 8–10.

## Chạy nhanh

Dùng Python 3.12+ trong môi trường dự án. Trên máy hiện tại, kích hoạt `conda activate DL_Env`. Thử ngoại tuyến từ gốc repo bằng lệnh sau.

```bash
python -m jnexus --mock "Kiểm tra CLI"
```

CLI nhận đề từ đối số hoặc stdin. Bỏ `--mock` để gọi gateway thật khi đã cấp `VNPTAI_API_KEY`, `VNPTAI_BASE_URL` và `VNPTAI_MODELS` qua môi trường. Không truyền key trên dòng lệnh.

```bash
python -m jnexus --model v-swift "Tính 17 + 25"
printf '%s\n' 'Trả về JSON object có trường total bằng 17 + 25.' | python -m jnexus --model v-pro --reasoning low --json
```

V Swift và V Flash nhận `off/on`. V Pro nhận `off/low/medium/xhigh`. Mặc định lấy model đầu tiên và tắt suy luận. Dùng `--timeout` và `--max-tokens` để giới hạn một lượt. stdout chứa kết quả, stderr chứa thông tin lượt gọi. Mã thoát 0 ứng với phản hồi hoàn chỉnh, 1 là lỗi, 2 là đầu ra bị cắt, đang chờ công cụ hoặc sai đối số, 130 là Ctrl+C.

## Build và mở rộng công cụ

`make reader` dùng Go 1.24+ từ `build/go/bin/go` hoặc `PATH` để tạo `build/jnexus-reader` cho Linux amd64, tắt CGO. Trên máy mới, chạy `make deps` một lần khi có mạng để tải các module đã khóa trong `native/go.mod` và `native/go.sum` vào `build/gopath`. Sau đó build và test Go ở chế độ offline. `./run-task` tự chạy bước build khi cần. Khi gọi Harbor trực tiếp, chạy `make reader` trước. Thư mục `build/` được Git bỏ qua.

Harbor đưa binary vào `/tmp` của container một lần qua `upload_file`. Thao tác đọc dùng `environment.exec` với thư mục làm việc `/`. Container cần cho phép thực thi ở `/tmp` và truy cập `/proc/self/fd`. PDF dùng Poppler có sẵn trong image (`pdfinfo`, `pdftotext`, `pdftoppm` cho ảnh trang). Không cần cài Go trong container.

| Vị trí | Trách nhiệm |
|---|---|
| [jnexus/core](jnexus/core/) | Gọi model, quản lý tin nhắn và trạng thái lượt |
| [jnexus/tools](jnexus/tools/) | Registry, kiểm tra đối số và quyền trong [router.py](jnexus/tools/router.py), khai báo model trong [schemas](jnexus/tools/schemas/) |
| [jnexus/workspace](jnexus/workspace/) | Xác định vùng đọc từ đề, gửi dữ liệu tới container, kiểm tra cursor |
| [cmd/jnexus-tools](native/cmd/jnexus-tools/) | Entry point Go và `read_batch` |
| [internal/security](native/internal/security/) | Xác minh quyền và mở từng thành phần đường dẫn qua file descriptor |
| [internal/workspace](native/internal/workspace/) | `list_dir`, `glob`, `read_text`, `search_text` và kiểm tra khả năng của môi trường |
| [internal/document](native/internal/document/) | `inspect_file`, `read_sheet`, `read_pdf`, `view_image` |
| [internal/data](native/internal/data/) | `query_data`, chuẩn hóa, join và tính toán |
| [internal/interaction](native/internal/interaction/) | `web` với HTML tokenizer, `computer` qua GUI HTTP hoặc X11 |
| [internal/runtime](native/internal/runtime/) | Sandbox chung cho `bash`, `execute_code` và thao tác tệp `apply_patch`. Quản lý `file_ops`, `write_sheet` và `verify_output` |
| [internal/protocol](native/internal/protocol/) | Kiểu dữ liệu, giới hạn và phân trang |

Để thêm công cụ, khai báo schema trong `jnexus/tools/schemas/`, thêm điều kiện trong [probe.go](native/internal/workspace/probe.go) và nối handler vào [main.go](native/cmd/jnexus-tools/main.go). Kiểm tra quyền trên từng nguồn trước khi gọi `security.OpenPath`, kể cả các nguồn phụ. Thêm test cho cả đường dẫn hợp lệ lẫn bị từ chối trong [tests](tests/).

Xem [ví dụ dùng bốn tool mới](docs/JNexus_Agent_Loop.md#truy-vấn-và-đọc-nhiều-tệp).

Reader giới hạn kết quả chữ ở 8 KiB mỗi trang. Một dòng trên 2 MiB trả `line_too_long`. Tệp tài liệu tối đa 16 MiB, XLSX tối đa 32 MiB sau giải nén, ảnh nguồn tối đa 16 triệu pixel và ảnh trả về tối đa 1 triệu pixel. Quyền đọc dựa trên các mẫu đường dẫn và câu lệnh trong đề gốc. Quyền web và desktop được xét độc lập với vùng đọc file.

## Harbor và kiểm thử

Máy hiện tại đã có các thư viện CLI trong `DL_Env`, còn Harbor và phụ thuộc riêng nằm ở `build/track2` (Git bỏ qua). Trên máy mới có thể cài các phụ thuộc vào thư mục này bằng `python -m pip install --target build/track2 -r requirements.txt`. Nếu cài theo cách đó, dùng `export PYTHONPATH="$PWD/build/track2${PYTHONPATH:+:$PYTHONPATH}"` trước khi chạy CLI.

Đặt starter kit gốc ở `data/kit`. Lệnh dưới đây cần Docker và cấu hình đội tại `data/kit/.env.team`. Nó dùng quota thật, chạy một đề qua `track2 run` và ghi job trong `data/kit/jobs`. Handler ghi Excel đã có. Agent một lượt chưa tự gọi handler.

```bash
./run-task data/kit/tasks/examples/d2.tra-nhieu-ma.s0004
```

Chạy kiểm thử ngoại tuyến với pytest. Bộ test Excel dùng thêm `openpyxl` trên máy phát triển. Các bài kiểm thử Harbor sẽ được bỏ qua nếu thiếu Harbor.

```bash
make test-reader
PYTHONPATH="$PWD/build/track2" LITELLM_LOCAL_MODEL_COST_MAP=True python -m pytest -q tests/test_core.py tests/test_agent.py tests/test_workspace.py tests/test_read_tools.py tests/test_runtime.py tests/test_hybrid.py
```

Để kiểm thử runtime với Docker, chạy `make reader` rồi `python -m tests.smoke_runtime` và `python -m tests.smoke_hybrid`. Test thứ hai dùng HTTP giả lập trong container và Xvfb thật. Cần image VNPT đúng digest đã có sẵn. Test dùng dữ liệu tổng hợp trong container tạm, tắt mạng, tự dọn container và không gọi model.

Khi đã cấp ba biến môi trường VNPT, `python -m tests.smoke_gateway` chạy tối đa 9 request thật với dữ liệu tổng hợp, mỗi request tối đa 128 token đầu ra. Script không chạy công cụ hay nộp bài.
