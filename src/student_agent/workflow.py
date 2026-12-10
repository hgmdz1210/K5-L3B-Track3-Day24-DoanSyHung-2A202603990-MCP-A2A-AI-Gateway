"""Day 24 L3A: coordinator + specialist agents + verifier.

Luồng một case:
    coordinator ─task_assigned─▶ order-agent ─handoff─▶ coordinator
                ─task_assigned─▶ payment / refund / shipment agent ─handoff─▶ coordinator
                ─task_assigned─▶ policy-agent (get_policy đúng topic) ─handoff─▶ coordinator
                ─▶ verifier (không gọi tool) ─verification_completed─▶ output

Mọi dữ liệu đi qua MCP (gateway). Lời khách chỉ dùng để chọn agent cần gọi; kết luận lấy từ
evidence và nội dung get_policy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

# Mức tin cậy: kết luận rõ ràng / phải chọn giữa hai nguồn lệch nhau / thiếu evidence.
CONF_HIGH = 0.9
CONF_CONFLICT = 0.8
CONF_LOW = 0.25
MONEY_TOLERANCE = 0.01  # BRL: sai số làm tròn khi so tổng tiền

# Lời khách chỉ dùng để CHỌN agent cần gọi, không dùng làm dữ kiện.
CLAIM_PATTERNS = (
    ("refund", re.compile(r"refund for canceled|received my refund|where is the refund", re.I)),
    ("payment", re.compile(r"charge|amount taken|payment|paid more|does not match", re.I)),
    ("delivery", re.compile(r"\blate\b|promised date|never received|arrived", re.I)),
)


def classify_claim(message: str) -> str:
    """Loại khiếu nại khách nói tới: refund | payment | delivery | unknown."""
    for label, pattern in CLAIM_PATTERNS:
        if pattern.search(message):
            return label
    return "unknown"


def parse_time(value: str | None) -> datetime | None:
    """'2018-07-15 10:32:58' hoặc '2018-07-21T10:32:58Z' -> datetime (không múi giờ)."""
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


def money(value: float) -> float:
    return round(value + 1e-9, 2)


# --------------------------------------------------------------------------------------
# Bối cảnh của một case: gom các hàm ghi trace và lời gọi MCP, nhớ evidence đã nhận.
# --------------------------------------------------------------------------------------
@dataclass
class CaseContext:
    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    refs: dict[str, str] = field(default_factory=dict)  # "tool" hoặc "policy:topic" -> ref
    data: dict[str, Any] = field(default_factory=dict)  # cùng khoá -> data của evidence
    missing: list[str] = field(default_factory=list)  # tool không lấy được sau khi retry

    @property
    def cid(self) -> str:
        return self.case["case_id"]

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code)

    async def fetch(self, agent: str, tool: str, **args: str) -> dict[str, Any] | None:
        """Gọi một tool qua ResilientGateway; trả ``data`` hoặc None nếu nguồn không trả lời.

        Dùng ``try_call`` để agent tự hạ cấp kết luận thay vì làm cả case rơi vào fallback.
        """
        key = f"policy:{args['topic']}" if tool == "get_policy" else tool
        if key in self.data:  # đã có trong case này: không gọi lại, không trace lại
            return self.data[key]
        outcome = await self.gateway.try_call(tool, case_id=self.cid, **args)
        if not outcome.ok or outcome.evidence is None:
            self.missing.append(key)
            return None
        ref = outcome.evidence["evidence_ref"]
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[ref])
        self.refs[key] = ref
        self.data[key] = outcome.evidence["data"]
        return self.data[key]


# --------------------------------------------------------------------------------------
# Kết luận nháp mà coordinator ghép từ kết quả các agent, trước khi verifier kiểm.
# --------------------------------------------------------------------------------------
@dataclass
class Finding:
    primary_issue: str
    case_status: str  # action_required | no_action | needs_investigation
    confidence: float
    cause: str  # cause_code IN_HOA
    parties: list[dict[str, Any]] = field(default_factory=list)
    refund_lines: list[dict[str, Any]] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    cite: list[str] = field(default_factory=list)  # khoá trong ctx.refs được trích dẫn
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    entities: dict[str, list[str]] = field(default_factory=dict)


def insufficient(cause: str, cite: list[str], entities: dict[str, list[str]] | None = None
                 ) -> Finding:
    """Không đủ evidence để kết luận: không hoàn tiền, chuyển người xem xét."""
    return Finding("insufficient_evidence", "needs_investigation", CONF_LOW, cause,
                   parties=[{"party_type": "unknown", "party_id": None}],
                   actions=["ESCALATE_TO_MANUAL_REVIEW"], cite=cite, entities=entities or {})


# --------------------------------------------------------------------------------------
# Order agent: get_order. found=false là bằng chứng của sự vắng mặt.
# --------------------------------------------------------------------------------------
async def order_agent(ctx: CaseContext, order_id: str) -> dict[str, Any] | None:
    ctx.assign("order-agent", "LOOKUP_ORDER")
    order = await ctx.fetch("order-agent", "get_order", order_id=order_id)
    if order is None:
        ctx.handoff("order-agent", "ORDER_SOURCE_UNAVAILABLE")
    elif order.get("found", True) is False:
        ctx.handoff("order-agent", "ORDER_NOT_FOUND")
    else:
        ctx.handoff("order-agent", "ORDER_FOUND")
    return order


async def items_agent(ctx: CaseContext, order_id: str) -> list[dict[str, Any]] | None:
    """Order/item agent, lượt 2: item, seller, giá và phí ship của đơn."""
    ctx.assign("order-agent", "LOOKUP_ITEMS")
    data = await ctx.fetch("order-agent", "get_order_items", order_id=order_id)
    ctx.handoff("order-agent", "ITEMS_FOUND" if data is not None else "ITEMS_UNAVAILABLE")
    return None if data is None else data.get("items", [])


# --------------------------------------------------------------------------------------
# Policy agent: lấy luật nghiệp vụ theo topic, ghi policy_decided.
# --------------------------------------------------------------------------------------
async def policy_agent(ctx: CaseContext, topic: str, decision: str) -> None:
    ctx.assign("policy-agent", f"APPLY_POLICY_{topic.upper()}")
    policy = await ctx.fetch("policy-agent", "get_policy", topic=topic)
    if policy is not None:
        ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor="policy-agent",
                       decision_code=decision, evidence_refs=[ctx.refs[f"policy:{topic}"]])
    ctx.handoff("policy-agent", decision if policy is not None else "POLICY_UNAVAILABLE")


# --------------------------------------------------------------------------------------
# Refund agent: get_refunds; so trạng thái với hạn SLA (policy refund_sla).
# --------------------------------------------------------------------------------------
async def refund_agent(ctx: CaseContext, order_id: str, base: dict[str, list[str]]
                       ) -> Finding | None:
    ctx.assign("refund-agent", "CHECK_REFUNDS")
    data = await ctx.fetch("refund-agent", "get_refunds", order_id=order_id)
    refunds = [] if data is None else data.get("refunds", [])
    if not refunds:
        ctx.handoff("refund-agent", "NO_REFUND_ON_RECORD")
        return None
    entities = {**base, "payment_references": [r["payment_reference"] for r in refunds
                                               if r.get("payment_reference")]}
    cite = ["get_order", "get_refunds", "policy:refund_sla"]

    failed = [r for r in refunds if r.get("status") == "failed"]
    if failed:  # policy: hoàn lại toàn bộ; lỗi do payment provider
        ctx.handoff("refund-agent", "REFUND_FAILED")
        await policy_agent(ctx, "refund_sla", "REISSUE_FAILED_REFUND")
        return Finding(
            "refund_failed", "action_required", CONF_HIGH, "REFUND_FAILED_AT_PAYMENT_PROVIDER",
            parties=[{"party_type": "payment_provider", "party_id": None}],
            refund_lines=[{"reason_code": "REFUND_REISSUE", "amount_brl": money(r["amount"]),
                           "entity_id": r["refund_id"]} for r in failed],
            actions=["REISSUE_REFUND"], cite=cite, entities=entities)

    pending = [r for r in refunds if r.get("status") == "pending"]
    if pending:
        received = parse_time(ctx.case.get("received_at"))
        overdue = [r for r in pending
                   if received and parse_time(r.get("expected_by"))
                   and received > parse_time(r["expected_by"])]
        ctx.handoff("refund-agent", "REFUND_PENDING_OVERDUE" if overdue else "REFUND_PENDING")
        await policy_agent(ctx, "refund_sla", "REFUND_PENDING_WITHIN_SLA" if not overdue
                           else "REFUND_PENDING_PAST_SLA")
        if overdue:  # policy không nói gì về quá hạn: không đoán, chuyển người xem
            return Finding("refund_pending", "needs_investigation", 0.6, "REFUND_PAST_SLA",
                           parties=[{"party_type": "platform", "party_id": None}],
                           actions=["ESCALATE_OVERDUE_REFUND"], cite=cite, entities=entities)
        return Finding("refund_pending", "no_action", CONF_HIGH, "REFUND_WITHIN_SLA",
                       actions=["INFORM_CUSTOMER_REFUND_ETA"], cite=cite, entities=entities)

    ctx.handoff("refund-agent", "REFUND_ALREADY_PROCESSED")  # vd. completed: không còn nợ khách
    await policy_agent(ctx, "refund_sla", "REFUND_ALREADY_PROCESSED")
    return Finding("unsupported_claim", "no_action", CONF_HIGH, "REFUND_ALREADY_PROCESSED",
                   actions=["INFORM_CUSTOMER_REFUND_COMPLETED"], cite=cite, entities=entities)


# --------------------------------------------------------------------------------------
# Payment agent: get_payments; so tổng capture với giá + phí ship (policy payments, refund).
# --------------------------------------------------------------------------------------
async def payment_agent(ctx: CaseContext, order_id: str) -> list[dict[str, Any]] | None:
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    data = await ctx.fetch("payment-agent", "get_payments", order_id=order_id)
    if data is None:
        ctx.handoff("payment-agent", "PAYMENTS_UNAVAILABLE")
        return None
    captured = [p for p in data.get("payments", []) if p.get("status") == "captured"]
    ctx.handoff("payment-agent", f"CAPTURES_{len(captured)}")
    return captured


async def canceled_or_unavailable(ctx: CaseContext, order: dict[str, Any], order_id: str,
                                  base: dict[str, list[str]]) -> Finding:
    status = order["order_status"]
    issue = "canceled_order_paid" if status == "canceled" else "unavailable_order_paid"
    cite = ["get_order", "get_payments", "policy:refund"]
    if status == "unavailable":  # items: [] vẫn là evidence trích dẫn được
        await items_agent(ctx, order_id)
        cite.insert(1, "get_order_items")
    captured = await payment_agent(ctx, order_id)
    if captured is None:
        return insufficient("PAYMENT_SOURCE_UNAVAILABLE", ["get_order"], base)
    entities = {**base, "payment_references": [p["payment_reference"] for p in captured]}
    paid = money(sum(p["payment_value"] for p in captured))
    if paid <= 0:  # khách nói bị trừ tiền nhưng không có capture nào
        await policy_agent(ctx, "refund", "NO_CAPTURE_NOTHING_TO_REFUND")
        return Finding("unsupported_claim", "no_action", CONF_HIGH, "NO_CAPTURE_ON_RECORD",
                       actions=["INFORM_CUSTOMER_NO_CHARGE"], cite=cite, entities=entities)
    await policy_agent(ctx, "refund", "REFUND_FULL_CAPTURED_AMOUNT")
    cause = ("ORDER_CANCELED_AFTER_CAPTURE" if status == "canceled"
             else "ITEM_UNAVAILABLE_AFTER_CAPTURE")
    return Finding(
        issue, "action_required", CONF_HIGH, cause,
        parties=[{"party_type": "platform", "party_id": None}],
        refund_lines=[{"reason_code": "CAPTURED_AMOUNT_REFUND", "amount_brl": paid,
                       "entity_id": order_id}],  # policy: refund_line_entity = order_id
        actions=["REFUND_CAPTURED_AMOUNT"], cite=cite, entities=entities)


async def payment_analysis(ctx: CaseContext, order_id: str, base: dict[str, list[str]]
                           ) -> Finding:
    captured = await payment_agent(ctx, order_id)
    items = await items_agent(ctx, order_id)
    if captured is None or items is None:
        return insufficient("PAYMENT_OR_ITEM_SOURCE_UNAVAILABLE", ["get_order"], base)
    expected = money(sum(i["price"] + i["freight_value"] for i in items))
    paid = money(sum(p["payment_value"] for p in captured))
    entities = {**base, "item_ids": [i["item_id"] for i in items],
                "payment_references": [p["payment_reference"] for p in captured]}
    cite = ["get_order", "get_order_items", "get_payments", "policy:payments"]

    # Trùng: cùng authorization_id VÀ cùng số tiền; giữ lần capture đầu, hoàn các lần sau.
    seen: dict[tuple[str, float], dict[str, Any]] = {}
    duplicates: list[dict[str, Any]] = []
    for p in sorted(captured, key=lambda p: p.get("payment_sequential", 0)):
        key = (p.get("authorization_id"), money(p["payment_value"]))
        if key in seen:
            duplicates.append(p)
        else:
            seen[key] = p

    if duplicates and paid > expected + MONEY_TOLERANCE:
        await policy_agent(ctx, "payments", "REFUND_DUPLICATE_CAPTURE")
        return Finding(
            "duplicate_charge", "action_required", CONF_HIGH, "DUPLICATE_CAPTURE",
            parties=[{"party_type": "payment_provider", "party_id": None}],
            refund_lines=[{"reason_code": "DUPLICATE_CAPTURE",
                           "amount_brl": money(p["payment_value"]),
                           "entity_id": p["payment_reference"]} for p in duplicates],
            actions=["REFUND_DUPLICATE_CAPTURE"], cite=cite,
            entities={**entities, "payment_references": [p["payment_reference"]
                                                         for p in duplicates]})
    if paid > expected + MONEY_TOLERANCE:
        await policy_agent(ctx, "payments", "REFUND_OVERCHARGE_DIFFERENCE")
        return Finding(
            "payment_mismatch", "action_required", CONF_HIGH, "CAPTURED_ABOVE_ORDER_TOTAL",
            parties=[{"party_type": "payment_provider", "party_id": None}],
            refund_lines=[{"reason_code": "OVERCHARGE_DIFFERENCE",
                           "amount_brl": money(paid - expected), "entity_id": order_id}],
            actions=["REFUND_OVERCHARGE_DIFFERENCE"], cite=cite, entities=entities)
    if len(captured) > 1 and abs(paid - expected) <= MONEY_TOLERANCE:
        await policy_agent(ctx, "payments", "SPLIT_PAYMENT_VALID")
        return Finding("valid_split_payment", "no_action", CONF_HIGH, "SPLIT_PAYMENT_SUMS_TO_TOTAL",
                       actions=["EXPLAIN_SPLIT_PAYMENT"], cite=cite, entities=entities)
    if abs(paid - expected) <= MONEY_TOLERANCE:  # một lần trả, đúng số tiền
        await policy_agent(ctx, "payments", "PAYMENT_MATCHES_ORDER_TOTAL")
        return Finding("unsupported_claim", "no_action", CONF_HIGH, "PAYMENT_MATCHES_ORDER_TOTAL",
                       actions=["INFORM_CUSTOMER_PAYMENT_CORRECT"], cite=cite, entities=entities)
    # Trả thiếu: không có luật cho trường hợp này -> không đoán.
    return insufficient("CAPTURED_BELOW_ORDER_TOTAL", cite[:3], entities)


# --------------------------------------------------------------------------------------
# Shipment agent: get_shipment; trễ theo NGÀY LỊCH, trách nhiệm theo GIỜ bàn giao.
# --------------------------------------------------------------------------------------
async def shipment_analysis(ctx: CaseContext, order: dict[str, Any], order_id: str,
                            base: dict[str, list[str]]) -> Finding:
    ctx.assign("shipment-agent", "CHECK_DELIVERY")
    ship = await ctx.fetch("shipment-agent", "get_shipment", order_id=order_id)
    if ship is None or ship.get("found", True) is False:
        ctx.handoff("shipment-agent", "SHIPMENT_NOT_FOUND")
        return insufficient("SHIPMENT_NOT_FOUND",
                            ["get_order", "get_shipment"] if ship is not None else ["get_order"],
                            base)
    entities = {**base, "shipment_ids": [ship["shipment_id"]]}

    # Xung đột nguồn: order và shipment ghi ngày giao khác nhau -> hỏi policy data_sources.
    conflicts: list[dict[str, Any]] = []
    order_delivered = order.get("order_delivered_customer_date")
    ship_delivered = ship.get("delivered_at")
    delivered_raw = ship_delivered or order_delivered
    if order_delivered and ship_delivered and order_delivered != ship_delivered:
        ctx.handoff("shipment-agent", "DELIVERY_DATE_CONFLICT")
        await policy_agent(ctx, "data_sources", "CARRIER_TRACKING_AUTHORITATIVE")
        delivered_raw = ship_delivered  # policy: tracking của hãng vận chuyển được tin hơn
        conflicts.append({"field": "delivered_at", "sources": ["order", "shipment"],
                          "selected_source": "shipment",
                          "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE"})

    delivered = parse_time(delivered_raw)
    estimated = parse_time(ship.get("estimated_delivery_date")
                           or order.get("order_estimated_delivery_date"))
    if delivered is None or estimated is None:  # chưa giao xong: không đủ để kết luận
        ctx.handoff("shipment-agent", "DELIVERY_NOT_CONFIRMED")
        return insufficient("DELIVERY_NOT_CONFIRMED", ["get_order", "get_shipment"], entities)

    confidence = CONF_CONFLICT if conflicts else CONF_HIGH
    extra = ["policy:data_sources"] if conflicts else []
    if delivered.date() <= estimated.date():  # giao đúng hạn: lời khách không có cơ sở
        ctx.handoff("shipment-agent", "DELIVERED_ON_TIME")
        await policy_agent(ctx, "late_delivery", "NOT_LATE_NO_COMPENSATION")
        return Finding("unsupported_claim", "no_action", confidence,
                       "DELIVERED_ON_TIME_PER_TRACKING",
                       actions=["INFORM_CUSTOMER_DELIVERY_ON_TIME"],
                       cite=["get_order", "get_shipment", "policy:late_delivery", *extra],
                       conflicts=conflicts, entities=entities)

    ctx.handoff("shipment-agent", "DELIVERED_LATE")
    items = await items_agent(ctx, order_id)
    if not items:
        return insufficient("ITEMS_UNAVAILABLE", ["get_order", "get_shipment"], entities)
    handed = parse_time(ship.get("handed_to_carrier_at"))
    limits = {i["item_id"]: parse_time(i["shipping_limit_date"]) for i in items}
    latest_limit = max(t for t in limits.values() if t)
    freight = money(sum(i["freight_value"] for i in items))
    entities = {**entities, "item_ids": [i["item_id"] for i in items],
                "seller_ids": [i["seller_id"] for i in items]}
    cite = ["get_order", "get_order_items", "get_shipment", "policy:late_delivery", *extra]
    refund = [{"reason_code": "LATE_DELIVERY_FREIGHT", "amount_brl": freight,
               "entity_id": order_id}]  # policy: bồi thường tổng freight_value

    if handed is not None and handed > latest_limit:  # so cả ngày và giờ
        late_sellers = list(dict.fromkeys(
            i["seller_id"] for i in items if limits[i["item_id"]] and handed > limits[i["item_id"]]
        ))
        await policy_agent(ctx, "late_delivery", "SELLER_LATE_HANDOFF")
        return Finding("late_delivery_seller", "action_required", confidence,
                       "SELLER_HANDED_OVER_AFTER_LIMIT",
                       parties=[{"party_type": "seller", "party_id": s} for s in late_sellers],
                       refund_lines=refund, actions=["COMPENSATE_FREIGHT"], cite=cite,
                       conflicts=conflicts, entities={**entities, "seller_ids": late_sellers})
    await policy_agent(ctx, "late_delivery", "CARRIER_DELAY")
    return Finding("late_delivery_logistics", "action_required", confidence,
                   "CARRIER_DELAY_AFTER_ON_TIME_HANDOFF",
                   parties=[{"party_type": "logistics_provider",
                             "party_id": ship.get("carrier_id")}],
                   refund_lines=refund, actions=["COMPENSATE_FREIGHT"], cite=cite,
                   conflicts=conflicts, entities=entities)


# --------------------------------------------------------------------------------------
# Coordinator: đọc khiếu nại, giao việc theo evidence, ghép kết quả.
# --------------------------------------------------------------------------------------
async def investigate(ctx: CaseContext) -> Finding:
    order_ids = ctx.case.get("referenced_order_ids") or []
    if not order_ids:
        return insufficient("NO_ORDER_REFERENCED", [])
    order_id = order_ids[0]

    order = await order_agent(ctx, order_id)
    if order is None:
        return insufficient("ORDER_SOURCE_UNAVAILABLE", [])
    if order.get("found", True) is False:  # bằng chứng vắng mặt: trích dẫn chính ref này
        return insufficient("ORDER_NOT_FOUND", ["get_order"])

    base = {"order_ids": [order_id]}
    claim = classify_claim(ctx.case.get("customer_message", ""))
    status = order.get("order_status")

    # 1. Đơn huỷ / hết hàng, hoặc khách hỏi về hoàn tiền: refund agent trước.
    if status in ("canceled", "unavailable") or claim == "refund":
        finding = await refund_agent(ctx, order_id, base)
        if finding is not None:
            return finding
        if status in ("canceled", "unavailable"):
            return await canceled_or_unavailable(ctx, order, order_id, base)
    # 2. Khiếu nại giao hàng: shipment agent.
    if claim == "delivery":
        return await shipment_analysis(ctx, order, order_id, base)
    # 3. Còn lại (thanh toán, hoặc không rõ): payment agent.
    return await payment_analysis(ctx, order_id, base)


# --------------------------------------------------------------------------------------
# Ghép output theo schema day24-l3a-output-v2
# --------------------------------------------------------------------------------------
def build_output(ctx: CaseContext, f: Finding) -> dict[str, Any]:
    refs = [ctx.refs[key] for key in dict.fromkeys(f.cite) if key in ctx.refs]
    lines = [{**line, "amount_brl": round(line["amount_brl"], 2)} for line in f.refund_lines]
    entity_keys = ("order_ids", "item_ids", "seller_ids", "payment_references", "shipment_ids")
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": ctx.cid,
        "assessment": {"primary_issue": f.primary_issue, "case_status": f.case_status,
                       "confidence": f.confidence},
        "affected_entities": {k: list(dict.fromkeys(f.entities.get(k, []))) for k in entity_keys},
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": f.cause, "rank": 1}],
            "responsible_parties": f.parties,
        },
        "evidence_refs": refs,
        "data_conflicts": f.conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": round(sum(line["amount_brl"] for line in lines), 2),
            "refund_lines": lines,
        },
        "resolution_actions": list(dict.fromkeys(f.actions)),
    }


# --------------------------------------------------------------------------------------
# Verifier: không gọi tool, chỉ kiểm invariant; sai thì hạ cấp, không "sửa cho đẹp".
# --------------------------------------------------------------------------------------
def verify(ctx: CaseContext, output: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    assessment = output["assessment"]
    money = output["financial_resolution"]
    total = round(sum(line["amount_brl"] for line in money["refund_lines"]), 2)
    if total != round(money["recommended_refund_brl"], 2):
        problems.append("REFUND_TOTAL_MISMATCH")
    if assessment["case_status"] == "no_action" and money["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if assessment["case_status"] == "action_required" and not output["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if assessment["primary_issue"] == "insufficient_evidence" and (
        money["recommended_refund_brl"] > 0 or assessment["confidence"] > 0.5
    ):
        problems.append("INSUFFICIENT_EVIDENCE_NOT_LOW")
    received = set(ctx.refs.values())  # chỉ ref nhận được từ gateway trong case này
    if any(ref not in received for ref in output["evidence_refs"]):
        problems.append("UNKNOWN_EVIDENCE_REF")
    if assessment["primary_issue"] != "insufficient_evidence" and not output["evidence_refs"]:
        problems.append("CONCLUSION_WITHOUT_EVIDENCE")
    if not 0 <= assessment["confidence"] <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    return problems


def downgrade(ctx: CaseContext, output: dict[str, Any], problems: list[str]) -> dict[str, Any]:
    """Verifier không tin kết luận: giữ evidence thật đã trích dẫn, bỏ tiền hoàn, chờ người xem."""
    keys = [k for k, ref in ctx.refs.items() if ref in output["evidence_refs"]]
    finding = insufficient(problems[0], keys)
    finding.entities = output["affected_entities"]
    return build_output(ctx, finding)


# --------------------------------------------------------------------------------------
# Điểm vào mà CLI gọi cho từng case
# --------------------------------------------------------------------------------------
async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    ctx = CaseContext(case, gateway, trace)
    finding = await investigate(ctx)
    if ctx.missing and finding.primary_issue != "insufficient_evidence":
        finding = insufficient("SOURCE_UNAVAILABLE", finding.cite, finding.entities)
    output = build_output(ctx, finding)

    problems = verify(ctx, output)
    if problems:
        output = downgrade(ctx, output, problems)
    trace.emit(
        case_id=ctx.cid, event_type="verification_completed", actor="verifier",
        decision_code="PASS" if not problems else f"DOWNGRADED_{problems[0]}"[:80],
        evidence_refs=output["evidence_refs"][:20] or None,
        attributes={"primary_issue": output["assessment"]["primary_issue"],
                    "missing_sources": len(ctx.missing)},
    )
    return output
