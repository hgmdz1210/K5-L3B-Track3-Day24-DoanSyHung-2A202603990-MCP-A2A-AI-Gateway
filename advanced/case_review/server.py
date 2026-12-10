"""MCP server `case-review`: người vận hành duyệt kết quả agent trước khi hoàn tiền.

Chỉ ĐỌC `outputs/` và `traces/trace.jsonl`; không gọi Evidence Gateway, không tạo hay sửa
evidence_ref. Ghi duy nhất vào `review/flags.jsonl` (đánh dấu case cần xem lại).

Tool:
- review_case(case_id)          -> gắn UI ui://case-review/review.html (MCP Apps)
- flag_case(case_id, reason)    -> chỉ UI gọi được (_meta.ui.visibility = ["app"]), idempotent
- list_cases(), list_flagged()  -> cho model

Chạy:
    python -m advanced.case_review.server                     # stdio (Claude Desktop, ...)
    python -m advanced.case_review.server --http --port 8002  # http://127.0.0.1:8002/mcp
"""

from __future__ import annotations

import argparse
import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

REVIEW_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
HTML_PATH = Path(__file__).with_name("review.html")
UNLINKED = "không liên kết"


class CaseStore:
    """Đọc output/trace của bài nộp và ghi cờ duyệt. Mọi đường dẫn đi qua _case_path."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.outputs = self.root / "outputs"
        self.trace_path = self.root / "traces" / "trace.jsonl"
        self.flags_path = self.root / "review" / "flags.jsonl"
        self._lock = threading.Lock()

    # --- kiểm tra đầu vào ---------------------------------------------------------
    @staticmethod
    def check_case_id(case_id: str) -> str:
        if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
            raise ToolError(f"invalid case_id {case_id!r}: must match {CASE_ID_PATTERN.pattern}")
        return case_id

    @staticmethod
    def check_reason_code(reason_code: str) -> str:
        if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
            raise ToolError(
                f"invalid reason_code {reason_code!r}: must match {REASON_CODE_PATTERN.pattern}"
            )
        return reason_code

    def _case_path(self, case_id: str) -> Path:
        self.check_case_id(case_id)  # chặn path traversal trước khi chạm file
        path = (self.outputs / f"{case_id}.json").resolve()
        if path.parent != self.outputs.resolve():  # phòng thủ lớp 2
            raise ToolError("case path escapes outputs/")
        if not path.is_file():
            raise ToolError(f"no output for {case_id}: run `day24 run` first")
        return path

    # --- đọc ----------------------------------------------------------------------
    def case_ids(self) -> list[str]:
        if not self.outputs.is_dir():
            return []
        return sorted(p.stem for p in self.outputs.glob("*.json")
                      if CASE_ID_PATTERN.fullmatch(p.stem))

    def output(self, case_id: str) -> dict[str, Any]:
        return json.loads(self._case_path(case_id).read_text(encoding="utf-8"))

    def trace(self, case_id: str) -> list[dict[str, Any]]:
        if not self.trace_path.is_file():
            return []
        events = []
        with self.trace_path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    event = json.loads(line)
                    if event.get("case_id") == case_id:
                        events.append(event)
        return events

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        with self.flags_path.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    # --- ghi ----------------------------------------------------------------------
    def flag(self, case_id: str, reason_code: str) -> tuple[dict[str, Any], bool]:
        """Idempotent: cùng (case_id, reason_code) chỉ ghi một dòng. Trả (bản ghi, đã_có_sẵn)."""
        self._case_path(case_id)
        self.check_reason_code(reason_code)
        with self._lock:
            for existing in self.flags():
                if (existing["case_id"], existing["reason_code"]) == (case_id, reason_code):
                    return existing, True
            record = {"case_id": case_id, "reason_code": reason_code,
                      "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z")}
            self.flags_path.parent.mkdir(parents=True, exist_ok=True)
            with self.flags_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            return record, False

    # --- dựng dữ liệu duyệt -------------------------------------------------------
    def review(self, case_id: str) -> dict[str, Any]:
        output = self.output(case_id)
        events = self.trace(case_id)
        consumers: dict[str, list[str]] = {}
        for event in events:
            if event.get("event_type") == "tool_result_consumed":
                for ref in event.get("evidence_refs") or []:
                    actors = consumers.setdefault(ref, [])
                    if event["actor"] not in actors:
                        actors.append(event["actor"])
        evidence = [{"evidence_ref": ref, "consumed_by": consumers.get(ref, []),
                     "linked": ref in consumers}
                    for ref in output.get("evidence_refs", [])]
        money = output["financial_resolution"]
        return {
            "case_id": case_id,
            "assessment": output["assessment"],
            "recommended_refund_brl": money["recommended_refund_brl"],
            "refund_lines": money["refund_lines"],
            "responsible_parties": output["root_cause_analysis"]["responsible_parties"],
            "data_conflicts": output["data_conflicts"],
            "resolution_actions": output["resolution_actions"],
            "timeline": [{"occurred_at": e.get("occurred_at"), "actor": e.get("actor"),
                          "event_type": e.get("event_type"), "target": e.get("target"),
                          "decision_code": e.get("decision_code"),
                          "tool_name": e.get("tool_name")} for e in events],
            "evidence": evidence,
            "unlinked_refs": [item["evidence_ref"] for item in evidence if not item["linked"]],
            "flags": [f for f in self.flags() if f["case_id"] == case_id],
        }


def summary_text(review: dict[str, Any]) -> str:
    """Bản text cho host không hỗ trợ MCP Apps."""
    a = review["assessment"]
    lines = [
        f"{review['case_id']}: {a['primary_issue']} ({a['case_status']}, "
        f"confidence {a['confidence']})",
        f"Refund: {review['recommended_refund_brl']} BRL in {len(review['refund_lines'])} line(s)",
        "Responsible: " + (", ".join(f"{p['party_type']}:{p['party_id']}"
                                     for p in review["responsible_parties"]) or "none"),
        f"Data conflicts: {len(review['data_conflicts'])}",
        f"Trace events: {len(review['timeline'])}",
    ]
    for item in review["evidence"]:
        who = ", ".join(item["consumed_by"]) or UNLINKED
        lines.append(f"  {item['evidence_ref']} <- {who}")
    if review["unlinked_refs"]:
        lines.append(f"WARNING: {len(review['unlinked_refs'])} cited ref(s) without "
                     "tool_result_consumed")
    return "\n".join(lines)


def build_server(root: Path | None = None) -> MCPServer:
    store = CaseStore(root or Path.cwd())
    apps = Apps()

    @apps.tool(resource_uri=REVIEW_URI, name="review_case",
               description="Review one investigated case: assessment, refund lines, responsible "
               "parties, data conflicts, trace timeline and which agent consumed each evidence "
               "ref. Read-only.")
    def review_case(case_id: str) -> CallToolResult:
        review = store.review(case_id)
        return CallToolResult(content=[TextContent(type="text", text=summary_text(review))],
                              structured_content=review)

    @apps.tool(resource_uri=REVIEW_URI, visibility=["app"], name="flag_case",
               description="Flag a case for human re-review (UI only). Idempotent per "
               "(case_id, reason_code). Writes review/flags.jsonl, never outputs/.")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        record, existed = store.flag(case_id, reason_code)
        text = (f"{case_id} already flagged {reason_code}" if existed
                else f"{case_id} flagged {reason_code}")
        return CallToolResult(content=[TextContent(type="text", text=text)],
                              structured_content={**record, "already_flagged": existed})

    apps.add_html_resource(REVIEW_URI, HTML_PATH.read_text(encoding="utf-8"),
                           name="case-review", title="Case review",
                           description="Operator review screen for one case")

    server = MCPServer(
        "case-review",
        instructions="Read-only review of the Day 24 agent outputs. Use list_cases, then "
        "review_case(case_id) to show the review screen.",
        extensions=[apps],
    )

    @server.tool(description="List case IDs that have an output.")
    def list_cases() -> CallToolResult:
        ids = store.case_ids()
        return CallToolResult(content=[TextContent(type="text", text=", ".join(ids) or "none")],
                              structured_content={"case_ids": ids, "count": len(ids)})

    @server.tool(description="List cases flagged for re-review.")
    def list_flagged() -> CallToolResult:
        flags = store.flags()
        text = "\n".join(f"{f['case_id']} {f['reason_code']} {f['flagged_at']}"
                         for f in flags) or "no flags"
        return CallToolResult(content=[TextContent(type="text", text=text)],
                              structured_content={"flags": flags, "count": len(flags)})

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="case-review MCP Apps server")
    parser.add_argument("--root", default=".", help="repo root containing outputs/ and traces/")
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP, not stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8002)
    parser.add_argument("--cors", action="append", default=[], metavar="ORIGIN",
                        help="allow a browser host origin, e.g. http://localhost:8080")
    args = parser.parse_args()
    server = build_server(Path(args.root))
    if not args.http:
        server.run("stdio")
        return
    import uvicorn

    app = server.streamable_http_app(host=args.host)
    if args.cors:  # host chạy MCP client trong trình duyệt (vd. ext-apps basic-host)
        from starlette.middleware.cors import CORSMiddleware

        app = CORSMiddleware(app, allow_origins=args.cors, allow_methods=["*"],
                             allow_headers=["*"], expose_headers=["mcp-session-id"])
    print(f"case-review: http://{args.host}:{args.port}/mcp  cors={args.cors or 'off'}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
