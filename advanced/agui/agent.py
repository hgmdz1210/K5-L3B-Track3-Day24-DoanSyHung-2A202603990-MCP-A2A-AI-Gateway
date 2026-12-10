"""AG-UI agent: chạy solve_case của bài chính và stream tiến trình; chat trả lời từ output.

Một request = một RunAgentInput:
- tin nhắn cuối là một case_id (hoặc forwardedProps.case_id) -> điều tra;
- ngược lại -> câu hỏi tiếp theo, trả lời chỉ từ output đã lưu theo threadId (không LLM).

Thứ tự sự kiện bảo đảm: RUN_STARTED đầu tiên; kết thúc bằng đúng một trong RUN_FINISHED hoặc
RUN_ERROR; sau RUN_ERROR không gửi gì thêm.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)

from student_agent.cases import CASE_ID_PATTERN
from student_agent.resilience import ResilientGateway
from student_agent.trace import TraceWriter

from .observing import EventSink, ObservingGateway, ObservingTrace

Solver = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]
CaseLoader = Callable[[str], dict[str, Any]]

_CHUNK = 60  # TEXT_MESSAGE_CONTENT gửi theo từng đoạn ngắn


class CaseAgent:
    def __init__(self, *, solver: Solver, gateway: ResilientGateway, trace: TraceWriter,
                 load_case: CaseLoader) -> None:
        self._solver = solver
        self._gateway = gateway
        self._trace = trace
        self._load_case = load_case
        self._lock = asyncio.Lock()  # một lần điều tra một lúc: thống kê retry không lẫn nhau
        self.outputs: dict[str, dict[str, Any]] = {}  # threadId -> output mới nhất

    # ---------------------------------------------------------------- entry point
    async def run(self, run_input: RunAgentInput) -> AsyncIterator[BaseEvent]:
        thread_id, run_id = run_input.thread_id, run_input.run_id
        yield RunStartedEvent(thread_id=thread_id, run_id=run_id)
        case_id = self._requested_case(run_input)
        try:
            if case_id:
                async for event in self._investigate(thread_id, case_id):
                    yield event
            else:
                for event in self._answer(thread_id, _last_user_text(run_input)):
                    yield event
        except Exception as exc:  # mọi lỗi -> RUN_ERROR rõ ràng, không treo stream
            yield RunErrorEvent(message=f"{type(exc).__name__}: {exc}" if str(exc)
                                else type(exc).__name__, code=type(exc).__name__)
            return
        yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)

    # ---------------------------------------------------------------- investigation
    async def _investigate(self, thread_id: str, case_id: str) -> AsyncIterator[BaseEvent]:
        case = self._load_case(case_id)
        yield StateSnapshotEvent(snapshot={"status": "running", "case_id": case_id,
                                           "timeline": [], "tool_calls": [], "output": None})
        async with self._lock:
            sink = EventSink()
            gateway = ObservingGateway(self._gateway, sink)
            trace = ObservingTrace(self._trace, sink)
            retries_before = self._gateway.stats.retries

            async def work() -> dict[str, Any]:
                trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
                try:
                    return await self._solver(case, gateway, trace)
                finally:
                    gateway.forget_case(case_id)
                    sink.queue.put_nowait(None)  # báo generator: hết sự kiện

            task = asyncio.create_task(work())
            try:
                while True:  # chuyển tiếp sự kiện ngay khi solve_case phát ra
                    event = await sink.queue.get()
                    if event is None:
                        break
                    yield event
                output = await task  # lỗi của solver (kể cả NotImplementedError) nổi lên đây
            finally:
                if not task.done():  # client đóng tab giữa chừng: huỷ lần điều tra
                    task.cancel()
            trace.close_open_steps()
            trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
            while not sink.queue.empty():
                event = sink.queue.get_nowait()
                if event is not None:
                    yield event
            retries = self._gateway.stats.retries - retries_before

        self.outputs[thread_id] = output
        yield StateDeltaEvent(delta=[
            {"op": "replace", "path": "/output", "value": output},
            {"op": "replace", "path": "/status", "value": "done"},
            {"op": "add", "path": "/retries", "value": retries},
        ])
        for event in _text(summarize(output, retries)):
            yield event

    # ---------------------------------------------------------------- chat
    def _answer(self, thread_id: str, question: str) -> list[BaseEvent]:
        output = self.outputs.get(thread_id)
        if output is None:
            text = ("Chưa có kết quả điều tra trong cuộc trò chuyện này. Hãy nhập một case_id, "
                    "ví dụ L3A_MOCK_021, để điều tra trước.")
        else:
            text = answer_from_output(question, output)
        return _text(text)

    def _requested_case(self, run_input: RunAgentInput) -> str | None:
        """forwardedProps.case_id, hoặc tin nhắn cuối chỉ gồm một case_id (có dấu `_`, để câu
        hỏi ngắn như "why" không bị hiểu nhầm là case)."""
        props = run_input.forwarded_props if isinstance(run_input.forwarded_props, dict) else {}
        if props.get("case_id"):
            candidate = str(props["case_id"]).strip().upper()
        else:
            candidate = _last_user_text(run_input).strip().upper()
            if "_" not in candidate:
                return None
        return candidate if CASE_ID_PATTERN.fullmatch(candidate) else None


# -------------------------------------------------------------------- helpers
def _last_user_text(run_input: RunAgentInput) -> str:
    for message in reversed(run_input.messages):
        if message.role == "user":
            content = message.content
            if isinstance(content, str):
                return content
            return " ".join(getattr(part, "text", "") for part in content or [])
    return ""


def _text(text: str) -> list[BaseEvent]:
    message_id = f"msg_{uuid.uuid4().hex[:16]}"
    events: list[BaseEvent] = [TextMessageStartEvent(message_id=message_id, role="assistant")]
    events += [TextMessageContentEvent(message_id=message_id, delta=text[i:i + _CHUNK])
               for i in range(0, len(text), _CHUNK)]
    events.append(TextMessageEndEvent(message_id=message_id))
    return events


def _money(value: float) -> str:
    return f"{value:.2f} BRL"


def summarize(output: dict[str, Any], retries: int = 0) -> str:
    a = output["assessment"]
    money = output["financial_resolution"]["recommended_refund_brl"]
    text = (f"{output['case_id']}: {a['primary_issue']} ({a['case_status']}, confidence "
            f"{a['confidence']}). Đề xuất hoàn {_money(money)}; "
            f"{len(output['evidence_refs'])} evidence_ref.")
    if retries:
        text += f" Gateway đã retry {retries} lần trong lần điều tra này."
    return text


_TOPICS = (
    ("refund", re.compile(r"hoàn|refund|bao nhiêu|số tiền|amount|money|tiền", re.I)),
    ("party", re.compile(r"trách nhiệm|responsib|ai chịu|lỗi của ai|who|bên nào", re.I)),
    ("evidence", re.compile(r"bằng chứng|evidence|ref|chứng cứ", re.I)),
    ("conflict", re.compile(r"xung đột|conflict|lệch|nguồn", re.I)),
    ("action", re.compile(r"hành động|action|làm gì|xử lý", re.I)),
    ("issue", re.compile(r"vì sao|tại sao|why|kết luận|vấn đề|issue|status|chắc", re.I)),
)


def answer_from_output(question: str, output: dict[str, Any]) -> str:
    """Trả lời bằng luật, CHỈ từ output đã có; không gọi tool, không đoán thêm dữ liệu."""
    topic = next((name for name, pattern in _TOPICS if pattern.search(question)), None)
    a = output["assessment"]
    money = output["financial_resolution"]
    if topic == "refund":
        if not money["refund_lines"]:
            return f"{output['case_id']}: không hoàn tiền (0 BRL), case_status {a['case_status']}."
        lines = "; ".join(f"{line['reason_code']} {_money(line['amount_brl'])} cho "
                          f"{line['entity_id']}" for line in money["refund_lines"])
        return f"Đề xuất hoàn {_money(money['recommended_refund_brl'])}: {lines}."
    if topic == "party":
        parties = output["root_cause_analysis"]["responsible_parties"]
        if not parties:
            return "Không bên nào chịu trách nhiệm (case không cần hành động bồi thường)."
        return "Bên chịu trách nhiệm: " + ", ".join(
            p["party_type"] + (f" ({p['party_id']})" if p["party_id"] else "") for p in parties
        ) + "."
    if topic == "evidence":
        refs = output["evidence_refs"]
        return f"{len(refs)} evidence_ref được trích dẫn: " + ", ".join(refs) + "."
    if topic == "conflict":
        conflicts = output["data_conflicts"]
        if not conflicts:
            return "Không có xung đột nguồn dữ liệu trong case này."
        parts = [f"Xung đột {c['field']} giữa {' và '.join(c['sources'])}: chọn "
                 f"{c['selected_source']} ({c['resolution_code']})" for c in conflicts]
        return "; ".join(parts) + "."
    if topic == "action":
        return "Hành động: " + (", ".join(output["resolution_actions"]) or "không có") + "."
    if topic == "issue":
        causes = ", ".join(c["cause_code"] for c in output["root_cause_analysis"]["ranked_causes"])
        return (f"Kết luận {a['primary_issue']} ({a['case_status']}), confidence "
                f"{a['confidence']}; nguyên nhân: {causes}.")
    return (summarize(output) + " Bạn có thể hỏi: hoàn bao nhiêu, ai chịu trách nhiệm, bằng "
            "chứng nào, có xung đột nguồn không, hành động gì.")
