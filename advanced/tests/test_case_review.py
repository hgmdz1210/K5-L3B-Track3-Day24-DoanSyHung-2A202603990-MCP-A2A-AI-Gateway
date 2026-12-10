"""Bonus MCP Apps: test server case-review bằng client in-process (`from mcp import Client`).

Dữ liệu test là output/trace giả trong thư mục tạm, không dùng ref thật của bài nộp.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from advanced.case_review.server import REVIEW_URI, build_server
from mcp import Client
from mcp.server.apps import APP_MIME_TYPE

pytestmark = pytest.mark.anyio

LINKED = "ev_TEST_linked_aaaaaaaaaaaaaaaaaaaa"
UNLINKED = "ev_TEST_unlinked_bbbbbbbbbbbbbbbbbb"
CASE = "L3A_TEST_001"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _event(event_type: str, actor: str, **extra: object) -> dict[str, object]:
    return {"schema_version": "day24-trace-event-v1", "event_id": "evt_test_000000000000",
            "case_id": CASE, "event_type": event_type,
            "occurred_at": "2026-12-10T10:00:00Z", "actor": actor, **extra}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    output = {
        "schema_version": "day24-l3a-output-v2", "case_id": CASE,
        "assessment": {"primary_issue": "duplicate_charge", "case_status": "action_required",
                       "confidence": 0.9},
        "affected_entities": {"order_ids": ["o1"], "item_ids": [], "seller_ids": [],
                              "payment_references": ["pay_2"], "shipment_ids": []},
        "root_cause_analysis": {"ranked_causes": [{"cause_code": "DUPLICATE_CAPTURE", "rank": 1}],
                                "responsible_parties": [{"party_type": "payment_provider",
                                                         "party_id": None}]},
        "evidence_refs": [LINKED, UNLINKED],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 12.5,
                                 "refund_lines": [{"reason_code": "DUPLICATE_CAPTURE",
                                                   "amount_brl": 12.5, "entity_id": "pay_2"}]},
        "resolution_actions": ["REFUND_DUPLICATE_CAPTURE"],
    }
    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / f"{CASE}.json").write_text(json.dumps(output), encoding="utf-8")
    events = [
        _event("case_received", "coordinator"),
        _event("task_assigned", "coordinator", target="payment-agent",
               decision_code="CHECK_PAYMENTS"),
        _event("tool_result_consumed", "payment-agent", tool_name="get_payments",
               evidence_refs=[LINKED]),  # chỉ LINKED có consumed; UNLINKED thì không
        _event("handoff", "payment-agent", target="coordinator", decision_code="CAPTURES_2"),
        _event("verification_completed", "verifier", decision_code="PASS"),
        _event("case_finalized", "coordinator"),
        {**_event("tool_result_consumed", "order-agent", tool_name="get_order",
                  evidence_refs=[UNLINKED]), "case_id": "L3A_OTHER_002"},  # case khác: bỏ qua
    ]
    (tmp_path / "traces").mkdir()
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    secret = tmp_path / "secrets.json"
    secret.write_text('{"MCP_API_KEY": "sk-team-should-never-leak"}', encoding="utf-8")
    return tmp_path


async def test_list_tools_declares_ui_metadata(root: Path) -> None:
    async with Client(build_server(root)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert {"review_case", "flag_case", "list_cases", "list_flagged"} <= set(tools)
    assert tools["review_case"].meta["ui"]["resourceUri"] == REVIEW_URI
    assert tools["flag_case"].meta["ui"]["resourceUri"] == REVIEW_URI
    assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
    assert "visibility" not in tools["review_case"].meta["ui"]  # model và app đều thấy


async def test_read_resource_returns_self_contained_html(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.read_resource(REVIEW_URI)
    content = result.contents[0]
    assert content.mime_type == APP_MIME_TYPE
    html = content.text
    assert html.lstrip().lower().startswith("<!doctype html>")
    assert not re.search(r"\.(innerHTML|outerHTML)\b|insertAdjacentHTML|document\.write", html)
    assert "textContent" in html  # render bằng textContent
    assert not re.search(r"<script[^>]+src=", html, re.I)  # không tải script từ CDN
    assert "event.source !== window.parent" in html
    for method in ("ui/initialize", "ui/notifications/initialized", "ui/notifications/tool-result",
                   "ui/notifications/size-changed", "tools/call"):
        assert method in html


async def test_review_case_detects_unlinked_evidence(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("review_case", {"case_id": CASE})
    assert not result.is_error
    review = result.structured_content
    by_ref = {item["evidence_ref"]: item for item in review["evidence"]}
    assert by_ref[LINKED]["consumed_by"] == ["payment-agent"] and by_ref[LINKED]["linked"]
    assert by_ref[UNLINKED]["consumed_by"] == [] and not by_ref[UNLINKED]["linked"]
    assert review["unlinked_refs"] == [UNLINKED]  # consumed ở case khác không được tính
    assert [e["event_type"] for e in review["timeline"]][:2] == ["case_received", "task_assigned"]
    assert len(review["timeline"]) == 6
    assert review["recommended_refund_brl"] == 12.5
    text = result.content[0].text  # host không hỗ trợ Apps vẫn có text ý nghĩa
    assert "duplicate_charge" in text and "không liên kết" in text and "WARNING" in text


@pytest.mark.parametrize("bad", ["../secrets", "..\\secrets", "l3a_lower", "A", "X/../../etc"])
async def test_case_id_traversal_is_rejected(root: Path, bad: str) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("review_case", {"case_id": bad})
        flagged = await client.call_tool("flag_case", {"case_id": bad, "reason_code": "BAD_CASE"})
    assert result.is_error and flagged.is_error
    assert "sk-team" not in result.content[0].text
    assert not (root / "review" / "flags.jsonl").exists()


async def test_flag_case_is_idempotent(root: Path) -> None:
    async with Client(build_server(root)) as client:
        first = await client.call_tool("flag_case",
                                       {"case_id": CASE, "reason_code": "HIGH_REFUND_AMOUNT"})
        second = await client.call_tool("flag_case",
                                        {"case_id": CASE, "reason_code": "HIGH_REFUND_AMOUNT"})
        other = await client.call_tool("flag_case",
                                       {"case_id": CASE, "reason_code": "DATA_CONFLICT_CHECK"})
        listed = await client.call_tool("list_flagged", {})
        review = await client.call_tool("review_case", {"case_id": CASE})
    assert not first.is_error and first.structured_content["already_flagged"] is False
    assert second.structured_content["already_flagged"] is True
    assert other.structured_content["already_flagged"] is False
    lines = (root / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2  # cặp trùng chỉ tạo một dòng
    assert listed.structured_content["count"] == 2
    assert {f["reason_code"] for f in review.structured_content["flags"]} == {
        "HIGH_REFUND_AMOUNT", "DATA_CONFLICT_CHECK"}


async def test_flag_case_rejects_bad_reason_and_never_touches_outputs(root: Path) -> None:
    output_path = root / "outputs" / f"{CASE}.json"
    before = output_path.read_bytes()
    async with Client(build_server(root)) as client:
        lower = await client.call_tool("flag_case", {"case_id": CASE, "reason_code": "bad"})
        injected = await client.call_tool("flag_case",
                                          {"case_id": CASE, "reason_code": "OK\nINJECT"})
        await client.call_tool("flag_case", {"case_id": CASE, "reason_code": "NEEDS_SECOND_REVIEW"})
    assert lower.is_error and injected.is_error
    assert output_path.read_bytes() == before  # server chỉ đọc outputs/


async def test_list_cases(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("list_cases", {})
    assert result.structured_content == {"case_ids": [CASE], "count": 1}
