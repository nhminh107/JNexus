# Sandbox thực thi Python và Bash theo phiên

Ngày kiểm tra 31/12/2026 · Nhánh `update/tools`

**Kết luận.** JNexus đã chạy được quy trình phân tích nhiều bước bằng pandas trong một container Docker riêng cho từng phiên. Backend có thể dựng lại trạng thái bằng cách phát lại lịch sử thành công. Có thể dùng để thử nghiệm nội bộ. Trước khi mở dịch vụ công cộng, cần quản lý chủ sở hữu phiên, tổng tài nguyên và thời gian lưu nhật ký.

## 1. Kết quả review

| Phát hiện trong bản cũ | Thay đổi |
|---|---|
| `cwd=execution_root` chỉ chọn vị trí bắt đầu. Python và Bash kế thừa quyền hệ điều hành của backend. | Chạy cả hai trong Docker, không mount thư mục host hay Docker socket. Nếu Docker hoặc image không sẵn sàng, trả lỗi và dừng. |
| Mỗi lần gọi `sys.executable -c` tạo namespace mới. | Một Python worker giữ biến, hàm và import trong cùng phiên. Bash tạo shell mới mỗi lệnh và dùng chung tệp với Python. |
| `run_turn()` tạo lại `ToolContext` theo lượt. | Agent giữ một `ExecutionSession` và truyền vào từng context. Khóa bất đồng bộ tuần tự hóa lệnh cùng phiên. |
| Timeout chỉ dừng nhóm tiến trình, chưa có quota tài nguyên hoặc giới hạn mạng. | Đặt quota khi tạo container, tắt mạng ngoài và thu hồi container khi timeout, hủy yêu cầu hoặc hết hạn. |
| Không có lịch sử riêng để dựng lại biến khi mất worker. | Lưu JSONL bên ngoài container và cho phép backend chủ động phát lại. |

Các điểm chính nằm ở [agent_loop.py](../source/core/agent_loop.py), [registry.py](../source/tools/registry.py), [execution.py](../source/tools/execution.py), [sandbox.py](../source/tools/sandbox.py) và [worker.py](../sandbox/worker.py).

## 2. Cách sử dụng

Build một lần từ thư mục gốc dự án trên máy có Docker chạy Linux containers.

```bash
docker build -t jnexus-sandbox:1 sandbox
```

Image dùng Python 3.12 cùng `pandas` 2.2.3, `numpy` 2.2.6, `scipy` 1.15.2, `matplotlib` 3.10.1, `seaborn` 0.13.2, `openpyxl` 3.1.5, `pyarrow` 19.0.1 và `duckdb` 1.2.1 (đặt sẵn `MPLBACKEND=Agg` và `MPLCONFIGDIR=/tmp/matplotlib`). Khi kiểm thử trên máy này, DNS của mạng build mặc định không phân giải được PyPI nên đã dùng `docker build --network=host -t jnexus-sandbox:1 sandbox`. Container chạy mã vẫn dùng `--network=none` và `--pull=never`.

### Backend tạo agent mới ở mỗi request

Khởi tạo [SessionManager](../source/tools/session_manager.py) một lần cho mỗi tiến trình backend và dùng chung trên cùng event loop. Backend lấy `user_id` từ danh tính đã xác thực, kiểm tra quyền sở hữu hội thoại và chọn `data_dir` từ dữ liệu đã cấp quyền. Không nhận đường dẫn hoặc danh tính trực tiếp từ model.

```python
from source.core.agent_loop import PurePythonAgent
from source.tools import SessionManager

sessions = SessionManager(idle_seconds=900)

async def handle_request(user_id, conversation_id, data_dir, history, message):
    async with sessions.acquire(
        user_id, conversation_id, execution_root=data_dir
    ) as session:
        agent = PurePythonAgent(session=session)
        return await agent.agent_loop(message, history, allowed_doc_ids=set())
```

- Cùng cặp ID dùng lại một phiên. Khác một trong hai ID sẽ nhận phiên riêng. Thay đổi thư mục nguồn khi phiên còn mở sẽ bị từ chối.
- Hai request cùng cặp ID lần lượt giữ khóa cho toàn bộ lượt agent. Các phiên khác có thể chạy đồng thời. Nếu backend lưu lịch sử chat trong cơ sở dữ liệu, đọc và ghi lịch sử trong khối `async with` để tránh dùng bản cũ.
- Ra khỏi khối sẽ nhả khóa và đặt lại thời gian chờ của manager. Worker vẫn có giới hạn riêng tính từ lần chạy tool gần nhất. Chỉ chat mà không chạy tool không kéo dài vòng đời worker.
- Khi kết thúc hội thoại, gọi `await sessions.close(user_id, conversation_id)` bên ngoài khối. Khi tắt ứng dụng, gọi `await sessions.close_all()` để chờ các lượt đang chạy và ngừng nhận request. Không giữ lại tham chiếu tới agent hoặc session sau khối.
- Manager chỉ lưu phiên trong RAM. Khi manager thu hồi phiên, lần tiếp theo nhận workspace và nhật ký mới. Nếu cần phát lại, thực hiện khi vẫn còn phiên với nhật ký cũ. Không tự chuyển trạng thái qua restart hoặc giữa nhiều worker API. Khi triển khai nhiều tiến trình, định tuyến cùng cặp ID về cùng tiến trình.
- Kiểm tra ngày 01/01/2027 bằng Docker thật và model giả lập đã xác nhận hai agent tạo riêng có thể dùng lại biến Python qua hai lượt, hai người dùng trùng mã hội thoại vẫn tách biệt, và phiên mới sau khi đóng không còn biến cũ.

### Backend giữ nguyên agent qua các lượt

**Tạo một agent riêng cho từng hội thoại.** Truyền `PurePythonAgent(execution_root="/data/session-1")` và tái sử dụng đúng instance cho các lượt tiếp theo. Đổi danh sách `history` trên cùng agent không tạo worker mới. Khi kết thúc, gọi `await agent.session.close()` nếu đã bật thực thi. Không dùng chung agent giữa các tài khoản. Nếu chỉ cấp `allowed_root`, hai tool thực thi vẫn bị ẩn và từ chối lệnh.

Có thể thử trực tiếp qua registry mà không cần API key. Ví dụ dưới đây giả sử thư mục đầu vào chứa `sales.csv`.

```python
import asyncio
import json
from source.tools import ToolContext, default_registry

async def main():
    ctx = ToolContext(execution_root="/data/session-1")
    try:
        for code in [
            "import pandas as pd\ndf = pd.read_csv('sales.csv')",
            "print(df.describe())",
        ]:
            raw = await default_registry.execute("run_python", {"code": code}, ctx)
            result = json.loads(raw)
            if result.get("exit_code") != 0:
                raise RuntimeError(result.get("error") or result.get("stderr"))
            print(result["stdout"])
    finally:
        await ctx.session.close()

asyncio.run(main())
```

Giữ lại cùng `ToolContext` khi dùng registry. Gọi trực tiếp hàm `run_python` hoặc `run_bash` mà không truyền `session` sẽ tạo phiên tạm và đóng ngay sau lần gọi. Model chỉ nhận schema gồm `code` hoặc `command` và `timeout`. Backend quyết định thư mục, image và phiên.

## 3. Phạm vi dữ liệu và tài nguyên

| Thành phần | Cấu hình hiện tại |
|---|---|
| CPU, RAM và tác vụ | 1 CPU, 1024 MiB RAM (tùy chỉnh qua `memory_mb`), tổng RAM và swap bằng nhau (không dùng swap đĩa), 64 tác vụ, 256 file descriptor mỗi tiến trình |
| Quyền | UID/GID 65534, bỏ toàn bộ capability, bật no-new-privileges, filesystem gốc chỉ đọc |
| Mạng | Chỉ có loopback. Thư viện cần thiết được cài lúc build image. |
| Vùng ghi tạm | `/workspace` 256 MiB (có sẵn thư mục `outputs/`) và `/tmp` 64 MiB trên tmpfs. Dữ liệu này cũng tiêu thụ ngân sách RAM. |
| Đầu vào | Tối đa 128 MiB tổng cộng, sao chép theo khối 64 KiB từ các tệp `.csv`, `.tsv`, `.json`, `.jsonl`, `.xlsx`, `.parquet` cấp đầu tiên. Bỏ qua tệp ẩn, symlink, tệp có nhiều hard link và thư mục con. |
| Đầu ra | `exit_code`, `stdout`, `stderr`, `truncated`, `artifacts`. Mỗi luồng văn bản giữ 8 KiB đầu tiên. Tệp mới hoặc cập nhật trong `/workspace/outputs/` (`.png`, `.svg`, `.pdf`, `.csv`, `.tsv`, `.json`, `.jsonl`, `.xlsx`, `.parquet`, `.txt`, `.md`; tối đa 8 tệp/lượt, 8 MiB/tệp, tổng 16 MiB/lượt) được tách lưu vào `session.output_dir` phía host và chỉ trả danh sách tên tệp trong `artifacts`. |
| Thời gian | Mặc định 120 giây, tối đa 300 giây cho từng lệnh sau khi lấy khóa, gồm khởi động và nạp dữ liệu nếu cần. Hết giờ trả 504, không retry. Việc dọn container có thể kéo dài thêm. |
| Hết hạn | Mặc định 900 giây không có lệnh. Backend đặt timer và worker có báo thức khi chờ đầu vào. |

**Thay đổi tương thích quan trọng.** `execution_root` trở thành thư mục nguồn do backend kiểm soát. Mọi tệp dữ liệu hợp lệ (`.csv`, `.tsv`, `.json`, `.jsonl`, `.xlsx`, `.parquet`) cấp đầu tiên trong đó đều được sao chép khi tạo worker. Chỉ đặt các tệp đã cấp quyền cho hội thoại vào đây. Việc sửa bản sao không tác động tới tệp gốc. Tệp nháp sinh ra ngoài `/workspace/outputs/` mất khi container bị hủy; tệp hợp lệ lưu trong `/workspace/outputs/` được thu hồi về `session.output_dir` phía host. Các tool CSV chạy trên host vẫn đọc theo `allowed_root` và không nhìn thấy thay đổi bên trong container.

Tham khảo cơ chế của Docker về [quota tài nguyên](https://docs.docker.com/engine/containers/resource_constraints/) và [mạng none](https://docs.docker.com/engine/network/drivers/none/).

## 4. Khi worker bị mất

1. Xem `session.journal` sau lần chạy đầu tiên. Đây là đường dẫn đến `history.jsonl` trong thư mục tạm riêng của backend. Mỗi dòng lưu loại lệnh, mã, timeout, cờ phát lại và kết quả hoặc loại lỗi.
2. Sau timeout hoặc mất worker, lần chạy kế tiếp có thể bắt đầu với workspace sạch. Backend không tự thực thi lại lệnh cũ. Nếu cần khôi phục, rà soát lịch sử rồi gọi `results = await session.replay()` trên chính đối tượng phiên còn giữ nhật ký.
3. Thao tác này đóng worker hiện tại, nạp lại nguồn dữ liệu và chạy tuần tự các lệnh Python và Bash gốc có mã thoát 0. Các bản ghi phát lại không được đưa vào danh sách lần sau. Khi gặp mã thoát khác 0, kiểm tra kết quả cuối. Lỗi hạ tầng hoặc timeout sẽ phát sinh ngoại lệ.

Phát lại có thể cho kết quả khác nếu tệp nguồn, thời gian hoặc số ngẫu nhiên thay đổi. Một lệnh lỗi có thể đã sửa biến trước khi dừng. Các thay đổi đó không được phục hồi. Nhật ký là dữ liệu nhạy cảm vì chứa mã và đầu ra dạng văn bản. `close()` giữ nhật ký để phục hồi, hệ điều hành có thể dọn thư mục tạm. Chưa có cơ chế tự nối lại phiên sau khi backend khởi động lại.

## 5. Kết quả kiểm thử

Môi trường backend dùng Python 3.12 trong `DL_Env`. Docker Engine 29.7.2. Dữ liệu kiểm thử là dữ liệu mẫu.

| Phạm vi | Kết quả |
|---|---|
| Offline, gồm agent state, tools và data analysis | 48 đạt, 1 bỏ qua vì cần Docker (ngày 02/01/2027). |
| Tích hợp Docker thật | 15/15 đạt (ngày 02/01/2027). Sau test không còn container tên bắt đầu bằng `jnexus-`. |
| Ví dụ phân tích & biểu đồ | Đọc dữ liệu bán hàng mẫu, chạy `pandas`/`duckdb`/`scipy` và vẽ `outputs/plot.png` / `outputs/sales_analysis_2026.png` cùng xuất CSV/Excel qua `output_dir`. |
| Kiểm tra runtime | Đã đọc quota CPU, RAM, PID từ cgroup v2, xác minh UID, capability, no-new-privileges, root chỉ đọc, chỉ có loopback và không có Docker socket. |
| Vòng đời | Đã thử hai lượt agent với model giả lập, hai phiên riêng, timeout, idle, worker thoát đột ngột và hai lần phát lại. |

Chạy lại từ thư mục gốc sau khi build image.

```bash
python -m unittest tests.test_agent_state tests.test_tools tests.test_data_analysis
JNEXUS_DOCKER_TESTS=1 python -m unittest -v tests.test_tools.TestExecutionTools
```

Bộ offline thay Docker bằng worker cục bộ chỉ với lệnh cố định trong test. Chưa chạy API DeepSeek, benchmark tải lớn, thử gây OOM hay đánh giá xâm nhập.

## 6. Trước khi mở cho nhiều người dùng

- Ràng buộc từng phiên với tài khoản và hội thoại ở backend. Giới hạn số container đồng thời, tổng thời lượng và dung lượng nhật ký/tệp đầu ra theo người dùng (mỗi lệnh đã giới hạn `timeout <= 300s`).
- Tách dịch vụ quản lý Docker khỏi API công khai. Quyền truy cập daemon có sức ảnh hưởng lớn. Cần cơ chế kiểm tra và thu hồi container còn sót nếu backend gặp sự cố trong lúc chạy lệnh.
- Quy định thời gian giữ và xóa nhật ký, kiểm soát quyền đọc và lọc đầu ra nhạy cảm trước khi đưa vào hội thoại. Docker không ngăn model nhận dữ liệu do chính lệnh in ra.
- Worker chạy chung trình thông dịch với mã người dùng. Mã này có thể thay đổi trạng thái hoặc làm hỏng giao thức. Kết quả phải được coi là dữ liệu không tin cậy. Cần đánh giá thêm mức cô lập trước khi tiếp nhận mã từ người dùng không tin cậy.
