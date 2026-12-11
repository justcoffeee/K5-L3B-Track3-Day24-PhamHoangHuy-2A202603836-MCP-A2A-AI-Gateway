# Báo cáo Day 24 · Track 3 · Phạm Hoàng Huy · 2A202603836

Fork: https://github.com/justcoffeee/K5-L3B-Track3-Day24-PhamHoangHuy-2A202603836-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `994feb42b5d62e130aeca5f67f64b37b3ab289af`, thời điểm commit 09:14:28 UTC (16:14:28 UTC+7) ngày 11/12/2026. Lần chạy `fault=...` đầu tiên trong `results/runs.csv` ghi lúc 09:14:48 UTC, tức sau commit 20 giây.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi nên không có lần gọi nào thất bại. Lần chạy `dev` gần nhất của `workflow.py` hiện tại cho `requests=461`, `server_calls=461`, `retries=0`; kỳ vọng lặp lại đúng số này. |
| `fault=0.05` | khoảng 24 (khoảng 15 đến 34) | 0 (xác suất có ít nhất 1 case fallback khoảng 6%) | Mỗi lần gọi server lỗi độc lập với xác suất p = 0,05; `RetryPolicy` cho tối đa 3 lần thử. Một request được retry khi lần 1 hoặc lần 2 lỗi, nên kỳ vọng `retries` = 461 × (p + p²) = 461 × 0,0525 ≈ 24. Một request chỉ thất bại hẳn khi cả 3 lần lỗi (p³ = 0,000125), kỳ vọng 461 × 0,000125 ≈ 0,06 request thất bại. |
| `fault=0.2` | khoảng 111 (khoảng 85 đến 135) | khoảng 4 (khoảng 1 đến 7) | Cùng công thức với p = 0,2: `retries` = 461 × (0,2 + 0,04) ≈ 111. Xác suất một request thất bại hẳn là p³ = 0,008, kỳ vọng 461 × 0,008 ≈ 3,7 request thất bại. Mỗi request thất bại làm fallback một case (hiếm khi hai request thất bại cùng một case), nên `fallback_cases` ≈ 4 và `failures` có khoảng 4 lỗi loại `transient`. |

Hệ quả cho các cột khác: `server_calls` = `requests` + `retries` vì mỗi retry là một lần gọi server mới và `cache_hits` = 0 (agent không gọi lặp cùng một `(case_id, tool, args)`). Ở `fault=0.2`, `requests` có thể thấp hơn 461 một chút vì case fallback dừng sớm, các request sau đó không được gửi.

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

Số dự đoán khớp với số đo ở cả ba điều kiện (so sánh theo `retries` và `fallback_cases`, mỗi điều kiện một lần chạy 100 case):

| Điều kiện | `retries` dự đoán | `retries` đo | `fallback_cases` dự đoán | `fallback_cases` đo |
|---|---|---|---|---|
| `fault=0` | 0 | 0 | 0 | 0 |
| `fault=0.05` | khoảng 24 | 24 | 0 | 0 |
| `fault=0.2` | khoảng 111 | 112 | khoảng 4 | 3 |

- Chỗ lệch duy nhất: `fault=0.2` có 3 case fallback, tôi dự đoán khoảng 4. Lệch 1 nằm trong khoảng dự đoán (1 đến 7) và là sai khác ngẫu nhiên: kỳ vọng 461 × 0,2³ = 3,7 request thất bại hẳn, đo được 3.
- Dự đoán `requests` thấp hơn 461 ở `fault=0.2` cũng đúng: đo được 453, vì 3 case fallback dừng sớm nên 8 request sau điểm lỗi không được gửi.
- Điều tôi **không** dự đoán được là hậu quả thiết kế của lỗi: ở case `L3A_MOCK_098`, lỗi nằm ở `get_shipment`, một lời gọi không cần thiết cho kết luận, nhưng vẫn làm mất cả kết luận đã có (xem mục 3.3).
- Mô hình "mỗi lần gọi lỗi độc lập với xác suất p" khớp với số đo, nhưng chỉ chứng minh được với một lần chạy cho mỗi điều kiện. Tôi chưa lặp lại nhiều lần nên chưa đo được độ lệch giữa các lần chạy.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`). Cả ba lần chạy dùng cùng một `workflow.py`, 100 case, server khởi động lại với `--fault-rate` tương ứng.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `5f024e74bf0b` | 461 | 461 | 0 | 0 | 0 |
| `fault=0.05` | `5f024e74bf0b` | 461 | 485 | 24 | 0 | 0 |
| `fault=0.2` | `5f024e74bf0b` | 453 | 565 | 112 | 3 (`transient`) | 3 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở `fault=0.05`, 24 retry cứu được toàn bộ: `failures` = 0 trên 461 request (0%). Ở `fault=0.2`, 112 retry vẫn để lọt 3 trên 453 request (0,66%), gần mức lý thuyết p³ = 0,8% của ba lần thử liên tiếp đều lỗi. Với `RetryPolicy` mặc định (3 lần thử), retry che gần hết lỗi tới `fault=0.05` và bắt đầu để lọt request ở `fault=0.2`; ở `fault=0.05` kỳ vọng chỉ 0,06 request thất bại, nên chưa thể kết luận ngưỡng chính xác nằm ở đâu giữa hai mức.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Mỗi retry là một lần gọi thật tới server mà không phải một request logic mới, nên `server_calls` = `requests` + `retries`: 485 = 461 + 24 ở `fault=0.05` (tăng 5,2%) và 565 = 453 + 112 ở `fault=0.2` (tăng 24,7%). `cache_hits` = 0 ở cả ba lần chạy vì agent không gọi lặp cùng `(case_id, tool, args)`, nên idempotency không giảm được lời gọi nào ở workflow này. Trong số 112 retry ở `fault=0.2`, 6 retry thuộc 3 request thất bại hẳn (mỗi request dùng 2 retry rồi mới raise) và 106 retry thuộc các request cuối cùng thành công.
- **Case nào bị fallback ở `fault=0.2`, và ảnh hưởng gì tới kết luận?** Ba case: `L3A_MOCK_009` (`get_order_items` lỗi), `L3A_MOCK_073` (`get_order` lỗi), `L3A_MOCK_098` (`get_shipment` lỗi). Cả ba thành `insufficient_evidence`, `needs_investigation`, confidence 0,2, hoàn 0 BRL, không trích evidence nào. Ở lần chạy `final` không lỗi, `009` là `payment_mismatch` (hoàn R$ 10,86), `098` là `duplicate_charge` (hoàn R$ 46,34), `073` là `unsupported_claim` (hoàn R$ 0): tức là ở `fault=0.2` hệ bỏ sót R$ 57,20 hoàn tiền đáng ra phải có và sai loại vấn đề ở cả 3 case. Trace của các case fallback không có `handoff` hoàn chỉnh (case 073 chỉ có `task_assigned` rồi `FALLBACK_TOOL_TRANSIENT`), nên điểm workflow của chúng sẽ thấp.

## 2. Naive so với resilient (`day24 simulate`)

Kết quả `day24 simulate` (offline, `SimulatedEvidenceGateway`; mỗi kịch bản chạy một lần cho mỗi cách):

| Kịch bản | Naive | Naive: số lần gọi | Resilient | Resilient: số lần gọi | Retry | Dedup |
|---|---|---|---|---|---|---|
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 |
| `llm_primary_down` | CRASH | 1 | OK (provider phụ) | 1 | 0 | 0 |
| `llm_bad_json` | CRASH | 1 | OK (provider phụ) | 1 | 0 | 0 |
| `llm_all_down` | CRASH | 1 | FALLBACK (rule) | 1 | 0 | 0 |

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **`transient_timeout` (naive crash):** gọi thẳng gateway, lần gọi `get_payments` thứ hai hết thời gian và ném `TimeoutError`, làm chết cả lần chạy sau 2 lần gọi. Bản resilient dùng `ResilientGateway._call_with_retry`: `classify()` xếp `TimeoutError` vào `ErrorKind.TRANSIENT`, `RetryPolicy` chờ theo exponential backoff có jitter rồi thử lại, nên chỉ tốn thêm 1 lần gọi (tổng 3) và vẫn OK.
- **`duplicate_calls` (naive gọi trùng):** naive gọi server 5 lần cho cùng một yêu cầu; resilient chỉ gọi 2 lần vì `idempotency_key(case_id, tool, args)` (SHA-256 của request chuẩn hoá) cho cache kết quả và gộp lời gọi đang chạy, dedup 3 lần.
- **`not_found`:** naive crash; resilient chỉ gọi 1 lần và không retry vì `NOT_FOUND` thuộc `PERMANENT_KINDS` và được cache âm, rồi CLI ghi fallback `insufficient_evidence`.

## 3. Phân tích 3 case

Số liệu lấy từ lần chạy `final` (`fault=0`, 461 request) và dữ liệu MCP của case.

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách:** "I paid for order 17730abf... and never heard back. What happened?"
- **Agent và tool:** `order-agent` gọi `get_order` (ref `ev_MOCK_X49gMAaN-JOy5MnXO5ejyHWM2WHznlPE`, `found=false`) rồi handoff `ORDER_NOT_FOUND`; `payment-agent` gọi `get_payments` (ref `ev_MOCK_wMFqatksZN79MeKR3VpQVVtqqYGQgTP9`, `found=false`, `payments=[]`). Không gọi `get_policy` vì không có luật nào áp dụng cho một đơn không tồn tại. Verifier: `PASS`.
- **Kết luận:** `insufficient_evidence`, `needs_investigation`, confidence 0,4, hoàn R$ 0, hành động `ESCALATE_TO_MANUAL_REVIEW`, nguyên nhân `ORDER_NOT_FOUND`, bên chịu trách nhiệm `unknown`.
- **Vì sao không phải `unsupported_claim`:** không có evidence nói ngược lời khách; ngược lại, không có evidence nào để kết luận, nên phải trích chính hai ref "vắng mặt" ở trên. Tôi đặt confidence 0,4 chứ không phải 0,95 dù chắc chắn về loại vấn đề, vì GUIDE yêu cầu `insufficient_evidence` đi với confidence thấp, và verifier của tôi từ chối confidence > 0,5 cho loại này.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_022`

- **Lời khách:** "arrived 11 days late. I want compensation."
- **Xung đột:** `order.order_delivered_customer_date` = 2017-05-17 09:30:02, còn `shipment.delivered_at` = 2017-05-18 18:30:02; ngày hẹn là 2017-05-12. Theo `get_policy(topic="data_sources")`, tracking của hãng vận chuyển (shipment) được tin hơn bản ghi đơn, nên chọn shipment. Ghi `data_conflicts`: `field=delivered_at`, `sources=[order, shipment]`, `selected_source=shipment`, `resolution_code=CARRIER_TRACKING_AUTHORITATIVE`.
- **Agent và tool:** `order-agent` (`get_order`, `get_order_items`), `payment-agent` (`get_payments`, không trích dẫn vì không liên quan), `shipment-agent` (`get_shipment`), `policy-agent` (`get_policy` với `late_delivery` và `data_sources`). 5 ref được trích: order, items, shipment và 2 policy (ví dụ order: `ev_MOCK_UOya8UOgkmjI7t18wae_RCTNpcfWICu7`).
- **Kết luận:** `late_delivery_seller`, `action_required`, confidence 0,9 (thấp hơn mức 0,95 chuẩn vì có xung đột nguồn). Giao trễ theo ngày lịch (2017-05-18 sau 2017-05-12 là 6 ngày, theo cả hai nguồn đều trễ, nên xung đột không đổi kết luận). Seller bàn giao lúc 2017-05-04 11:36:47, sau hạn muộn nhất của các item là 2017-04-26 21:01:54 (hơn 7 ngày), nên lỗi seller. Hoàn tổng `freight_value` = 19,21 + 13,44 = R$ 32,65, một dòng với `entity_id` là order. Đơn có hai item thuộc hai seller cùng một hạn giao, nên cả hai seller đều là bên chịu trách nhiệm.
- **Lưu ý:** khách nói "trễ 11 ngày" nhưng evidence chỉ cho thấy trễ 6 ngày (theo shipment). Chính sách bồi thường (hoàn freight) không phụ thuộc số ngày nên số tiền không đổi, và tôi không dùng số ngày của khách làm căn cứ.

### 3.3 Một case bạn làm sai hoặc không chắc: `L3A_MOCK_098`

- **Lời khách:** "Double charge on my card for order db57aa40..., please fix it."
- **Evidence:** `get_payments` cho hai lần capture cùng `authorization_id` = `auth_5775c564b92a`, cùng số tiền R$ 46,34, cách nhau 2 phút. Kết luận `duplicate_charge` đã chắc chắn chỉ từ evidence thanh toán (hoàn R$ 46,34 cho `pay_42d57dac7586f038`, confidence 0,95).
- **Cái sai:** workflow luôn gọi tiếp `get_shipment` sau payment agent chỉ để kiểm giao trễ. Ở `fault=0.2`, `get_shipment` lỗi 3 lần liên tiếp, `shipment_agent` dùng `gateway.call` nên ném `GatewayError`, và CLI thay toàn bộ kết luận bằng fallback `insufficient_evidence` (confidence 0,2, hoàn R$ 0), dù kết luận trùng thanh toán đã có sẵn. Đây là lỗi thiết kế của tôi, không phải lỗi dữ liệu: tôi chỉ dùng `try_call` cho policy, còn các lời gọi "kiểm thêm" như shipment thì để `call`.
- **Sửa thế nào:** khi payment agent đã tìm được `duplicate` (hoặc `mismatch`), chỉ gọi shipment bằng `gateway.try_call`; nếu thất bại thì vẫn chốt kết luận thanh toán, ghi trace `SHIPMENT_UNAVAILABLE` và hạ confidence nhẹ. Tôi không sửa lúc này vì ba lần chạy thí nghiệm phải dùng cùng `workflow_sha` (`5f024e74bf0b`); nếu sửa thì phải chạy lại cả ba điều kiện và ghi lý do.
- **Điểm không chắc khác:** `cause_code` và bên chịu trách nhiệm (`platform` cho đơn huỷ hoặc hết hàng, `payment_provider` cho trùng và thu thừa, `customer` cho khiếu nại không có cơ sở) là lựa chọn của tôi vì policy không nói rõ; tôi không biết scorer ẩn kỳ vọng giá trị nào.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Dữ liệu sinh rất sạch: mỗi loại vấn đề có đúng 9 case (riêng `canceled_order_paid` có 10) và mỗi case chỉ có một bất thường. Vì vậy luật "bất thường đầu tiên thắng" của tôi chưa bao giờ phải chọn giữa hai bất thường thật (ví dụ vừa trùng thanh toán vừa giao trễ); tôi không thể kết luận nó đúng khi có hai bất thường cùng lúc. Các trường hợp trùng đều có cùng `authorization_id`, thực tế sẽ lộn xộn hơn. |
| Lời khiếu nại sinh từ mẫu câu | Khoảng 15 mẫu câu tiếng Anh, nên các regex trong `read_claims` chỉ hoạt động trên đúng các mẫu này. Vì vậy tôi chỉ dùng lời khách để phá thế hoà giữa hai bất thường và để nhận ra khiếu nại không có cơ sở, còn mọi kết luận dựa trên evidence. Trên tin nhắn thật (nhiều ngôn ngữ, mơ hồ) độ chính xác của phần đọc lời khách sẽ thấp hơn đáng kể. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 độc lập từng lần gọi nên dự đoán p³ khớp (3 request thất bại trên 453 ở `fault=0.2`). Lỗi thật thường tập trung theo đợt (cả dịch vụ sập vài phút), khi đó ba lần retry cách nhau vài giây đều lỗi và số fallback sẽ cao hơn nhiều so với p³. Gateway local cũng không có độ trễ mạng thật, nên các con số về thời gian chạy không áp dụng được cho hệ thật. |
| Chấm bằng scorer so với đáp án có sẵn | Tôi không có đáp án nên không đo được độ chính xác thật của 100 kết luận; chỉ biết output qua schema và verifier nội bộ. `cause_code`, mã hành động và bên chịu trách nhiệm là mã tự do, scorer có thể kỳ vọng giá trị khác. Điểm của scorer không phải đánh giá của nhân viên chăm sóc khách hàng, nên không suy ra rằng khách thật sẽ hài lòng với các mức hoàn tiền này. |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

- **AI:** Claude Code (model Claude Sonnet 5.5) hỗ trợ khảo sát dữ liệu qua MCP, viết cùng tôi `src/student_agent/analysis.py` và `src/student_agent/workflow.py`, tính các dự đoán ở mục 0 từ code `resilience.py`, và soạn báo cáo này. Mọi số liệu thí nghiệm lấy từ `results/runs.csv` và `day24 simulate` do chính code trong repo sinh ra.
- **Tài liệu đã đọc:** `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RULES.md`, `RUBRIC.md`, `contracts/schemas/*`, `contracts/scoring/scoring-policy-v2.json`.
- **Người đã trao đổi:** không có bạn học hay Key Coach nào được ghi nhận trong phiên làm việc này.

## 6. Bonus (nếu làm)

Không làm bài nâng cao (MCP Apps, AG-UI) trong lần nộp này, nên không có thư mục `advanced/`.
