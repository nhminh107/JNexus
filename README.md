# JNexus

Harness cho VNPT AI Hackathon 2026, Track 2. [Giai đoạn 1](docs/JNexus_Core.md) xử lý một lượt gọi model, ghi nhận phản hồi và dừng. Agent chưa chạy công cụ hoặc tạo bài làm trong container.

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

## Harbor và kiểm thử

Máy hiện tại đã có các thư viện CLI trong `DL_Env`, còn Harbor và phụ thuộc riêng nằm ở `build/track2` (Git bỏ qua). Trên máy mới có thể cài các phụ thuộc vào thư mục này bằng `python -m pip install --target build/track2 -r requirements.txt`. Nếu cài theo cách đó, dùng `export PYTHONPATH="$PWD/build/track2${PYTHONPATH:+:$PYTHONPATH}"` trước khi chạy CLI.

Đặt starter kit gốc ở `data/kit`. Lệnh dưới đây cần Docker và cấu hình đội tại `data/kit/.env.team`. Nó dùng quota thật, chạy một đề qua `track2 run` và ghi job trong `data/kit/jobs`. Giai đoạn 1 chỉ kiểm tra kết nối và trajectory, chưa giải được đề Excel.

```bash
./run-task data/kit/tasks/examples/d2.tra-nhieu-ma.s0004
```

Chạy kiểm thử ngoại tuyến với pytest. Các bài kiểm thử Harbor sẽ được bỏ qua nếu thiếu Harbor.

```bash
PYTHONPATH="$PWD/build/track2" LITELLM_LOCAL_MODEL_COST_MAP=True python -m pytest -q tests/test_core.py tests/test_agent.py
```

Khi đã cấp ba biến môi trường VNPT, `python -m tests.smoke_gateway` chạy tối đa 9 request thật với dữ liệu tổng hợp, mỗi request tối đa 128 token đầu ra. Script không chạy công cụ hay nộp bài.
