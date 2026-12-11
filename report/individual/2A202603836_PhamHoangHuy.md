# Báo cáo Day 24 · Track 3 · Phạm Hoàng Huy · 2A202603836

Fork: https://github.com/justcoffeee/K5-L3B-Track3-Day24-PhamHoangHuy-2A202603836-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi nên không có lần gọi nào thất bại. Lần chạy `dev` gần nhất của `workflow.py` hiện tại cho `requests=461`, `server_calls=461`, `retries=0`; kỳ vọng lặp lại đúng số này. |
| `fault=0.05` | khoảng 24 (khoảng 15 đến 34) | 0 (xác suất có ít nhất 1 case fallback khoảng 6%) | Mỗi lần gọi server lỗi độc lập với xác suất p = 0,05; `RetryPolicy` cho tối đa 3 lần thử. Một request được retry khi lần 1 hoặc lần 2 lỗi, nên kỳ vọng `retries` = 461 × (p + p²) = 461 × 0,0525 ≈ 24. Một request chỉ thất bại hẳn khi cả 3 lần lỗi (p³ = 0,000125), kỳ vọng 461 × 0,000125 ≈ 0,06 request thất bại. |
| `fault=0.2` | khoảng 111 (khoảng 85 đến 135) | khoảng 4 (khoảng 1 đến 7) | Cùng công thức với p = 0,2: `retries` = 461 × (0,2 + 0,04) ≈ 111. Xác suất một request thất bại hẳn là p³ = 0,008, kỳ vọng 461 × 0,008 ≈ 3,7 request thất bại. Mỗi request thất bại làm fallback một case (hiếm khi hai request thất bại cùng một case), nên `fallback_cases` ≈ 4 và `failures` có khoảng 4 lỗi loại `transient`. |

Hệ quả cho các cột khác: `server_calls` = `requests` + `retries` vì mỗi retry là một lần gọi server mới và `cache_hits` = 0 (agent không gọi lặp cùng một `(case_id, tool, args)`). Ở `fault=0.2`, `requests` có thể thấp hơn 461 một chút vì case fallback dừng sớm, các request sau đó không được gửi.

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
