# Bài nâng cao (bonus)

| Bài | Thư mục | Test |
|---|---|---|
| 1 · MCP Apps: màn hình duyệt case | [case_review/](case_review/) | [tests/test_case_review.py](tests/test_case_review.py) (11) |
| 2 · AG-UI: timeline điều tra + chat | [agui/](agui/) | [tests/test_agui.py](tests/test_agui.py) (7) |

```powershell
pytest advanced/tests -q          # 18 test, không cần mock server
```

---

## Bài 1 · MCP Apps: màn hình duyệt case (`case-review`)

Đề: [docs/advanced/01-mcp-apps.md](../docs/advanced/01-mcp-apps.md).

MCP server `case-review` (tách khỏi Evidence Gateway) để người vận hành duyệt kết quả của agent
trước khi hoàn tiền. Server **chỉ đọc** `outputs/` và `traces/trace.jsonl`, không gọi Evidence
Gateway, không tạo hay sửa `evidence_ref`; chỉ ghi `review/flags.jsonl`.

| Thành phần | File |
|---|---|
| Server (MCP Apps, `mcp.server.apps.Apps`) | [case_review/server.py](case_review/server.py) |
| UI `ui://case-review/review.html` (HTML/JS thuần, không CDN) | [case_review/review.html](case_review/review.html) |
| Test client in-process (`from mcp import Client`) | [tests/test_case_review.py](tests/test_case_review.py) |

## Tool

| Tool | Ai thấy | Việc |
|---|---|---|
| `review_case(case_id)` | model + UI; `_meta.ui.resourceUri = ui://case-review/review.html` | `structuredContent`: assessment, refund + `refund_lines`, `responsible_parties`, `data_conflicts`, `resolution_actions`, timeline trace, mỗi `evidence_ref` kèm agent đã `tool_result_consumed` nó (hoặc "không liên kết"), `unlinked_refs`, cờ đã có. `content` text cho host không hỗ trợ Apps |
| `flag_case(case_id, reason_code)` | chỉ UI (`_meta.ui.visibility = ["app"]`) | Ghi `review/flags.jsonl`, idempotent theo `(case_id, reason_code)` |
| `list_cases()`, `list_flagged()` | model | Liệt kê case có output, case đã đánh dấu |

An toàn:
- `case_id` kiểm bằng `CASE_ID_PATTERN` (`student_agent/cases.py`) trước khi đọc file, cộng thêm
  kiểm đường dẫn đã resolve phải nằm trong `outputs/` → `../secrets` bị từ chối;
- `reason_code` phải khớp `^[A-Z][A-Z0-9_]{2,79}$`;
- UI chỉ nhận message có `event.source === window.parent`, render bằng `textContent`;
- không đưa `.env`, key, prompt hay chain-of-thought vào UI (server không đọc `.env`).

## Chạy test

Từ gốc repo, trong `.venv`:

```powershell
pytest advanced/tests/test_case_review.py -q   # 11 test
```

## Chạy server

```powershell
python -m advanced.case_review.server                       # stdio
python -m advanced.case_review.server --http --port 3001 --cors http://localhost:8080
                                                            # http://127.0.0.1:3001/mcp
```

Cần có `outputs/` và `traces/trace.jsonl` của một lần `day24 run`.

## Demo trong host hỗ trợ MCP Apps (ext-apps `basic-host`)

Cần Node.js 20+ và [Bun](https://bun.sh) (bước `serve` của basic-host chạy bằng `bun`).

```powershell
# Terminal 1: server case-review cho host trên trình duyệt
python -m advanced.case_review.server --http --port 3001 --cors http://localhost:8080

# Terminal 2: host mẫu của đặc tả MCP Apps (clone ngoài repo này)
git clone https://github.com/modelcontextprotocol/ext-apps.git
cd ext-apps
npm install
$env:SERVERS='["http://localhost:3001/mcp"]'
npm start                         # mở http://localhost:8080
```

Trong host: chọn server, gọi `review_case` với `L3A_MOCK_007`, `L3A_MOCK_021`, `L3A_MOCK_005`
(hoặc nút "Mở case khác" trong UI), rồi bấm "Đánh dấu cần xem lại" cho một case. Ảnh chụp ở
[screenshots/](screenshots/).

## Câu hỏi thảo luận

1. **Vì sao tách server duyệt khỏi Evidence Gateway?** Hai server có quyền khác nhau: gateway
   cấp evidence và ghi audit (nguồn provenance), server duyệt chỉ đọc kết quả đã có và ghi cờ.
   Tách ra thì giao diện duyệt không thể sinh `evidence_ref` mới, không làm bẩn audit, và lỗi
   của UI không ảnh hưởng tới lần chạy agent.
2. **Khi nào để con người duyệt trước khi hoàn tiền?** Khi `confidence` < 0,85 (vd. case có
   `data_conflicts`, confidence 0,8), khi số tiền lớn (vd. `L3A_MOCK_010` hoàn 1 528,99 BRL), khi
   `case_status = needs_investigation`, hoặc khi `review_case` báo `unlinked_refs` khác rỗng.
3. **Dữ liệu nào không được đi qua `postMessage`?** Khoá API (`MCP_API_KEY`, `ANTHROPIC_API_KEY`),
   nội dung `.env`, prompt hay chain-of-thought của LLM, toàn bộ dữ liệu cá nhân khách hàng không
   cần cho việc duyệt; chỉ gửi kết luận, số tiền, mã quyết định và `evidence_ref`.

---

## Bài 2 · AG-UI: timeline điều tra và chat theo thời gian thực

Đề: [docs/advanced/02-ag-ui.md](../docs/advanced/02-ag-ui.md).

Web app hai khung chạy **chính `solve_case` của bài** (không sửa nó) và stream tiến trình qua
AG-UI (SSE, SDK `ag-ui-protocol` 1.0: `ag_ui.core`, `ag_ui.encoder.EventEncoder`).

| File | Việc |
|---|---|
| [agui/observing.py](agui/observing.py) | `ObservingGateway` (cùng `call`/`try_call` với `ResilientGateway`) và `ObservingTrace` (cùng `emit` với `TraceWriter`) đẩy sự kiện vào hàng đợi |
| [agui/agent.py](agui/agent.py) | `CaseAgent.run(RunAgentInput)`: điều tra (khi có `case_id`) hoặc trả lời chat từ output đã lưu theo `threadId` |
| [agui/app.py](agui/app.py) | Starlette: `POST /agent` (SSE), `GET /` (UI), `GET /cases`; lifespan nối Evidence Gateway theo `.env` |
| [agui/index.html](agui/index.html) | Hai khung timeline + chat; tự parse SSE từ `fetch` (`ReadableStream`) và tự áp JSON Patch; chỉ `textContent` |
| [agui/patch.py](agui/patch.py) | JSON Patch tối thiểu (add/replace/remove) cho test tái dựng state |

Ánh xạ sự kiện:

| Nguồn | Sự kiện AG-UI |
|---|---|
| mỗi lời gọi MCP | `TOOL_CALL_START` → `TOOL_CALL_ARGS` → `TOOL_CALL_END` → `TOOL_CALL_RESULT` (chỉ `{tool, ok, evidence_ref, domain, found, retries}`, không gửi `data`) + `STATE_DELTA add /tool_calls/-` |
| `task_assigned` / `handoff` | `STEP_STARTED` / `STEP_FINISHED` (`stepName` = `agent:DECISION_CODE`, khớp cặp) |
| mỗi trace event | `STATE_DELTA add /timeline/-` |
| output cuối | `STATE_DELTA replace /output`, `replace /status = done`, `add /retries`, rồi `TEXT_MESSAGE_START/CONTENT/END` tóm tắt |
| lỗi (kể cả `NotImplementedError`, case không tồn tại) | `RUN_ERROR`, không gửi gì thêm |

Trace của demo ghi ra `traces/agui-trace.jsonl`, không trộn vào `traces/trace.jsonl` của bài
nộp. Retry hiển thị được: `ObservingGateway` lấy hiệu `ResilientGateway.stats.retries` trước/sau
mỗi lời gọi và đưa vào `TOOL_CALL_RESULT`.

### Chạy demo với lỗi tiêm 5 %

```powershell
# Terminal 1: mock server riêng cho demo (audit ra file riêng, không đụng audit chấm bài)
day24 mock-server --port 8011 --fault-rate 0.05 --audit mock-data/audit-agui-demo.jsonl

# Terminal 2: app AG-UI trỏ vào mock server đó
$env:MCP_ENDPOINT = "http://127.0.0.1:8011/mcp"
python -m advanced.agui.app --port 8090        # mở http://127.0.0.1:8090
```

Nhập `L3A_MOCK_021`, bấm "Điều tra", rồi hỏi "Hoàn bao nhiêu?", "Ai chịu trách nhiệm?", "Có xung
đột nguồn dữ liệu không?", "Bằng chứng nào?". Ảnh: `screenshots/07-…`, `08-…`, `09-…`.

### Câu hỏi thảo luận

1. **Vì sao `TOOL_CALL_RESULT` chỉ mang tóm tắt?** Frontend chỉ cần biết lời gọi xong chưa, ref
   nào, có retry không. `data` chứa dữ liệu khách (customer_id, giá, địa chỉ seller…) không cần cho
   UI, làm stream nặng và mở rộng phạm vi lộ dữ liệu; ai cần chi tiết thì tra audit bằng ref.
2. **`STATE_SNAPSHOT` so với `STATE_DELTA`?** Snapshot khi bắt đầu một lần điều tra (state mới
   hoàn toàn) và khi client mới kết nối lại / nghi lệch state; delta cho từng thay đổi nhỏ trong
   lúc chạy (thêm một dòng timeline, một tool call). Delta áp sai một lần là lệch mãi, nên mỗi run
   mở đầu bằng snapshot.
3. **Người dùng đóng tab giữa chừng?** Starlette huỷ generator SSE; khối `finally` trong
   `CaseAgent._investigate` gọi `task.cancel()` nên lần điều tra dừng, không tốn thêm lời gọi
   MCP. Trace đã ghi vẫn còn (không có `case_finalized`), đủ để biết run bị bỏ dở.
