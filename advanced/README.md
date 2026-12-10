# Bài nâng cao · MCP Apps: màn hình duyệt case (`case-review`)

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
pytest advanced/tests -q          # 11 test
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
