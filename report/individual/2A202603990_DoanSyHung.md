# Báo cáo Day 24 · Track 3 · Doan Sy Hung · 2A202603990

Fork: https://github.com/hgmdz1210/K5-L3B-Track3-Day24-DoanSyHung-2A202603990-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `5e67232` (`Du doan thi nghiem`), tạo trước lần chạy thí nghiệm đầu tiên
(`fault=0`, cột `at` = 2026-12-10T10:11:42Z trong `results/runs.csv`).

**Cơ sở dự đoán.** Lần chạy `dev` cuối (workflow_sha `dfaa870b3b3f`, server không lỗi) có
`requests = 361`, `server_calls = 361`, `cache_hits = 0`, `retries = 0`. Mỗi case gọi mỗi
`(tool, args)` đúng một lần (`CaseContext.fetch` nhớ kết quả), nên coi R = 361 lời gọi logic.
Mock server tiêm lỗi `503 service unavailable` độc lập với xác suất p cho **mỗi** lần gọi.
`ResilientGateway` coi 503 là lỗi transient, thử tối đa `max_attempts = 3` lần, backoff
0,5 s → 1 s (± 25 % jitter). Với một lời gọi logic:

- số retry kỳ vọng = P(lần 1 lỗi) + P(lần 1 và 2 lỗi) = p + p²;
- xác suất thất bại hẳn (cả 3 lần lỗi) = p³;
- `server_calls` = `requests` + `retries` (mỗi retry là một lần gọi server thêm; không có
  `cache_hits` vì agent không gọi lặp).

Workflow gọi tool bằng `gateway.try_call`, không phải `gateway.call`: khi hết retry, agent nhận
`ToolOutcome(ok=False)` và tự hạ cấp case thành `insufficient_evidence` / `needs_investigation`
(confidence 0,25, hoàn 0 BRL), **không** raise `GatewayError` lên CLI. Vì vậy `fallback_cases`
(chỉ đếm fallback của CLI) dự đoán bằng 0 ở cả 3 điều kiện; lỗi không cứu được sẽ hiện ở cột
`failures` và ở số case bị hạ cấp, không ở `fallback_cases`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm; giống lần `dev`: `server_calls = requests = 361`, `failures = 0`. |
| `fault=0.05` | ≈ 19 (khoảng 10–28) | 0 | 361 × (0,05 + 0,0025) ≈ 19; độ lệch chuẩn ≈ 4,4. P(thất bại hẳn) = 0,05³ = 0,000125 → kỳ vọng 361 × 0,000125 ≈ 0,05 lời gọi, nên `failures` ≈ 0 và không case nào bị hạ cấp. `server_calls` ≈ 361 + 19 ≈ 380. |
| `fault=0.2` | ≈ 87 (khoảng 70–105) | 0 | 361 × (0,2 + 0,04) ≈ 87; độ lệch chuẩn ≈ 9,7. P(thất bại hẳn) = 0,2³ = 0,008 → kỳ vọng 361 × 0,008 ≈ 2,9, tức `failures` ≈ 3 (khoảng 0–6). Mỗi lời gọi thất bại làm 1 case bị agent hạ cấp thành `insufficient_evidence` (không phải fallback CLI). `requests` có thể giảm nhẹ dưới 361 vì case hỏng ở `get_order` dừng sớm, không gọi các agent sau. `server_calls` ≈ 361 + 87 ≈ 448. Thời gian chạy dài hơn rõ (≈ 87 lần chờ 0,5–1 s ≈ 1 phút) vì các case chạy tuần tự. |

Dự đoán phụ: ở `fault=0.2`, điểm của các case bị hạ cấp sẽ thấp vì thiếu evidence bắt buộc,
nên lần chạy được chấm phải là lần `final` với server không lỗi.

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

| Metric | Dự đoán | Đo được | Đánh giá |
|---|---|---|---|
| `retries`, `fault=0` | 0 | 0 | đúng |
| `retries`, `fault=0.05` | ≈ 19 (10–28) | 21 | trong khoảng, lệch +2 |
| `retries`, `fault=0.2` | ≈ 87 (70–105) | 79 | trong khoảng, lệch −8 |
| `failures`, `fault=0.2` | ≈ 3 (0–6) | 3 | đúng |
| `fallback_cases`, cả 3 điều kiện | 0 | 0 | đúng |
| `requests`, `fault=0.2` | giảm nhẹ dưới 361 | 358 | đúng hướng (−3) |
| `server_calls`, `fault=0.05` / `0.2` | ≈ 380 / ≈ 448 | 382 / 437 | `0.2` thấp hơn 11 vì `retries` thấp hơn 8 và `requests` thấp hơn 3 |

Không dự đoán nào sai về cơ chế. Hai số lệch kỳ vọng (`retries` 21 so với 19 ở `fault=0.05`,
79 so với 87 ở `fault=0.2`) đều nằm trong ±1 độ lệch chuẩn đã tính (4,4 và 9,7): lỗi được tiêm
ngẫu nhiên, mỗi lần chạy chỉ là một mẫu. Điều mình dự đoán chưa đủ chi tiết là **vì sao
`requests` giảm đúng 3**: mỗi lời gọi thất bại hẳn làm agent hạ cấp case ngay và bỏ qua lời gọi
`get_policy` phía sau, nên mỗi failure bớt đúng một request (xem mục 1).

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`). Cả 3 lần chạy dùng cùng code (`workflow_sha` `dfaa870b3b3f`), server khởi
động lại với `--fault-rate` mới trước mỗi lần, 100 case chạy tuần tự.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `dfaa870b3b3f` | 361 | 361 | 0 | 0 | 0 |
| `fault=0.05` | `dfaa870b3b3f` | 361 | 382 | 21 | 0 | 0 |
| `fault=0.2` | `dfaa870b3b3f` | 358 | 437 | 79 | 3 | 0 |

Lần chạy được chấm là `final` (cùng `workflow_sha`, server không lỗi): `requests` 361,
`server_calls` 361, `retries` 0, `failures` 0, `fallback_cases` 0.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở `fault=0.05`, server trả 21 lỗi 503 (audit
  của lần chạy này: 21 dòng `outcome=error`), retry che **21/21** lỗi: `failures` = 0, không case
  nào bị hạ cấp. Ở `fault=0.2`, server trả 82 lỗi 503; 79 lỗi được retry che, 3 lời gọi lỗi cả
  3 lần liên tiếp nên `failures` = 3. Tức là retry che **96,3 %** lỗi (79/82) và **99,2 %** lời
  gọi logic vẫn thành công (355/358). Theo audit, ở `fault=0.2` có 44 lời gọi thành công ở lần
  thử 2 và 14 lời gọi thành công ở lần thử 3. Với `max_attempts = 3`, xác suất một lời gọi thất
  bại hẳn là p³: 0,000125 ở `fault=0.05` (gần như không bao giờ) nhưng 0,008 ở `fault=0.2`
  (khoảng 3 trên 358 lời gọi). Vì vậy retry 3 lần che trọn vẹn ở `fault=0.05`, và bắt đầu có
  lời gọi thất bại hẳn ở `fault=0.2`.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** `requests` đếm
  lời gọi logic của agent; `server_calls` đếm mọi lần gửi tới server, kể cả lần gửi lại sau lỗi
  503. Không có `cache_hits` (= 0 ở cả 3 điều kiện) vì `CaseContext.fetch` không gọi lặp, nên
  `server_calls − requests = retries`: ở `fault=0.05` là 382 − 361 = **21** = `retries`; ở
  `fault=0.2` là 437 − 358 = **79** = `retries`. Ở `fault=0`, hai số bằng nhau (361 = 361).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận?**
  `fallback_cases` = 0 vì workflow dùng `gateway.try_call`: không có `GatewayError` nào lên tới
  CLI. Nhưng 3 lời gọi thất bại hẳn làm agent **tự hạ cấp** 3 case. Trace của lần chạy này đã bị
  lần `final` ghi đè; mình xác định 3 lời gọi đó bằng cách đọc tay `mock-data/audit.jsonl`
  (run_id `run_754dd6678534`, nhóm theo `case_id`, `tool`, `args`, lấy nhóm có 3 lần `error` và
  không lần `ok` nào; code nộp bài không đọc file này):

  | Case | Lời gọi thất bại hẳn | Kết luận ở `final` (server không lỗi) | Kết luận ở `fault=0.2` |
  |---|---|---|---|
  | `L3A_MOCK_013` | `get_payments` | `duplicate_charge`, hoàn 126,33 BRL | `insufficient_evidence`, hoàn 0 |
  | `L3A_MOCK_046` | `get_order_items` | `late_delivery_seller`, hoàn 18,23 BRL | `insufficient_evidence`, hoàn 0 |
  | `L3A_MOCK_059` | `get_payments` | `payment_mismatch`, hoàn 15,68 BRL | `insufficient_evidence`, hoàn 0 |

  Cả 3 case thành `needs_investigation`, confidence 0,25, `ESCALATE_TO_MANUAL_REVIEW`: hệ thống
  không đoán, nhưng khách bị hoãn tổng cộng 160,24 BRL lẽ ra được hoàn, và output thiếu evidence
  bắt buộc nên sẽ bị chấm thấp. Ở mỗi case này agent dừng trước bước `get_policy`, nên `requests`
  giảm từ 361 xuống 358 (−3). Vì vậy lần chạy nộp bài là `final` với server không lỗi.

Thời gian chạy (từ dòng audit đầu tiên tới cột `at`): `fault=0` khoảng 2 s, `fault=0.05`
khoảng 14 s, `fault=0.2` khoảng 51 s. Thời gian tăng chủ yếu vì backoff 0,5–1 s trước mỗi retry,
cộng dồn qua 100 case chạy tuần tự.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Trên 11 kịch bản: naive CRASH 8, resilient CRASH 0 (OK 7, FALLBACK 4).

**Kịch bản naive crash: `server_503_twice`.** Naive gọi `get_order` một lần, nhận lỗi
`503 service unavailable` và crash ngay sau 1 lời gọi. Resilient xử lý qua hai cơ chế trong
`resilience.py`:

1. `classify()` thấy chuỗi `"503"` (và `"unavailable"`) thuộc `TRANSIENT_MARKERS`, nên xếp lỗi
   vào `ErrorKind.TRANSIENT`, tức là được phép retry.
2. `ResilientGateway._call_with_retry()` thử lại tối đa `RetryPolicy.max_attempts = 3` lần, chờ
   `RetryPolicy.delay()` (backoff mũ 0,5 s → 1 s, jitter ±25 %) giữa các lần.

Kết quả: OK sau 2 retry (4 lời gọi server). Đây đúng là lỗi mà mock server tiêm ở mục 1
(`503 service unavailable, try again`).

**Kịch bản gọi trùng: `duplicate_calls`.** Naive gửi 5 lời gọi tới server. Resilient chỉ gửi 2
(dedup 3) nhờ `idempotency_key(case_id, tool, args)`, một SHA-256 của request dạng chuẩn:
lời gọi lặp lại lấy kết quả từ cache `_results`, lời gọi song song cùng key chờ chung một future
trong `_inflight`. Vì `case_id` nằm trong key, evidence không bao giờ dùng chéo case.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.
Ref lấy từ lần chạy `final`.

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách:** "I paid for order 17730abf... and never heard back. What happened?" Khách nói
  đã trả tiền, nhưng không nêu số tiền hay vấn đề cụ thể.
- **Luồng:** coordinator giao `LOOKUP_ORDER` cho order-agent. `get_order` trả `found=false`
  (ref `ev_MOCK_wooObAeFs0YJr5PqEsdSNXIMuXiAklsE`), và order-agent handoff `ORDER_NOT_FOUND`.
  Coordinator dừng ở đây, không gọi payment hay shipment: các tool đó tra theo `order_id`, nên
  không có đơn thì không có gì để tra.
- **Kết luận:** `insufficient_evidence`, `needs_investigation`, confidence **0,25**, hoàn 0 BRL,
  `ESCALATE_TO_MANUAL_REVIEW`, `responsible_parties` = `unknown`. Output trích dẫn đúng 1 ref:
  chính evidence `found=false`, tức bằng chứng của sự vắng mặt. Verifier kiểm
  `insufficient_evidence` đi với confidence ≤ 0,5 và không hoàn tiền, rồi ra `PASS`.
- **Vì sao không phải `unsupported_claim`:** `unsupported_claim` cần evidence **nói ngược** lời
  khách, ví dụ đơn tồn tại và đã giao. Ở đây không có evidence nào về đơn, nên không thể khẳng
  định lời khách sai. Có thể khách nhập sai mã đơn, nên chuyển cho người xem.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_021`

- **Lời khách:** "Order be8e8221... arrived 22 days late. I want compensation."
- **Luồng và evidence:**
  1. order-agent `get_order` (`ev_MOCK_zfGKhGe0iNGbxdFW0VIl8U9vd8HYmH12`): `order_delivered_customer_date`
     = 2018-01-08 17:35:24, hẹn giao 2017-12-18.
  2. shipment-agent `get_shipment` (`ev_MOCK_T-7M9GHcpN48RcX1dZKm-yZY_6UJaH43`): `delivered_at`
     = **2018-01-09** 19:35:24. Hai nguồn lệch nhau 1 ngày, nên shipment-agent handoff
     `DELIVERY_DATE_CONFLICT`.
  3. policy-agent `get_policy("data_sources")` (`ev_MOCK_CnuUgkDxsHJnBiSpOY7pDqQq48BMaY95`):
     "Carrier tracking (shipment) is authoritative over the order record". Ghi `policy_decided`
     `CARRIER_TRACKING_AUTHORITATIVE`, chọn ngày của shipment.
  4. Trễ theo ngày lịch: 2018-01-09 > 2017-12-18, trễ 22 ngày (khớp lời khách; theo order chỉ
     là 21 ngày).
  5. order-agent `get_order_items` (`ev_MOCK_gebSowcyi0mx51M1I_sqJhCglYdPodUV`):
     `shipping_limit_date` = 2017-12-04 03:31:44. Bàn giao cho hãng lúc 2017-11-29 18:59:01,
     **trước** hạn, nên seller không có lỗi.
  6. policy-agent `get_policy("late_delivery")` (`ev_MOCK_GgYGTqXFD19iv5qsU4Y_LmsxjreJ-LXd`):
     bồi thường tổng `freight_value`, lỗi thuộc hãng vận chuyển.
- **Kết luận:** `late_delivery_logistics`, `action_required`, bên chịu trách nhiệm
  `logistics_provider` `carrier_loggi`, hoàn **14,10 BRL** (freight) cho `order_id`, hành động
  `COMPENSATE_FREIGHT`. `data_conflicts` ghi `{field: delivered_at, sources: [order, shipment],
  selected_source: shipment, resolution_code: CARRIER_TRACKING_AUTHORITATIVE}`.
- **Confidence 0,8** (thấp hơn mức 0,9 của case không xung đột), vì kết luận dựa trên việc chọn
  một trong hai nguồn lệch nhau. Ở case này cả hai nguồn đều cho kết luận "trễ", nên xung đột
  không đổi `primary_issue`; nó chỉ đổi số ngày trễ (21 so với 22).

### 3.3 Một case không chắc: `L3A_MOCK_005`

- **Lời khách:** "Order 68664ce4...: item out of stock and I was charged anyway."
- **Luồng và evidence:**
  - `get_order` (`ev_MOCK_xHRoGTklifbQEwns8BfwZtV2NxpPV0QG`): `order_status = unavailable`.
  - `get_refunds`: rỗng. Refund-agent đã xem nhưng không trích dẫn, vì không dùng để kết luận.
  - `get_order_items` (`ev_MOCK_wXZ9rapHmeGna8xvwh14G70p3cY1eFCe`): `items: []`.
  - `get_payments` (`ev_MOCK_Cqk1KHAwf0TxgGb0BeUPTqzLcwPGWzdI`): 1 capture 245,66 BRL
    (`pay_295ddeba14b33f22`).
  - `get_policy("refund")` (`ev_MOCK_GwDS9fh1FlpAy4cHVGmUBIl03iGFOjA8`): hoàn toàn bộ số đã
    capture, `refund_line_entity = order_id`.
- **Kết luận:** `unavailable_order_paid`, `action_required`, confidence 0,9, hoàn 245,66 BRL cho
  `order_id`, `responsible_parties` = `platform`.
- **Phần không chắc:** `primary_issue` và số tiền đều có policy làm căn cứ, nhưng **bên chịu
  trách nhiệm** thì không. Policy `refund` không nói ai chịu lỗi khi hàng hết. Về nghiệp vụ, hết
  hàng thường là lỗi `seller`, nhưng `items: []` nên không có `seller_id`; gọi `get_seller` với id
  đoán thì vi phạm quy tắc. Mình chọn `platform` (bên nhận tiền và phải hoàn). Lựa chọn này áp
  cho cả 9 case `unavailable_order_paid` và 10 case `canceled_order_paid`, nên nếu sai thì sai
  hàng loạt ở phần "đúng nghiệp vụ" và "nhất quán". Tương tự, mình gán `payment_provider` cho
  `payment_mismatch`, và dòng hoàn tiền thu thừa dùng entity `order_id` thay vì
  `payment_reference`: đây cũng là suy luận, không có trong policy.
- **Sẽ sửa thế nào:** hỏi coach hoặc đọc điểm thành phần của lần nộp đầu. Nếu đáp án là `seller`,
  đổi thành `{"party_type": "seller", "party_id": null}` (không bịa id) và hạ confidence của case
  này xuống khoảng 0,7 để phản ánh việc trách nhiệm không được policy xác nhận.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Mỗi case chứa đúng **một** tình huống sạch (100 output chia khoảng 9 case cho mỗi loại trong 11 `primary_issue`), và mọi case chỉ có 1 đơn. Luật "điều kiện đầu tiên khớp thì thắng" của coordinator chạy được nhờ vậy, nhưng chưa được thử với đơn có nhiều vấn đề cùng lúc (ví dụ vừa trễ vừa thu thừa) hay hoàn tiền một phần. Nhánh `refund_pending` quá hạn SLA không có case nào để kiểm, nên độ đúng của nhánh đó chưa được đo. |
| Lời khiếu nại sinh từ mẫu câu | 100 lời khách chỉ thuộc khoảng 12 mẫu câu tiếng Anh, nên `classify_claim` (3 regex) định tuyến đúng cả 100 case. Với tin nhắn thật (tiếng Bồ Đào Nha, viết tắt, nhiều ý), regex sẽ định tuyến sai: một khiếu nại giao hàng không chứa "late", "arrived" hay "never received" sẽ rơi vào payment-agent và có thể ra `unsupported_claim` sai. Kết luận "định tuyến đúng 100 %" chỉ đúng trên bộ mẫu này. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 được tiêm **độc lập** cho từng lời gọi, độ trễ gần 0. Vì vậy công thức p³ dự đoán đúng `failures` = 3 ở `fault=0.2`. Sự cố thật thường **tương quan** (server sập 1 phút liên tục): khi đó cả 3 lần thử, với tổng thời gian chờ khoảng 1,5 s, đều rơi vào lúc sập, và mọi case trong khoảng đó bị hạ cấp, không chỉ 3 %. Con số "retry che 96,3 % lỗi ở `fault=0.2`" không áp dụng được cho sự cố kéo dài. |
| Chấm bằng scorer so với đáp án có sẵn | Scorer so với đáp án của người ra đề, không phải với việc khách có hài lòng không. Các lựa chọn policy không quy định (bên chịu trách nhiệm `platform`, mã hành động như `COMPENSATE_FREIGHT`) chỉ "đúng" nếu trùng đáp án. Confidence 0,9 / 0,8 / 0,25 là mức đặt tay, chưa được hiệu chỉnh theo tỉ lệ đúng thật, nên điểm `calibration` phụ thuộc vào việc phân loại có đúng không. |

## 5. Ghi nhận hỗ trợ

- **AI:** Claude Code (model Claude Opus 5.5) trong VS Code, dùng cho:
  - đọc và tóm tắt tài liệu của repo;
  - viết script thăm dò dữ liệu qua MCP (không nằm trong bài nộp);
  - viết `src/student_agent/workflow.py` theo 2 phần (khung, order-agent và verifier trước;
    payment, refund, shipment, policy agent sau), kèm giải thích từng hàm;
  - tính dự đoán ở mục 0;
  - phân tích audit để tìm 3 lời gọi thất bại ở `fault=0.2`;
  - soạn báo cáo này và `ARCHITECTURE.md`.

  Mình đã chạy mọi lệnh, đọc lại code và kiểm số liệu với `results/runs.csv`.
- **Tài liệu:** `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
  `RUBRIC.md`, `RULES.md`, `contracts/schemas/l3a-output-v2.schema.json`; nội dung 5 policy lấy
  qua `get_policy`.
- **Người đã trao đổi:** không có.

## 6. Bonus (nếu làm)

### MCP Apps: màn hình duyệt case `case-review`

Code ở [`advanced/`](../../advanced/README.md):
- server [`advanced/case_review/server.py`](../../advanced/case_review/server.py);
- UI [`advanced/case_review/review.html`](../../advanced/case_review/review.html);
- test [`advanced/tests/test_case_review.py`](../../advanced/tests/test_case_review.py).

Server dùng extension `mcp.server.apps.Apps` của gói `mcp` 2.3.0, **chỉ đọc** `outputs/` và
`traces/trace.jsonl`, và chỉ ghi `review/flags.jsonl`.

| Tiêu chí của đề | Cách đáp ứng | Bằng chứng |
|---|---|---|
| `review_case` có `_meta.ui.resourceUri`; `flag_case` có `visibility=["app"]` | `@apps.tool(resource_uri=..., visibility=["app"])` | `test_list_tools_declares_ui_metadata` |
| `read_resource("ui://case-review/review.html")` trả HTML, MIME đúng | `apps.add_html_resource`, MIME `text/html;profile=mcp-app`; HTML tự chứa, không CDN, chỉ `textContent` | `test_read_resource_returns_self_contained_html` |
| Phát hiện ref không có `tool_result_consumed` | `CaseStore.review` dựng map ref → actor từ trace **của đúng case**; ref thiếu actor vào `unlinked_refs` và hiện "không liên kết" | `test_review_case_detects_unlinked_evidence` (ref consumed ở case khác vẫn tính là không liên kết) |
| `case_id` như `../secrets` bị từ chối | `CASE_ID_PATTERN` trước khi chạm file, cộng kiểm đường dẫn đã resolve nằm trong `outputs/` | `test_case_id_traversal_is_rejected` (5 biến thể) |
| `flag_case` idempotent | Khoá `(case_id, reason_code)`; lần 2 trả `already_flagged=true`, không ghi thêm | `test_flag_case_is_idempotent` (3 lần gọi, 2 dòng); demo: bấm 2 lần, `flags.jsonl` có đúng 1 dòng |
| Test client in-process | `async with Client(build_server(root)) as client` | 11 test, `pytest advanced/tests -q`: **11 passed** |
| Demo trong host hỗ trợ MCP Apps | ext-apps `examples/basic-host` (cổng 8080) nối tới server qua Streamable HTTP (`--http --port 3001 --cors http://localhost:8080`) | ảnh bên dưới |

**Demo** (host `basic-host`, dữ liệu là lần chạy `final`):
- duyệt 3 case: 021 có xung đột nguồn, 007 là `insufficient_evidence`, 005 là case "không
  chắc" ở mục 3.3. Case 021 gọi từ host; 007 và 005 mở bằng nút "Mở case khác", tức UI tự gọi
  `tools/call` `review_case`;
- đánh dấu 1 case: 021 với `DATA_CONFLICT_CHECK`.

Mọi `evidence_ref` của 3 case đều có agent đã dùng (không có ref "không liên kết"), khớp với
việc `CaseContext.fetch` emit `tool_result_consumed` cho mỗi evidence nhận được.

![Case 021: kết luận, hoàn tiền, xung đột nguồn, evidence và agent đã dùng](../../advanced/screenshots/01-review-021-data-conflict.jpg)

![Case 007: insufficient_evidence, 1 ref found=false do order-agent dùng](../../advanced/screenshots/02-review-007-insufficient-evidence.jpg)

![Case 005: unavailable_order_paid, 245,66 BRL, bên chịu trách nhiệm platform](../../advanced/screenshots/03-review-005-unavailable.jpg)

![Timeline trace của case 005: coordinator → order/refund/payment/policy agent](../../advanced/screenshots/04-timeline-005.jpg)

![Đánh dấu case 021 với DATA_CONFLICT_CHECK](../../advanced/screenshots/05-flag-021.jpg)

![Bấm lần 2: "Đã có cờ này từ trước (idempotent)"](../../advanced/screenshots/06-flag-021-idempotent.png)

Lỗi phát hiện khi demo và đã sửa: khi chuyển từ case dài (021) sang case ngắn (007), khung
iframe không co lại. Nguyên nhân là UI báo `size-changed` bằng `documentElement.scrollHeight`,
giá trị này không nhỏ hơn chiều cao iframe hiện tại. Đã đổi sang đo `<main>`. Ảnh 02–04 chụp
trước khi sửa, nhưng phần nội dung trong ảnh không bị ảnh hưởng.

### AG-UI: timeline điều tra và chat theo thời gian thực

Code ở [`advanced/agui/`](../../advanced/README.md#bài-2--ag-ui-timeline-điều-tra-và-chat-theo-thời-gian-thực):
- `observing.py`: `ObservingGateway`, `ObservingTrace`;
- `agent.py`: `CaseAgent`, chat bằng luật;
- `app.py`: Starlette, `POST /agent` trả SSE;
- `index.html`: hai khung, tự parse SSE và tự áp JSON Patch.

App chạy **chính `solve_case`** của bài chính qua hai lớp bọc quan sát, không sửa
`workflow.py`. Test ở [`advanced/tests/test_agui.py`](../../advanced/tests/test_agui.py):
**7 passed**. Test chạy `solve_case` thật trên nguồn evidence giả trong bộ nhớ (ref `ev_TEST_`),
không cần mock server.

| Tiêu chí của đề | Bằng chứng |
|---|---|
| Một lần điều tra tuân thủ toàn bộ quy tắc thứ tự: `RUN_STARTED` đầu; đúng một `RUN_FINISHED`/`RUN_ERROR` ở cuối; `TEXT_MESSAGE` START → CONTENT+ → END cùng `messageId`; mỗi `toolCallId` đủ START, ARGS, END, RESULT; `STEP_*` khớp `stepName` | `test_investigation_follows_event_order_rules` (hàm `assert_order_rules` kiểm mọi quy tắc, dùng lại cho mọi test) |
| Áp `STATE_SNAPSHOT` + mọi `STATE_DELTA` → `status="done"`, đúng `output.case_id`, timeline đủ 5 loại event bắt buộc | `test_snapshot_plus_deltas_rebuild_final_state` |
| Câu hỏi tiếp theo trong cùng `threadId` được trả lời từ output vừa có | `test_follow_up_question_answered_from_output`: hoàn tiền, trách nhiệm, bằng chứng; thread khác thì không thấy output |
| Solver ném lỗi thì stream kết thúc bằng `RUN_ERROR` | `test_solver_error_ends_with_run_error` (`NotImplementedError`), `test_unknown_case_is_run_error_not_hang` |
| Demo `--fault-rate 0.05`: UI thấy tool call bị retry mà vẫn hoàn tất | `test_transient_failure_is_retried_and_visible`; ảnh 07 |
| Endpoint HTTP trả `text/event-stream`, input sai trả 422 | `test_http_endpoint_streams_sse` |

**Demo** (mock server riêng ở cổng 8011 với `--fault-rate 0.05`, audit ghi ra file riêng
`audit-agui-demo.jsonl` để không đụng audit chấm bài; trace demo ghi ra
`traces/agui-trace.jsonl`):
- Điều tra `L3A_MOCK_021`: 5 lời gọi MCP. `get_shipment` gặp 1 lỗi 503 (audit demo: 11 dòng, 1
  dòng `error`), gateway retry 1 lần rồi thành công. UI hiện "ok · retry 1", và lần điều tra vẫn
  hoàn tất với cùng kết luận như lần `final`: `late_delivery_logistics`, hoàn 14,10 BRL,
  confidence 0,8.
- Chat hỏi tiếp 4 câu trong cùng `threadId`. Mọi câu trả lời lấy từ output (14,10 BRL cho
  `order_id`; `logistics_provider` `carrier_loggi`; xung đột `delivered_at` → chọn shipment;
  5 `evidence_ref`). Không dùng LLM.
- Nhập case không tồn tại `L3A_MOCK_999`: stream kết thúc bằng
  `RUN_ERROR: ValueError: unknown case L3A_MOCK_999`.

![AG-UI: timeline điều tra L3A_MOCK_021, get_shipment ok sau 1 retry ở fault-rate 0.05](../../advanced/screenshots/07-agui-timeline-retry.jpg)

![AG-UI: chat trả lời từ output trong cùng threadId](../../advanced/screenshots/08-agui-chat.jpg)

![AG-UI: case không tồn tại kết thúc bằng RUN_ERROR](../../advanced/screenshots/09-agui-run-error.jpg)

Hỗ trợ: cả hai bài bonus được viết cùng Claude Code (như mục 5). Ảnh demo được chụp bằng
extension Claude trên trình duyệt Edge.
