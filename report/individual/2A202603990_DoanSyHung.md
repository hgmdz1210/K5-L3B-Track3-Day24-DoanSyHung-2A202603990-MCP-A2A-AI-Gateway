# Báo cáo Day 24 · Track 3 · Doan Sy Hung · 2A202603990

Fork: https://github.com/hgmdz1210/K5-L3B-Track3-Day24-DoanSyHung-2A202603990-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: commit có message `Du doan thi nghiem` (mã hash bổ sung sau khi commit).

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
