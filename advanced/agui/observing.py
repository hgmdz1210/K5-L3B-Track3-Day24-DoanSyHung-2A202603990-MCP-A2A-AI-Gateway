"""Lớp quan sát: bọc gateway và trace writer để đẩy sự kiện AG-UI, KHÔNG sửa solve_case.

- ObservingGateway: cùng interface call()/try_call() với ResilientGateway. Mỗi lời gọi MCP thành
  TOOL_CALL_START → TOOL_CALL_ARGS → TOOL_CALL_END → TOOL_CALL_RESULT. RESULT chỉ mang tóm tắt
  {evidence_ref, domain, found, retries}, không gửi `data` của evidence ra frontend.
- ObservingTrace: vẫn ghi trace (vào file riêng của demo), rồi đẩy STATE_DELTA add /timeline/-;
  task_assigned / handoff thành STEP_STARTED / STEP_FINISHED.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from typing import Any

from ag_ui.core import (
    BaseEvent,
    StateDeltaEvent,
    StepFinishedEvent,
    StepStartedEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.resilience import (
    GatewayError,
    ResilientGateway,
    ToolOutcome,
    idempotency_key,
)
from student_agent.trace import TraceWriter

TIMELINE_FIELDS = ("occurred_at", "actor", "event_type", "target", "decision_code", "tool_name",
                   "evidence_refs")


class EventSink:
    """Hàng đợi sự kiện của một lần chạy; solve_case và generator SSE chạy chung event loop."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
        self._ids = itertools.count(1)

    def put(self, event: BaseEvent) -> None:
        self.queue.put_nowait(event)

    def next_id(self, prefix: str) -> str:
        return f"{prefix}_{next(self._ids)}"


class ObservingGateway:
    def __init__(self, inner: ResilientGateway, sink: EventSink) -> None:
        self._inner = inner
        self._sink = sink

    @property
    def stats(self) -> Any:
        return self._inner.stats

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    def forget_case(self, case_id: str) -> None:
        self._inner.forget_case(case_id)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        call_id = self._sink.next_id("tc")
        self._sink.put(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        self._sink.put(ToolCallArgsEvent(tool_call_id=call_id,
                                         delta=json.dumps({"case_id": case_id, **arguments})))
        self._sink.put(ToolCallEndEvent(tool_call_id=call_id))
        retries_before = self._inner.stats.retries
        summary: dict[str, Any] = {"tool": tool_name}
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            summary.update(ok=False, error_kind=str(exc.kind), attempts=exc.attempts,
                           retries=self._inner.stats.retries - retries_before)
            self._result(call_id, summary)
            raise
        data = evidence.get("data") or {}
        summary.update(ok=True, evidence_ref=evidence["evidence_ref"],
                       domain=evidence.get("domain"), found=data.get("found", True),
                       retries=self._inner.stats.retries - retries_before)
        self._result(call_id, summary)
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        key = idempotency_key(case_id, tool_name, arguments)
        try:
            evidence = await self.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            return ToolOutcome(False, None, exc.kind, str(exc), key)
        return ToolOutcome(True, evidence, None, None, key)

    def _result(self, call_id: str, summary: dict[str, Any]) -> None:
        self._sink.put(ToolCallResultEvent(message_id=self._sink.next_id("msg"),
                                           tool_call_id=call_id, role="tool",
                                           content=json.dumps(summary)))
        self._sink.put(StateDeltaEvent(delta=[{"op": "add", "path": "/tool_calls/-",
                                               "value": {"id": call_id, **summary}}]))


class ObservingTrace:
    """Cùng interface emit() với TraceWriter; ghi trace thật rồi đẩy sự kiện lên UI."""

    def __init__(self, inner: TraceWriter, sink: EventSink) -> None:
        self._inner = inner
        self._sink = sink
        self._open_steps: dict[str, str] = {}  # agent -> stepName đang mở

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        kind = event["event_type"]
        if kind == "task_assigned" and event.get("target"):
            agent = event["target"]
            if agent in self._open_steps:  # agent nhận việc mới khi việc cũ chưa handoff
                self._sink.put(StepFinishedEvent(step_name=self._open_steps.pop(agent)))
            step = f"{agent}:{event.get('decision_code') or 'TASK'}"
            self._open_steps[agent] = step
            self._sink.put(StepStartedEvent(step_name=step))
        timeline_item = {k: event[k] for k in TIMELINE_FIELDS if k in event}
        self._sink.put(StateDeltaEvent(delta=[{"op": "add", "path": "/timeline/-",
                                               "value": timeline_item}]))
        if kind == "handoff" and event["actor"] in self._open_steps:
            self._sink.put(StepFinishedEvent(step_name=self._open_steps.pop(event["actor"])))
        return event

    def close_open_steps(self) -> None:
        for step in self._open_steps.values():
            self._sink.put(StepFinishedEvent(step_name=step))
        self._open_steps.clear()
