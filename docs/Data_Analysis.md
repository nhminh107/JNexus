# Phân tích CSV và TSV trong JNexus

Ngày 30/12/2026 · Đã kiểm tra cục bộ trong DL_Env (Python 3.12.13, Go 1.27.5).

## Cách dùng

Cấp `allowed_root` trỏ tới thư mục dữ liệu. Registry tự đưa bốn tool vào danh sách cho model. Không cần bật `execution_root`. Dùng đường dẫn tương đối, tệp UTF-8 có hàng tiêu đề, phân cách bằng dấu phẩy với CSV hoặc tab với TSV. Hỗ trợ BOM, trường có dấu ngoặc kép và xuống dòng.

| Tool | Ví dụ tham số | Ý nghĩa |
| --- | --- | --- |
| `csv_preview` | `{"path":"sales.csv","limit":5,"offset":0}` | Xem tiêu đề và mẫu. `offset` đếm bản ghi sau tiêu đề. Kiểm tra `has_more` và `cells_clipped`. |
| `csv_profile` | `{"path":"sales.csv","columns":["revenue"]}` | Đếm ô trống, số hữu hạn và giá trị khác. Tính min, max, trung bình và độ lệch chuẩn mẫu trên phần số bằng thuật toán Welford. |
| `csv_group_agg` | `{"path":"sales.csv","group_by":"city","value":"revenue","limit":20}` | Đếm dòng theo nhóm. Bỏ `value` để chỉ đếm. Nếu có, trả thêm số giá trị hợp lệ, tổng, trung bình, min, max. |
| `csv_pearson` | `{"path":"sales.csv","x":"price","y":"quantity"}` | Tính hệ số tương quan tuyến tính trên các cặp số hữu hạn, trả số cặp dùng được và số bị loại. Trả `r=null` nếu thiếu cặp hoặc có cột hằng. |

Ví dụ gọi trực tiếp từ thư mục gốc bằng Python, với tệp `data/sales.csv` do người dùng cung cấp.

```python
import asyncio
from source.tools import ToolContext, default_registry

ctx = ToolContext(allowed_root="data")
args = {"path": "sales.csv", "group_by": "city", "value": "revenue"}
print(asyncio.run(default_registry.execute("csv_group_agg", args, ctx)))
```

## Chọn Python hay Go

Python phụ trách đọc mẫu, thống kê và Pearson. Với `csv_group_agg`, tệp từ **256 KiB** dùng Go nếu có binary chạy được. Trường `engine` cho biết backend thực tế. Python mở tệp đã kiểm tra quyền và truyền qua stdin cho chương trình Go cố định. Chỉ đặt binary tin cậy trong thư mục build. Không tự biên dịch khi agent chạy. Nếu thiếu binary hoặc hệ điều hành không khởi chạy được, Python xử lý. Lỗi dữ liệu từ Go được trả về ngay.

Đã build binary cục bộ. Git bỏ qua thư mục `build/`. Khi chuyển máy, chạy từ gốc repo với Go có trong PATH để bật tăng tốc.

```bash
go build -o build/jnexus-aggregate source/tools/csvagg/main.go
go vet source/tools/csvagg/main.go
python -m unittest tests.test_data_analysis tests.test_tools tests.test_agent_state
```

### Kết quả đo cục bộ

CSV tổng hợp gồm tiêu đề `key,amount,id` và các dòng `f"k{i%50},{i%1000}.25,{i}"` với i bắt đầu từ 0. Gom theo key, tính trên amount, trả đủ 50 nhóm. Mỗi backend chạy một lượt làm nóng và lấy trung vị 5 lượt tiếp theo trên cùng tệp. Đo hàm `_aggregate`, gồm mở tệp, khởi chạy Go và đọc JSON, chưa tính agent hoặc mạng. Hai backend cho kết quả giống nhau ngoại trừ `engine`.

| Bản ghi | Byte | Python (ms) | Go (ms) |
| ---: | ---: | ---: | ---: |
| 1.000 | 14.594 | 1,106 | 2,494 |
| 5.000 | 77.354 | 5,445 | 3,849 |
| 20.000 | 322.704 | 21,905 | 10,151 |
| 250.000 | 4.311.404 | 278,787 | 54,788 |

Ở 250.000 dòng, Go nhanh hơn khoảng 5,1 lần. Chọn ngưỡng bảo thủ vì chi phí khởi chạy chiếm tỷ trọng lớn trên tệp nhỏ. Số cột, độ dài trường và số nhóm có thể làm thay đổi điểm giao. Chưa đo lợi ích khi chuyển ba tool còn lại sang Go.

## Giới hạn và cách đọc kết quả

- Đọc tuần tự, tối đa 128 MiB mỗi tệp, 128 cột, tên cột duy nhất sau khi bỏ khoảng trắng hai đầu, tối đa 128 byte mỗi tên. Mỗi ô dữ liệu tối đa 64 KiB. Bỏ qua dòng rỗng. Nên dùng LF hoặc CRLF và cú pháp CSV chuẩn vì hai thư viện có thể xử lý khác nhau với dấu nháy sai định dạng.
- Preview và profile mặc định chọn 16 cột đầu. Truyền `columns` để chọn tối đa 16 cột khác. Preview trả tối đa 20 dòng, 120 ký tự mỗi ô và chỉ kiểm tra phần đã đọc. Dữ liệu trả về tool có thể đi vào ngữ cảnh model.
- Tổng hợp giữ thứ tự xuất hiện lần đầu, không xếp hạng. Tối đa 10.000 nhóm, khóa tối đa 256 byte. Trả tối đa 100 nhóm, `truncated` báo khi còn nhóm khác. Dùng thao tác chỉ đếm để xem tần suất. Khóa rỗng là một nhóm riêng.
- Ô chỉ chứa khoảng trắng ASCII được coi là trống khi tính số. Tổng hợp bỏ ô trống, báo lỗi nếu ô khác không phải số hữu hạn. Số thực dùng độ chính xác kép, không phù hợp khi cần số thập phân chính xác tuyệt đối.
- Timeout registry là 15 giây và không thử lại. Tiến trình Go có giới hạn 12 giây. Luồng Python đã chạy có thể tiếp tục đọc đến hết tệp sau khi registry hết giờ.

## Phân công và kiểm tra

Agy 1.6.4 với Carbon Medium đề xuất bốn tool và tiêu chí đối chiếu. Neon High viết bản Go cho phép tổng hợp nhóm. Codex rà soát, rút gọn mã Go, triển khai Python, tích hợp registry, cập nhật hướng dẫn model và kiểm thử. Giữ nguyên Agent Loop và các quyền của tool thực thi.

Đã chạy thành công `go build`, `go vet` và 39 test offline, gồm kiểm tra quyền, dữ liệu lỗi, thống kê, CSV/TSV, kết quả hai backend và chuyển về Python khi thiếu binary. Test asyncio chạy ngoài sandbox vì sandbox chặn socketpair. Workflow CI đã thêm bước build Go và chạy test mới. Chưa chạy GitHub Actions từ xa hoặc gọi DeepSeek thật.
