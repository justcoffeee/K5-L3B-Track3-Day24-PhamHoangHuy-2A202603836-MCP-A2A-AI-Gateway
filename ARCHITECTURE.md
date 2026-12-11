# Architecture Record · Day 24 · Track 3

Tài liệu mô tả thiết kế của `src/student_agent/workflow.py` và `src/student_agent/analysis.py`: những gì code làm, kiểm chứng được bằng `outputs/`, `traces/` và `results/runs.csv`. Không có prompt hay chain-of-thought: bài này không dùng LLM (xem mục 7).

## 1. System overview

Mỗi case đi qua một đường thẳng, không có vòng lặp: coordinator đọc input, giao việc lần lượt cho các agent chuyên trách, mỗi agent gọi tool của miền mình qua `ResilientGateway`, rồi coordinator ghép bản nháp (`Draft`), policy agent lấy luật, verifier kiểm và chốt output.

```text
inputs/<case_id>.json
        │
   Coordinator (solve_case)
        │ task_assigned
        ▼
   order-agent ── get_order, get_order_items ──────────────┐
        │ handoff (ORDER_FOUND / ORDER_NOT_FOUND)          │
        ├─ không có đơn ──► payment-agent (bằng chứng vắng mặt) ─► draft insufficient_evidence
        ├─ đơn canceled / unavailable ─► refund-agent ── get_refunds
        │        ├─ có refund record ─► draft refund_pending / refund_failed
        │        └─ không có ─► payment-agent ── get_payments ─► draft canceled / unavailable
        └─ đơn khác ─► payment-agent ── get_payments
                       shipment-agent ── get_shipment
                       ─► draft duplicate / mismatch / late_* / valid_split / unsupported_claim
        ▼
   policy-agent ── get_policy(topic)  (chỉ topic liên quan tới kết luận)
        ▼
   Verifier (không gọi tool) ── PASS, hoặc hạ cấp
        ▼
   outputs/<case_id>.json   traces/trace.jsonl
```

Mọi lời gọi đi qua `ResilientGateway` (idempotency, retry, timeout). Nếu một lời gọi hết retry thì `GatewayError` nổi lên tới CLI, CLI ghi fallback `insufficient_evidence` cho case đó.

Quyết định phân loại dựa trên **evidence**. Lời khách (`read_claims` trong `analysis.py`) chỉ có hai việc: chọn ưu tiên khi một đơn giao muộn có cả bất thường thanh toán lẫn giao trễ, và chọn topic policy cho `unsupported_claim`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator (`solve_case`) | `case` (input), `gateway`, `trace` | Quyết định thứ tự giao việc theo trạng thái đơn, ghép `Draft` từ kết quả các agent, render output. Không gọi tool | `task_assigned` cho từng agent; `Draft` cuối cùng |
| Order/item (`order_agent`) | `order_id` đầu tiên của `referenced_order_ids` | Đơn có tồn tại không, trạng thái gì, item/seller/giá/phí ship/hạn bàn giao là gì | `ORDER_FOUND` (kèm `order_status`, `item_count`) hoặc `ORDER_NOT_FOUND` |
| Payment (`payment_agent`) | `order_id`, tổng tiền hàng + ship (nếu có item) | Các lần capture: trùng (cùng `authorization_id` và số tiền), thu thừa so với tiền hàng + ship, trả nhiều phần hợp lệ | `PAYMENT_DUPLICATE`, `PAYMENT_MISMATCH`, `PAYMENT_SPLIT`, `PAYMENT_SHORT`, `PAYMENT_NONE` hoặc `PAYMENT_ABSENT`, kèm tổng đã capture |
| Shipment (`shipment_agent`) | `order`, `items` | Ngày giao thật (tracking của hãng thắng), trễ theo ngày lịch, bàn giao trước hay sau hạn seller (so cả giờ), phát hiện xung đột ngày giao | `DELIVERY_LATE` hoặc `DELIVERY_ON_TIME`, kèm `assessable` và số xung đột |
| Refund (`refund_agent`) | `order_id` | Có hoàn tiền đang xử lý hay đã lỗi | `REFUNDS_FOUND` hoặc `NO_REFUND_RECORD` |
| Policy (`policy_agent`) | `Draft` đã có kết luận | Lấy luật cho kết luận (`refund`, `late_delivery`, `refund_sla`, `payments`, và `data_sources` khi có xung đột) | `policy_decided` cho mỗi topic, rồi `POLICY_APPLIED` hoặc `POLICY_PARTIAL` |
| Verifier (`verify`, `downgrade`) | Output đã render | Kiểm bất biến (mục 6), hạ cấp nếu vi phạm | `verification_completed`: `PASS` hoặc `DOWNGRADED_<luật bị vi phạm>` |

Quyền gọi tool (mỗi tool chỉ một agent gọi):

| Actor | Tool được gọi |
| --- | --- |
| Order/item | `get_order`, `get_order_items` |
| Payment | `get_payments` |
| Shipment | `get_shipment` |
| Refund | `get_refunds` |
| Policy | `get_policy` (bằng `try_call`) |
| Coordinator, Verifier | không gọi tool nào |

`get_seller`, `get_customer`, `get_product` không dùng: `seller_id` và `item_id` đã có trong `get_order_items`, và không có loại vấn đề nào cần hồ sơ seller, khách hay sản phẩm.

Giới hạn thật của thiết kế: quyền theo agent được thực thi bằng cấu trúc code (mỗi agent là một hàm chỉ gọi tool của nó, nhãn `actor` lấy từ chính hàm đó), không phải bằng cơ chế chặn ở gateway. Một agent viết sai vẫn gọi được tool khác.

## 3. Giao tiếp giữa các agent

- **Envelope:** các agent là hàm async trong cùng một tiến trình, không có hàng đợi tin nhắn. Coordinator truyền input bằng tham số hàm và nhận kết quả bằng giá trị trả về có kiểu (`ItemsSummary`, `PaymentFindings`, `DeliveryFindings`, danh sách refund). Phần quan sát được là trace: `task_assigned` (coordinator → agent, `decision_code` ghi việc giao), `tool_result_consumed` (agent, `tool_name` và `evidence_refs`), `handoff` (agent → coordinator, `decision_code` ghi kết quả, `attributes` ghi các số như `order_status`, `captured_brl`, `conflicts`).
- **Correlation:** mọi event và mọi lời gọi tool mang `case_id`. `Context` được tạo mới cho mỗi case và giữ toàn bộ evidence của case đó, nên không có đường dùng chéo case.
- **Điều kiện handoff** (do coordinator quyết định sau mỗi handoff):
  - `ORDER_NOT_FOUND`: chỉ giao thêm cho payment agent để lấy bằng chứng vắng mặt (`found=false`), không gọi shipment, refund, policy.
  - `order_status` là `canceled` hoặc `unavailable`: giao refund agent trước. Có refund record thì kết luận `refund_failed` (nếu có bản ghi `failed`) hoặc `refund_pending`; không có thì giao payment agent rồi kết luận `canceled_order_paid` hoặc `unavailable_order_paid`.
  - Trạng thái khác: giao payment agent, rồi shipment agent. Có bất thường thanh toán và giao trễ cùng lúc thì lời khách có "late" quyết định bên nào đứng đầu.
  - Sau khi có `Draft`, giao policy agent, rồi verifier.
- **Timeout và vòng lặp:** mỗi agent được giao tối đa một lần và mỗi tool được gọi tối đa một lần với cùng tham số (cache idempotency theo `(case_id, tool, args)`). Mỗi case có tối đa 4 lời gọi dữ liệu (order, items, rồi payments và shipment, hoặc refunds và payments) cộng tối đa 2 lời gọi policy (một topic theo kết luận, thêm `data_sources` khi có xung đột), nên không thể lặp vô hạn. Timeout nằm ở gateway (`call_timeout` 60s mỗi lần thử, tối đa 3 lần thử); agent không có timeout riêng.
- **Trace không chứa suy luận:** chỉ có mã quyết định, tên tool, ref và vài con số tổng hợp.

## 4. Evidence lifecycle

1. **Validate:** `EvidenceGateway.call` kiểm mỗi response theo `mcp-evidence-response-v1` (`contracts.validate_evidence`). Response sai contract thành `ErrorKind.INVALID_RESPONSE`, không được dùng.
2. **Lưu:** `Context.fetch` đặt evidence vào `Context.evidence` theo khoá tool (`get_order`, `get_payments`, ...) hoặc `policy:<topic>`, rồi emit `tool_result_consumed` với đúng `evidence_ref` do server cấp. Không tự tạo hay sửa ref.
3. **Map vào output:** mỗi `Draft` có danh sách `cite` ghi các khoá evidence làm căn cứ. `render` đổi các khoá đó thành `evidence_refs`. Mỗi loại vấn đề chỉ trích các domain mà GUIDE liệt kê cho loại đó (ví dụ `duplicate_charge` chỉ trích `get_payments` và policy `payments`; `late_delivery_*` trích order, items, shipment và policy). Evidence đã lấy nhưng không làm căn cứ vẫn có `tool_result_consumed` trong trace nhưng không vào `evidence_refs`.
4. **Evidence vắng mặt:** `found=false` là kết quả bình thường. Case `insufficient_evidence` trích chính `get_order` và `get_payments` có `found=false`.
5. **Không tái sử dụng giữa các case:** `case_id` nằm trong khoá idempotency, server giới hạn mỗi lời gọi trong phạm vi một case, và CLI gọi `gateway.forget_case(case_id)` sau mỗi case. Verifier kiểm mọi ref trong output đều nằm trong `Context.evidence` của chính case đó.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`). Chuỗi lỗi thật của server: `503 service unavailable, try again`, đã nằm trong `TRANSIENT_MARKERS` | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Thực thể không có (`found=false`) | Không cần: đây là kết quả hợp lệ, không phải lỗi | Kết luận `insufficient_evidence`, confidence 0,4, hoàn 0, trích evidence vắng mặt, `ESCALATE_TO_MANUAL_REVIEW` | `handoff` `ORDER_NOT_FOUND`, rồi `verification_completed` `PASS` |
| Lỗi `not_found` của server (hiếm) | Không: cache âm theo idempotency key | Fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Không áp dụng: workflow không dùng LLM | Không cần | Không có |
| Source conflict | Không retry: hai nguồn đều trả được, chỉ lệch nhau. Phát hiện khi `order_delivered_customer_date` khác `shipment.delivered_at` | Gọi `get_policy(topic="data_sources")`, dùng tracking của hãng (shipment) vì policy nói nó có thẩm quyền hơn bản ghi đơn, ghi `data_conflicts` (`field=delivered_at`, `selected_source=shipment`, `resolution_code=CARRIER_TRACKING_AUTHORITATIVE`), giảm confidence từ 0,95 xuống 0,9 | `policy_decided` `APPLY_DATA_SOURCES`; `handoff` của shipment-agent có `conflicts` lớn hơn 0 |
| Invalid specialist result (verifier phát hiện vi phạm) | Không | `downgrade`: `needs_investigation`, confidence tối đa 0,4, bỏ mọi dòng hoàn tiền, hành động `ESCALATE_TO_MANUAL_REVIEW`; giữ nguyên evidence | `verification_completed`, `DOWNGRADED_<luật>` (ví dụ `DOWNGRADED_REFUND_EXCEEDS_CAPTURED`) |
| `get_policy` không lấy được | Có (3 lần, trong gateway) | Vẫn chốt kết luận dựa trên evidence đơn, thanh toán, giao hàng, nhân confidence với 0,7, không trích policy | `handoff` `POLICY_PARTIAL` |
| Lời gọi dữ liệu khác hết retry (kể cả `get_shipment`) | Có (3 lần) | Cả case rơi về fallback của CLI, kể cả khi agent khác đã có kết luận. Đây là điểm yếu đã biết, xem báo cáo mục 3.3 (`L3A_MOCK_098`) | `FALLBACK_TOOL_TRANSIENT` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`). Không chuyển evidence thiếu thành dữ liệu phỏng đoán: khi không đủ evidence, đầu ra là `insufficient_evidence` hoặc `needs_investigation`, hoàn 0, confidence thấp.

## 6. Verification invariants

Verifier (`verify` trong `workflow.py`, không gọi tool) kiểm các bất biến sau trên output đã render. Vi phạm bất kỳ điều nào thì `downgrade` và ghi mã đầu tiên vào `decision_code`.

| Bất biến | Mã khi vi phạm |
| --- | --- |
| Tổng `refund_lines[].amount_brl` bằng `recommended_refund_brl` (so bằng `Decimal`, 2 chữ số) | `REFUND_LINES_SUM_MISMATCH` |
| `no_action` thì tiền hoàn bằng 0 | `NO_ACTION_WITH_REFUND` |
| `action_required` thì có hành động | `ACTION_REQUIRED_WITHOUT_ACTION` |
| `action_required` thì tiền hoàn lớn hơn 0 | `ACTION_REQUIRED_WITHOUT_REFUND` |
| `insufficient_evidence` thì hoàn 0 và confidence không quá 0,5 | `INSUFFICIENT_EVIDENCE_NOT_LOW_CONFIDENCE` |
| `confidence` nằm trong [0, 1] | `CONFIDENCE_OUT_OF_RANGE` |
| Mọi `evidence_ref` trong output đã nhận từ gateway trong chính case này | `CITED_REF_NOT_RECEIVED_IN_CASE` |
| `order_ids` chỉ chứa order mà case tham chiếu | `ENTITY_NOT_IN_CASE` |
| Tiền hoàn không vượt tổng đã capture (khi đã đọc thanh toán) | `REFUND_EXCEEDS_CAPTURED` |

Kiểm tra schema đầy đủ do CLI làm ngay sau `solve_case` (`contracts.validate_output`) và lại bằng `day24 validate`; verifier không lặp lại.

Chưa có trong verifier: kiểm payment reference và seller khớp evidence (agent chỉ lấy id từ evidence nên không tự tạo), và kiểm nhất quán trách nhiệm với hành động (bên chịu trách nhiệm được chọn cố định theo từng loại vấn đề trong `draft_*`).

## 7. Reproducibility

- **Môi trường:** Python 3.13.16, `.venv` riêng; `pip install -e ".[dev]"` theo `pyproject.toml`. Phiên bản đã cài khi chạy: `mcp` 2.3.0, `httpx2` 2.18.1, `jsonschema` 4.26.0, `python-dotenv` 1.2.4, `pytest` 8.4.2, `ruff` 0.17.7. Không có lockfile; `pyproject.toml` chỉ khoá theo khoảng phiên bản.
- **Dữ liệu:** `day26-cases-v2.zip` (SHA-256 `4cc6a307...43cd`, release `data-v2`) và Olist từ Kaggle `olistbr/brazilian-ecommerce`; `day24 build-world` kiểm mã băm.
- **Model/config:** không dùng LLM (`LLM_PROVIDER` để trống, rules-only). Toàn bộ quyết định là luật xác định trong `analysis.py` và `workflow.py`.
- **Ngẫu nhiên:** chỉ có jitter của backoff trong `RetryPolicy` và lỗi do `--fault-rate` của mock server tiêm; không dùng seed. Vì vậy `retries` và `fallback_cases` thay đổi giữa các lần chạy `fault > 0`, còn lần chạy `fault=0` luôn ra 461 request và 0 retry.
- **Song song:** không có. Case chạy tuần tự, lời gọi trong một case chạy tuần tự.
- **Lệnh chạy:**
  ```text
  day24 mock-server [--fault-rate F]      # terminal riêng
  day24 run --note "final"                # mock-server không lỗi
  day24 validate
  day24 package
  day24 verify --mssv 2A202603836
  ```
- **Tài nguyên:** CPU, không cần GPU; chỉ cần mock-server local trên cổng 8001. `MCP_API_KEY` nằm trong `.env`, không commit.
