# Architecture Record · Day 24 · Track 3

Thiết kế của `solve_case` trong `src/student_agent/workflow.py` (Doan Sy Hung, 2A202603990).
Tài liệu mô tả quyết định có thể kiểm chứng qua code, output và trace; không chứa prompt hay
chain-of-thought (workflow không dùng LLM).

## 1. System overview

```text
inputs/<case_id>.json
      │  (CLI ghi case_received)
      ▼
Coordinator ── classify_claim(customer_message): refund | payment | delivery | unknown
      │        (chỉ để CHỌN agent; không dùng làm dữ kiện)
      ├─task_assigned─▶ Order agent ──get_order──────────────▶ ResilientGateway ─▶ MCP server
      │                   found=false → insufficient_evidence        (idempotency, retry,
      │                                                               timeout, try_call)
      ├─ order_status ∈ {canceled, unavailable} hoặc claim=refund
      │     ├─▶ Refund agent ──get_refunds   → refund_failed / refund_pending
      │     └─▶ (không có refund) Order agent get_order_items (unavailable)
      │                           Payment agent get_payments → canceled/unavailable_order_paid
      ├─ claim=delivery
      │     └─▶ Shipment agent ──get_shipment (+ policy data_sources khi lệch nguồn)
      │            trễ → Order agent get_order_items → late_delivery_seller / _logistics
      │            không trễ → unsupported_claim
      └─ còn lại (payment / unknown)
            └─▶ Payment agent get_payments + Order agent get_order_items
                   → duplicate_charge / payment_mismatch / valid_split_payment / unsupported_claim
      │
      ├─▶ Policy agent ──get_policy(topic đúng loại vấn đề) ── policy_decided
      ▼
build_output (schema day24-l3a-output-v2) ─▶ Verifier (không gọi tool)
      │  PASS → giữ;  vi phạm invariant → downgrade thành insufficient_evidence
      ▼
verification_completed → outputs/<case_id>.json, traces/trace.jsonl (CLI ghi case_finalized)
```

Mỗi case chạy tuần tự trong một `CaseContext` riêng. Context giữ evidence nhận được trong case đó
(`refs`, `data`) và danh sách nguồn không trả lời (`missing`). CLI gọi `gateway.forget_case()`
sau mỗi case.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator (`investigate`) | `case` (input), kết quả handoff của các agent | Đọc `referenced_order_ids`; phân loại lời khách bằng regex để chọn agent; định tuyến theo `order_status` và loại khiếu nại; ghép `Finding`. **Không gọi tool.** | `task_assigned` (target, decision_code), `Finding` nháp cho verifier |
| Order/item (`order_agent`, `items_agent`) | `order_id` | `get_order`: đơn có tồn tại không, trạng thái, ngày giao theo order. `get_order_items`: item, seller, `price`, `freight_value`, `shipping_limit_date` | `handoff` `ORDER_FOUND` / `ORDER_NOT_FOUND` / `ORDER_SOURCE_UNAVAILABLE`; `ITEMS_FOUND` / `ITEMS_UNAVAILABLE` |
| Payment (`payment_agent`, `payment_analysis`, `canceled_or_unavailable`) | `order_id`, items | `get_payments`: các capture; so tổng capture với Σ(price + freight); tìm capture trùng `authorization_id` + số tiền | `handoff` `CAPTURES_<n>` / `PAYMENTS_UNAVAILABLE` |
| Refund (`refund_agent`) | `order_id`, `received_at` của case | `get_refunds`: trạng thái `failed` / `pending`; so `received_at` với `expected_by` (SLA) | `handoff` `REFUND_FAILED` / `REFUND_PENDING` / `REFUND_PENDING_OVERDUE` / `NO_REFUND_ON_RECORD` / `REFUND_ALREADY_PROCESSED` |
| Shipment (`shipment_analysis`) | `order_id`, order | `get_shipment`: ngày giao, ngày hẹn, `handed_to_carrier_at`, `carrier_id`; phát hiện xung đột ngày giao giữa order và shipment | `handoff` `DELIVERED_LATE` / `DELIVERED_ON_TIME` / `DELIVERY_DATE_CONFLICT` / `SHIPMENT_NOT_FOUND` / `DELIVERY_NOT_CONFIRMED` |
| Policy (`policy_agent`) | topic + decision code từ agent gọi | `get_policy(topic)` với **đúng một** topic cho loại vấn đề (`refund`, `refund_sla`, `payments`, `late_delivery`, `data_sources`) | `policy_decided` (decision_code + ref policy), `handoff` |
| Verifier (`verify`, `downgrade`) | output nháp, `ctx.refs` | Kiểm invariant mục 6. **Không gọi tool.** | `verification_completed` `PASS` hoặc `DOWNGRADED_<lý do>` |

Quyền gọi tool:

| Tool | Actor được gọi |
| --- | --- |
| `get_order`, `get_order_items` | order-agent |
| `get_payments` | payment-agent |
| `get_refunds` | refund-agent |
| `get_shipment` | shipment-agent |
| `get_policy` | policy-agent |
| `get_seller`, `get_customer`, `get_product` | không agent nào (không cần cho 11 loại vấn đề; tránh gọi thừa và tránh gọi với id đoán) |

## 3. Giao tiếp giữa các agent

- **Envelope.** Các agent là hàm `async` trong cùng tiến trình, chia sẻ một `CaseContext`
  (`case`, `gateway`, `trace`, `refs`, `data`, `missing`). Coordinator truyền tham số tối thiểu
  (`order_id`, order đã lấy, `base` entities) và nhận lại dữ liệu đã chuẩn hoá (list capture,
  list item) hoặc một `Finding`: `primary_issue`, `case_status`, `confidence`, `cause`, `parties`,
  `refund_lines`, `actions`, `cite` (danh sách khoá evidence), `conflicts`, `entities`.
- **Correlation.** Mọi lời gọi MCP và mọi trace event mang `case_id` của case đang xử lý.
  Idempotency key của gateway chứa `case_id`, nên không thể dùng chéo evidence giữa các case.
- **Trace.** Mỗi bước giao việc ghi `task_assigned` (actor `coordinator`, `target` = agent,
  `decision_code` như `CHECK_PAYMENTS`). Agent dùng evidence ghi `tool_result_consumed`
  (`tool_name`, `evidence_refs`). Agent trả kết quả ghi `handoff` (`target` = `coordinator`,
  `decision_code` là kết quả quan sát được). Policy agent ghi thêm `policy_decided`. Chỉ ghi mã
  quyết định, không ghi nội dung suy luận hay dữ liệu khách.
- **Điều kiện handoff.** Agent handoff ngay sau khi có kết quả hoặc khi nguồn không trả lời.
  Coordinator quyết định bước tiếp theo dựa trên decision code và dữ liệu, ví dụ:
  - `ORDER_NOT_FOUND` thì dừng;
  - `NO_REFUND_ON_RECORD` với đơn canceled thì sang payment-agent;
  - `DELIVERY_DATE_CONFLICT` thì gọi policy `data_sources`.
- **Timeout và tránh vòng lặp.** Luồng là cây quyết định một chiều, không có vòng lặp giữa agent:
  mỗi case gọi tối đa 5 tool (đo được: 361 lời gọi cho 100 case). `CaseContext.fetch` nhớ kết quả theo khoá tool, nên một tool không
  bị gọi hay trace hai lần trong cùng case. Timeout và retry nằm ở `ResilientGateway`
  (`call_timeout` 60 s, tối đa 3 lần thử); agent không tự retry.

## 4. Evidence lifecycle

1. **Nhận và validate.** `EvidenceGateway.call` (`mcp_gateway.py`) kiểm envelope
   `day24-mcp-evidence-v1` bằng JSON Schema trước khi trả về. Response sai contract thành
   `ErrorKind.INVALID_RESPONSE`.
2. **Lưu.** `CaseContext.fetch` lưu `evidence_ref` vào `ctx.refs[key]` và `data` vào
   `ctx.data[key]`, với `key` = tên tool hoặc `policy:<topic>`. Ngay khi agent nhận evidence,
   fetch emit `tool_result_consumed` với đúng ref đó.
3. **Map vào claim/output.** Mỗi `Finding` khai báo `cite`: danh sách khoá evidence **thật sự hỗ
   trợ** kết luận. Ví dụ:

   | Kết luận | Evidence trích dẫn |
   | --- | --- |
   | `duplicate_charge` | order, items, payments, policy `payments` |
   | `late_delivery_*` | order, items, shipment, policy `late_delivery` (+ `data_sources` khi xung đột) |
   | `insufficient_evidence` do đơn không tồn tại | chỉ ref `get_order` với `found=false` |

   Evidence đã xem nhưng không dùng (ví dụ `get_refunds` rỗng ở case canceled) có trong trace
   nhưng không vào `evidence_refs` của output. `build_output` chỉ chuyển khoá có trong `ctx.refs`
   thành ref, nên không thể trích dẫn ref không nhận được.
4. **Không tái sử dụng.** `CaseContext` tạo mới cho mỗi case. Verifier từ chối ref không nằm
   trong `ctx.refs` của case hiện tại. CLI gọi `forget_case` để xoá cache của gateway.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`). Mock server trả `503 service unavailable, try again`, khớp `TRANSIENT_MARKERS` (`"503"`, `"unavailable"`, `"try again"`) | Agent dùng `try_call`: hết retry thì `ToolOutcome(ok=False)`, tool vào `ctx.missing`, case hạ cấp thành `insufficient_evidence` / `needs_investigation`, confidence 0,25, hoàn 0, chỉ trích dẫn ref đã nhận. Đo được ở `fault=0.2`: 3 lời gọi thất bại hẳn → 3 case hạ cấp, `fallback_cases` = 0 | `handoff` `*_UNAVAILABLE`, `verification_completed` `PASS` với attribute `missing_sources` > 0; cause code `*_SOURCE_UNAVAILABLE` |
| Not found | Không: cache âm theo idempotency key | Entity không tồn tại trả evidence `found=false` (không phải lỗi): dùng làm bằng chứng vắng mặt cho `insufficient_evidence` | `handoff` `ORDER_NOT_FOUND` / `SHIPMENT_NOT_FOUND`, cause `ORDER_NOT_FOUND` |
| Response sai evidence contract | Không | `try_call` trả `ok=False` → hạ cấp như dòng đầu, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` nếu lên tới CLI; trong workflow là `missing_sources` |
| LLM lỗi / timeout / JSON hỏng | Không áp dụng: workflow không dùng LLM, chỉ dùng luật (regex + so sánh số) | Không cần | Không trace prompt |
| Source conflict | Không retry (dữ liệu nhất quán, chỉ hai nguồn lệch nhau) | So `order.order_delivered_customer_date` với `shipment.delivered_at`; nếu khác, gọi `get_policy("data_sources")` và dùng nguồn policy chọn (shipment). Ghi `data_conflicts` `{field, sources, selected_source, resolution_code}`, trích dẫn ref policy, giảm confidence từ 0,9 xuống 0,8 | `handoff` `DELIVERY_DATE_CONFLICT`, `policy_decided` `CARRIER_TRACKING_AUTHORITATIVE` |
| Invalid specialist result | Không | Dữ liệu specialist không đủ để áp luật (shipment chưa giao, items rỗng khi cần freight, tổng capture < tổng đơn, refund pending quá SLA) thì không đoán: trả `insufficient_evidence` hoặc `needs_investigation`. Verifier thấy output vi phạm invariant thì `downgrade` thành `insufficient_evidence`, giữ ref thật, bỏ tiền hoàn | `verification_completed` `DOWNGRADED_<INVARIANT>`; cause `DELIVERY_NOT_CONFIRMED`, `CAPTURED_BELOW_ORDER_TOTAL`, `REFUND_PAST_SLA` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

Retry có giới hạn và idempotent. Missing evidence không bao giờ được chuyển thành dữ liệu phỏng
đoán.

## 6. Verification invariants

Verifier (`verify` trong `workflow.py`) chạy trên output đã ghép, trước khi trả về CLI:

1. **Schema.** Output ghép bằng `build_output` với đủ field bắt buộc của `l3a-output-v2`. CLI
   validate lại bằng JSON Schema trước khi ghi file.
2. **Money totals.** Σ `refund_lines[].amount_brl` = `recommended_refund_brl` (làm tròn 2 chữ
   số). `recommended_refund_brl` được tính từ các dòng, không nhập riêng.
3. **Status/refund/action consistency.**
   - `no_action` thì không có tiền hoàn.
   - `action_required` thì phải có ít nhất một `resolution_action`.
4. **Insufficient evidence.** `primary_issue = insufficient_evidence` thì confidence ≤ 0,5 và hoàn
   0 BRL.
5. **Evidence ownership.** Mọi `evidence_ref` trong output thuộc tập ref gateway trả cho **case
   này** (`ctx.refs`).
6. **Claim linkage.** Kết luận khác `insufficient_evidence` phải trích dẫn ít nhất một ref. Mỗi
   ref trích dẫn đã có `tool_result_consumed` (do `fetch` emit).
7. **Confidence bounds.** Confidence nằm trong [0, 1].

Thêm các ràng buộc do cách dựng output:
- **Entity scope:** `affected_entities` chỉ lấy id từ evidence (order, item, seller, payment
  reference, shipment id).
- **Responsibility:** `late_delivery_seller` chỉ gán `seller` cho seller có item bị bàn giao sau
  `shipping_limit_date`. `late_delivery_logistics` gán `logistics_provider` = `carrier_id` của
  shipment.

Vi phạm bất kỳ invariant nào thì hạ cấp (không sửa output cho "đẹp") và ghi
`DOWNGRADED_<INVARIANT>`. Trong lần `final`, 100/100 case `PASS`.

## 7. Reproducibility

- **Model/config:** không dùng LLM (`LLM_PROVIDER` trống). Workflow tất định: cùng input và cùng
  dữ liệu gateway cho cùng output, chỉ `evidence_ref` mới mỗi lần chạy.
- **Ngưỡng:**
  - confidence 0,9 khi kết luận rõ, 0,8 khi có xung đột nguồn, 0,25 khi thiếu evidence;
  - sai số tiền `MONEY_TOLERANCE = 0,01` BRL;
  - trễ giao tính theo ngày lịch; trách nhiệm seller tính theo datetime (cả giờ).
- **Retry:** `RetryPolicy` mặc định, không sửa (`max_attempts` 3, `base_delay` 0,5 s,
  `max_delay` 8 s, jitter 0,25, `call_timeout` 60 s). Jitter dùng `random.Random()` không seed,
  nên thời gian chờ giữa các retry thay đổi giữa các lần chạy; lỗi tiêm của mock server cũng
  ngẫu nhiên, nên `retries` ở `fault>0` khác nhau giữa các lần.
- **Concurrency:** 100 case chạy tuần tự (CLI); trong một case các agent gọi tool tuần tự.
- **Dependency:** Python 3.12, cài bằng `pip install -e ".[dev]"` theo ràng buộc phiên bản trong
  `pyproject.toml` (`mcp>=2,<3`, `jsonschema>=4.25,<5`, `httpx2>=2,<3`).
- **Dữ liệu:** `day26-cases-v2.zip` + Olist Kaggle, ghép bằng `day24 build-world` (kiểm
  `world_sha256`).
- **Lệnh chạy:**

  ```powershell
  day24 mock-server            # terminal riêng, không --fault-rate cho lần nộp
  day24 run --note "final"
  day24 validate
  day24 package
  day24 verify --mssv 2A202603990
  ```

- **Tài nguyên:** CPU, không cần GPU; 100 case khoảng 2 s với server local không lỗi, khoảng 51 s
  ở `fault=0.2`.
