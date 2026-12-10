"""Bonus AG-UI: thứ tự sự kiện, tái dựng state, chat theo threadId, RUN_ERROR, retry, HTTP/SSE.

Các test chạy CHÍNH solve_case của bài (student_agent.workflow) trên một nguồn evidence giả
trong bộ nhớ: không cần mock server, ref có tiền tố ev_TEST_ và không lẫn vào bài nộp.
"""

from __future__ import annotations

import json
import secrets
from collections import defaultdict
from pathlib import Path
from typing import Any

import httpx2
import pytest
from advanced.agui.agent import CaseAgent
from advanced.agui.app import build_app
from advanced.agui.patch import apply_patch
from ag_ui.core import EventType, RunAgentInput

from student_agent.contracts import Contracts
from student_agent.resilience import ResilientGateway
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[2]
CASE_ID = "L3A_TEST_042"
ORDER_ID = "o_test_canceled_order"
REQUIRED_WORKFLOW_EVENTS = {"case_received", "task_assigned", "handoff",
                            "verification_completed", "case_finalized"}
CASE = {"case_id": CASE_ID, "channel": "chat", "received_at": "2018-07-21T10:32:58Z",
        "customer_id": "c_test", "referenced_order_ids": [ORDER_ID],
        "customer_message": f"My order {ORDER_ID} was canceled but I was still charged R$ 56.47."}
WORLD = {
    "get_order": {"order_id": ORDER_ID, "customer_id": "c_test", "order_status": "canceled",
                  "order_delivered_customer_date": None,
                  "order_estimated_delivery_date": "2018-08-10 00:00:00"},
    "get_refunds": {"order_id": ORDER_ID, "found": True, "refunds": []},
    "get_payments": {"order_id": ORDER_ID, "found": True, "payments": [
        {"payment_reference": "pay_test_1", "authorization_id": "auth_test_1",
         "payment_sequential": 1, "payment_value": 56.47, "status": "captured"}]},
    "get_policy": {"topic": "refund",
                   "canceled_or_unavailable_after_payment": "Refund the full amount captured.",
                   "refund_line_entity": "order_id"},
}


class FakeEvidenceSource:
    """Cùng interface với EvidenceGateway; ``fail_first`` tiêm lỗi 503 cho lần gọi đầu."""

    def __init__(self, fail_first: set[str] | None = None) -> None:
        self.fail_first = set(fail_first or ())
        self.calls: list[str] = []

    async def list_tools(self) -> list[str]:
        return sorted(WORLD)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        self.calls.append(tool_name)
        if tool_name in self.fail_first:
            self.fail_first.discard(tool_name)
            raise RuntimeError("503 service unavailable, try again")
        return {"schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": "ev_TEST_" + secrets.token_urlsafe(18),
                "result_hash": "sha256:test", "domain": tool_name.removeprefix("get_"),
                "data": WORLD[tool_name]}


async def _no_sleep(_: float) -> None:
    return None


def make_agent(tmp_path: Path, *, solver=solve_case, fail_first: set[str] | None = None
               ) -> CaseAgent:
    gateway = ResilientGateway(FakeEvidenceSource(fail_first), sleep=_no_sleep)
    trace = TraceWriter(tmp_path / "traces" / "agui-trace.jsonl",
                        Contracts(ROOT / "contracts" / "schemas"))

    def load(case_id: str) -> dict[str, Any]:
        if case_id != CASE_ID:
            raise ValueError(f"unknown case {case_id}")
        return dict(CASE)

    return CaseAgent(solver=solver, gateway=gateway, trace=trace, load_case=load)


def run_input(thread: str, text: str, *, case_id: str | None = None) -> RunAgentInput:
    return RunAgentInput.model_validate({
        "threadId": thread, "runId": "run_" + secrets.token_hex(4), "state": {},
        "messages": [{"id": "m_" + secrets.token_hex(4), "role": "user", "content": text}],
        "tools": [], "context": [], "forwardedProps": {"case_id": case_id} if case_id else {}})


async def collect(agent: CaseAgent, run: RunAgentInput) -> list[Any]:
    return [event async for event in agent.run(run)]


def kind(event: Any) -> str:
    return event.type.value if isinstance(event.type, EventType) else str(event.type)


def assert_order_rules(events: list[Any]) -> None:
    types = [kind(e) for e in events]
    assert types[0] == "RUN_STARTED"
    terminals = [t for t in types if t in ("RUN_FINISHED", "RUN_ERROR")]
    assert len(terminals) == 1 and types[-1] == terminals[0]  # đúng một kết thúc, ở cuối

    texts: dict[str, list[str]] = defaultdict(list)
    tools: dict[str, list[str]] = defaultdict(list)
    open_steps: list[str] = []
    for event, t in zip(events, types, strict=True):
        if t.startswith("TEXT_MESSAGE_"):
            texts[event.message_id].append(t.removeprefix("TEXT_MESSAGE_"))
        elif t.startswith("TOOL_CALL_"):
            tools[event.tool_call_id].append(t.removeprefix("TOOL_CALL_"))
        elif t == "STEP_STARTED":
            open_steps.append(event.step_name)
        elif t == "STEP_FINISHED":
            assert event.step_name in open_steps, f"STEP_FINISHED without start: {event.step_name}"
            open_steps.remove(event.step_name)
    for seq in texts.values():
        assert seq[0] == "START" and seq[-1] == "END" and len(seq) >= 3
        assert set(seq[1:-1]) == {"CONTENT"}
    for seq in tools.values():
        assert seq == ["START", "ARGS", "END", "RESULT"]
    if types[-1] == "RUN_FINISHED":
        assert open_steps == [], f"unfinished steps: {open_steps}"


def rebuild_state(events: list[Any]) -> dict[str, Any]:
    state: dict[str, Any] | None = None
    for event in events:
        if kind(event) == "STATE_SNAPSHOT":
            state = event.snapshot
        elif kind(event) == "STATE_DELTA":
            assert state is not None, "STATE_DELTA before STATE_SNAPSHOT"
            state = apply_patch(state, [op.model_dump() if hasattr(op, "model_dump") else op
                                        for op in event.delta])
    assert state is not None
    return state


async def test_investigation_follows_event_order_rules(tmp_path: Path) -> None:
    events = await collect(make_agent(tmp_path), run_input("t1", CASE_ID, case_id=CASE_ID))
    assert_order_rules(events)
    types = [kind(e) for e in events]
    assert types[-1] == "RUN_FINISHED"
    assert types.count("TOOL_CALL_START") == 4  # order, refunds, payments, policy
    assert "STEP_STARTED" in types and "STATE_SNAPSHOT" in types
    results = [json.loads(e.content) for e in events if kind(e) == "TOOL_CALL_RESULT"]
    assert all(set(r) <= {"tool", "ok", "evidence_ref", "domain", "found", "retries",
                          "error_kind", "attempts"} for r in results)  # không gửi data
    assert (tmp_path / "traces" / "agui-trace.jsonl").is_file()  # trace riêng của demo
    assert not (tmp_path / "traces" / "trace.jsonl").exists()


async def test_snapshot_plus_deltas_rebuild_final_state(tmp_path: Path) -> None:
    events = await collect(make_agent(tmp_path), run_input("t2", CASE_ID, case_id=CASE_ID))
    state = rebuild_state(events)
    assert state["status"] == "done"
    assert state["output"]["case_id"] == CASE_ID
    assert state["output"]["assessment"]["primary_issue"] == "canceled_order_paid"
    assert {item["event_type"] for item in state["timeline"]} >= REQUIRED_WORKFLOW_EVENTS
    assert len(state["tool_calls"]) == 4


async def test_follow_up_question_answered_from_output(tmp_path: Path) -> None:
    agent = make_agent(tmp_path)
    await collect(agent, run_input("thread-A", CASE_ID, case_id=CASE_ID))

    def reply(events: list[Any]) -> str:
        assert_order_rules(events)
        return "".join(e.delta for e in events if kind(e) == "TEXT_MESSAGE_CONTENT")

    refund = reply(await collect(agent, run_input("thread-A", "Hoàn bao nhiêu?")))
    party = reply(await collect(agent, run_input("thread-A", "Ai chịu trách nhiệm?")))
    evidence = reply(await collect(agent, run_input("thread-A", "Bằng chứng nào?")))
    other_thread = reply(await collect(agent, run_input("thread-B", "Hoàn bao nhiêu?")))
    output = agent.outputs["thread-A"]
    assert "56.47 BRL" in refund and ORDER_ID in refund
    assert "platform" in party
    assert all(ref in evidence for ref in output["evidence_refs"])
    assert "Chưa có kết quả" in other_thread  # thread khác không thấy output của thread A
    assert "WHY" not in agent.outputs  # câu hỏi ngắn không bị hiểu là case_id
    why = reply(await collect(agent, run_input("thread-A", "why")))
    assert "canceled_order_paid" in why


async def test_solver_error_ends_with_run_error(tmp_path: Path) -> None:
    async def broken_solver(case, gateway, trace):
        await gateway.call("get_order", case_id=case["case_id"], order_id=ORDER_ID)
        raise NotImplementedError("Implement the L3A multi-agent workflow in solve_case()")

    events = await collect(make_agent(tmp_path, solver=broken_solver),
                           run_input("t3", CASE_ID, case_id=CASE_ID))
    assert_order_rules(events)
    assert kind(events[-1]) == "RUN_ERROR"
    assert "NotImplementedError" in events[-1].message
    assert "RUN_FINISHED" not in [kind(e) for e in events]


async def test_unknown_case_is_run_error_not_hang(tmp_path: Path) -> None:
    events = await collect(make_agent(tmp_path), run_input("t4", "L3A_NOPE_999",
                                                           case_id="L3A_NOPE_999"))
    assert [kind(e) for e in events] == ["RUN_STARTED", "RUN_ERROR"]


async def test_transient_failure_is_retried_and_visible(tmp_path: Path) -> None:
    agent = make_agent(tmp_path, fail_first={"get_payments"})
    events = await collect(agent, run_input("t5", CASE_ID, case_id=CASE_ID))
    assert_order_rules(events)
    results = {json.loads(e.content)["tool"]: json.loads(e.content)
               for e in events if kind(e) == "TOOL_CALL_RESULT"}
    assert results["get_payments"]["retries"] == 1 and results["get_payments"]["ok"]
    state = rebuild_state(events)
    assert state["status"] == "done" and state["retries"] == 1
    assert state["output"]["financial_resolution"]["recommended_refund_brl"] == 56.47


async def test_http_endpoint_streams_sse(tmp_path: Path) -> None:
    app = build_app(make_agent(tmp_path), root=tmp_path)
    app.state.agent = make_agent(tmp_path)  # ASGITransport không chạy lifespan
    body = {"threadId": "t6", "runId": "r6", "state": {}, "tools": [], "context": [],
            "messages": [{"id": "m1", "role": "user", "content": CASE_ID}],
            "forwardedProps": {"case_id": CASE_ID}}
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app),
                                  base_url="http://test") as client:
        response = await client.post("/agent", json=body)
        bad = await client.post("/agent", json={"threadId": 1})
        page = await client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = [json.loads(line[len("data: "):]) for line in response.text.splitlines()
              if line.startswith("data: ")]
    assert frames[0]["type"] == "RUN_STARTED" and frames[-1]["type"] == "RUN_FINISHED"
    assert bad.status_code == 422
    assert page.status_code == 200 and "getReader" in page.text  # tự parse SSE từ fetch
    assert ".innerHTML" not in page.text
