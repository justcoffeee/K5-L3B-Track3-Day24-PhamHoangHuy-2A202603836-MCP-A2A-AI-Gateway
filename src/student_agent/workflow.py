"""L3A multi-agent workflow: coordinator + specialist agents + verifier.

Each agent owns one slice of the evidence (``Order/Item``, ``Payment``, ``Shipment``,
``Refund``, ``Policy``). The coordinator routes by what the *evidence* says and uses the
customer's wording only as a hint. The verifier cannot call tools: it only checks the draft.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .analysis import (
    DeliveryFindings,
    ItemsSummary,
    PaymentFindings,
    RefundLine,
    analyze_delivery,
    analyze_payments,
    dedupe,
    money,
    read_claims,
    refund_within_sla,
    summarize_items,
)
from .resilience import ResilientGateway
from .trace import TraceWriter

CONFIDENCE_CLEAR = 0.95
CONFIDENCE_ABSENT = 0.4  # insufficient_evidence must stay a low-confidence answer
CONFIDENCE_WITHOUT_POLICY = 0.7  # multiplier when get_policy stayed unreachable
ESCALATE = "ESCALATE_TO_MANUAL_REVIEW"


@dataclass
class Draft:
    """What the specialists concluded, before it is rendered into the output schema."""

    issue: str
    status: str  # action_required | no_action | needs_investigation
    confidence: float
    causes: list[str]
    parties: list[tuple[str, str | None]]
    lines: list[RefundLine] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    cite: list[str] = field(default_factory=list)  # evidence keys, see Context.evidence
    policy_topics: list[str] = field(default_factory=list)
    order_ids: list[str] = field(default_factory=list)
    item_ids: list[str] = field(default_factory=list)
    seller_ids: list[str] = field(default_factory=list)
    payment_refs: list[str] = field(default_factory=list)
    shipment_ids: list[str] = field(default_factory=list)


class Context:
    """Per-case state shared by the agents: gateway, trace, and every evidence received."""

    def __init__(self, case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter):
        self.case = case
        self.case_id: str = case["case_id"]
        refs = case.get("referenced_order_ids") or []
        self.order_id: str | None = refs[0] if refs else None
        self.gateway = gateway
        self.trace = trace
        self.evidence: dict[str, dict[str, Any]] = {}  # key -> evidence envelope
        self.captured_total: Decimal | None = None  # set once payments were read

    # -- trace helpers ------------------------------------------------------------------
    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.case_id, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str, **attributes: str | int | float | bool | None) -> None:
        self.trace.emit(case_id=self.case_id, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code, attributes=attributes or None)

    def consumed(self, agent: str, tool: str, evidence: dict[str, Any]) -> None:
        self.trace.emit(case_id=self.case_id, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[evidence["evidence_ref"]])

    # -- evidence access ----------------------------------------------------------------
    async def fetch(self, agent: str, tool: str, **args: str) -> dict[str, Any]:
        """Call one tool. A failure that survives the retries raises ``GatewayError``: the CLI
        then reports the case as ``insufficient_evidence`` instead of guessing."""
        evidence = await self.gateway.call(tool, case_id=self.case_id, **args)
        self.evidence[tool] = evidence
        self.consumed(agent, tool, evidence)
        return evidence

    @property
    def received_refs(self) -> set[str]:
        return {e["evidence_ref"] for e in self.evidence.values()}

    def refs_for(self, keys: list[str]) -> list[str]:
        return dedupe([self.evidence[k]["evidence_ref"] for k in keys if k in self.evidence])


# --------------------------------------------------------------------------------------------
# Specialist agents
# --------------------------------------------------------------------------------------------


async def order_agent(ctx: Context) -> tuple[dict[str, Any], ItemsSummary | None]:
    """Order/Item agent: does the order exist, what state is it in, what was bought."""
    assert ctx.order_id
    ctx.assign("order-agent", "LOOKUP_ORDER")
    order = (await ctx.fetch("order-agent", "get_order", order_id=ctx.order_id))["data"]
    if order.get("found", True) is False:
        ctx.handoff("order-agent", "ORDER_NOT_FOUND")
        return order, None
    items = (await ctx.fetch("order-agent", "get_order_items", order_id=ctx.order_id))["data"]
    summary = summarize_items(items)
    ctx.handoff("order-agent", "ORDER_FOUND", order_status=order.get("order_status"),
                item_count=len(summary.item_ids))
    return order, summary


async def payment_agent(ctx: Context, items: ItemsSummary | None) -> PaymentFindings:
    """Payment agent: what was captured, and is it duplicate, split or above the order value."""
    assert ctx.order_id
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    data = (await ctx.fetch("payment-agent", "get_payments", order_id=ctx.order_id))["data"]
    findings = analyze_payments(data, items.order_value if items else None)
    ctx.captured_total = findings.captured_total
    ctx.handoff("payment-agent", f"PAYMENT_{findings.kind.upper()}",
                captured_brl=float(findings.captured_total), captures=len(findings.payment_refs))
    return findings


async def shipment_agent(
    ctx: Context, order: dict[str, Any], items: ItemsSummary
) -> tuple[DeliveryFindings, dict[str, Any]]:
    """Shipment agent: delivered when, handed to the carrier when, late and whose fault."""
    assert ctx.order_id
    ctx.assign("shipment-agent", "CHECK_DELIVERY")
    shipment = (await ctx.fetch("shipment-agent", "get_shipment", order_id=ctx.order_id))["data"]
    findings = analyze_delivery(order, shipment, items)
    ctx.handoff("shipment-agent", "DELIVERY_LATE" if findings.late else "DELIVERY_ON_TIME",
                assessable=findings.assessable, conflicts=len(findings.conflicts))
    return findings, shipment


async def refund_agent(ctx: Context) -> list[dict[str, Any]]:
    """Refund agent: is a refund already in flight, and did it fail."""
    assert ctx.order_id
    ctx.assign("refund-agent", "CHECK_REFUNDS")
    data = (await ctx.fetch("refund-agent", "get_refunds", order_id=ctx.order_id))["data"]
    refunds = data.get("refunds") or []
    ctx.handoff("refund-agent", "REFUNDS_FOUND" if refunds else "NO_REFUND_RECORD",
                refunds=len(refunds))
    return refunds


async def policy_agent(ctx: Context, draft: Draft) -> None:
    """Policy agent: fetch the rule behind the conclusion. A missing policy lowers confidence
    instead of failing the case: the conclusion itself rests on order/payment/shipment evidence."""
    topics = dedupe(draft.policy_topics)
    if not topics:
        return
    ctx.assign("policy-agent", "LOOKUP_POLICY")
    missing = 0
    for topic in topics:
        outcome = await ctx.gateway.try_call("get_policy", case_id=ctx.case_id, topic=topic)
        if not outcome.ok or outcome.evidence is None:
            missing += 1
            continue
        key = f"policy:{topic}"
        ctx.evidence[key] = outcome.evidence
        ctx.consumed("policy-agent", "get_policy", outcome.evidence)
        draft.cite.append(key)
        ctx.trace.emit(case_id=ctx.case_id, event_type="policy_decided", actor="policy-agent",
                       decision_code=f"APPLY_{topic.upper()}",
                       evidence_refs=[outcome.evidence["evidence_ref"]])
    if missing:
        draft.confidence = round(draft.confidence * CONFIDENCE_WITHOUT_POLICY, 2)
    ctx.handoff("policy-agent", "POLICY_APPLIED" if not missing else "POLICY_PARTIAL",
                topics=len(topics), missing=missing)


# --------------------------------------------------------------------------------------------
# Coordinator reasoning: evidence -> draft
# --------------------------------------------------------------------------------------------


def draft_not_found(ctx: Context) -> Draft:
    return Draft(
        issue="insufficient_evidence", status="needs_investigation", confidence=CONFIDENCE_ABSENT,
        causes=["ORDER_NOT_FOUND"], parties=[("unknown", None)], actions=[ESCALATE],
        cite=["get_order", "get_payments"], order_ids=[ctx.order_id] if ctx.order_id else [],
    )


def draft_refund(
    ctx: Context, refunds: list[dict[str, Any]], order_id: str
) -> Draft:
    """A refund record exists: refund_failed beats refund_pending (policy refund_sla)."""
    failed = [r for r in refunds if r.get("status") == "failed"]
    if failed:
        lines = [RefundLine("FAILED_REFUND_REISSUE", money(r["amount"]), r["refund_id"])
                 for r in failed]
        reasons = dedupe([r.get("failure_reason", "").upper() for r in failed])
        return Draft(
            issue="refund_failed", status="action_required", confidence=CONFIDENCE_CLEAR,
            causes=["REFUND_FAILED_BY_PAYMENT_PROVIDER", *reasons][:5],
            parties=[("payment_provider", None)], lines=lines,
            actions=["REISSUE_FAILED_REFUND"], cite=["get_refunds"],
            policy_topics=["refund_sla"], order_ids=[order_id],
            payment_refs=dedupe([r["payment_reference"] for r in failed]),
        )
    pending = [r for r in refunds if r.get("status") == "pending"]
    if pending:
        within = all(refund_within_sla(r, ctx.case["received_at"]) for r in pending)
        return Draft(
            issue="refund_pending",
            status="no_action" if within else "needs_investigation",
            confidence=CONFIDENCE_CLEAR if within else 0.6,
            causes=["REFUND_PENDING_WITHIN_SLA" if within else "REFUND_PENDING_PAST_SLA"],
            parties=[("platform", None)],
            actions=["NOTIFY_CUSTOMER_REFUND_ETA"] if within else [ESCALATE],
            cite=["get_refunds"], policy_topics=["refund_sla"], order_ids=[order_id],
            payment_refs=dedupe([r["payment_reference"] for r in pending]),
        )
    # Only completed/other refunds: nothing further is owed, but we cannot call it a claim.
    return Draft(
        issue="insufficient_evidence", status="needs_investigation", confidence=0.4,
        causes=["REFUND_STATUS_UNRECOGNISED"], parties=[("unknown", None)], actions=[ESCALATE],
        cite=["get_refunds"], policy_topics=["refund_sla"], order_ids=[order_id],
    )


def draft_paid_order(
    ctx: Context, order: dict[str, Any], items: ItemsSummary, pay: PaymentFindings, order_id: str
) -> Draft:
    """Canceled or unavailable order: policy refund -> refund the full amount captured."""
    status = order["order_status"]
    if pay.captured_total <= 0:
        return Draft(
            issue="unsupported_claim", status="no_action", confidence=0.9,
            causes=["NO_CAPTURE_FOR_ORDER"], parties=[("customer", None)],
            actions=["REJECT_UNSUPPORTED_CLAIM"], cite=["get_order", "get_payments"],
            policy_topics=["refund"], order_ids=[order_id],
        )
    canceled = status == "canceled"
    reason = "CANCELED_ORDER_REFUND" if canceled else "UNAVAILABLE_ORDER_REFUND"
    draft = Draft(
        issue="canceled_order_paid" if canceled else "unavailable_order_paid",
        status="action_required", confidence=CONFIDENCE_CLEAR,
        causes=["CANCELED_ORDER_PAYMENT_CAPTURED" if canceled
                else "ORDER_UNAVAILABLE_PAYMENT_CAPTURED"],
        parties=[("platform", None)],
        lines=[RefundLine(reason, pay.captured_total, order_id)],
        actions=["REFUND_FULL_CAPTURED_AMOUNT"],
        cite=["get_order", "get_payments"] if canceled
        else ["get_order", "get_order_items", "get_payments"],
        policy_topics=["refund"], order_ids=[order_id], payment_refs=pay.payment_refs,
    )
    if not canceled:  # the item list is cited, so its entities may be reported
        draft.item_ids, draft.seller_ids = items.item_ids, items.seller_ids
    return draft


def draft_delivered_order(
    ctx: Context, items: ItemsSummary, pay: PaymentFindings, delivery: DeliveryFindings,
    shipment: dict[str, Any], order_id: str,
) -> Draft:
    """Delivered (or in-flight) order: payment anomaly, late delivery, benign split, or a claim
    the evidence contradicts. When both a payment anomaly and a late delivery exist, the
    customer's wording decides which one to lead with."""
    claims = read_claims(ctx.case["customer_message"])
    carrier_id = shipment.get("carrier_id")
    shipment_ids = [shipment["shipment_id"]] if shipment.get("shipment_id") else []
    conflicts = delivery.conflicts
    topics_extra = ["data_sources"] if conflicts else []

    payment_anomaly = pay.kind in ("duplicate", "mismatch")
    late_anomaly = delivery.assessable and delivery.late
    lead_with_late = late_anomaly and ("late" in claims or not payment_anomaly)

    if payment_anomaly and not lead_with_late:
        dup = pay.kind == "duplicate"
        return Draft(
            issue="duplicate_charge" if dup else "payment_mismatch",
            status="action_required", confidence=CONFIDENCE_CLEAR,
            causes=["DUPLICATE_CAPTURE_SAME_AUTHORIZATION" if dup
                    else "PAYMENT_TOTAL_EXCEEDS_ORDER_VALUE"],
            parties=[("payment_provider", None)], lines=pay.lines,
            actions=["REFUND_DUPLICATE_CAPTURE" if dup else "REFUND_OVERCHARGE_DIFFERENCE"],
            cite=["get_payments"] if dup else ["get_payments", "get_order_items"],
            policy_topics=["payments"], order_ids=[order_id], payment_refs=pay.payment_refs,
            conflicts=[],
        )

    if late_anomaly:
        if delivery.seller_fault is None:
            return Draft(
                issue="insufficient_evidence", status="needs_investigation",
                confidence=CONFIDENCE_ABSENT, causes=["HANDOVER_TIME_UNKNOWN"],
                parties=[("unknown", None)], actions=[ESCALATE],
                cite=["get_order", "get_order_items", "get_shipment"],
                policy_topics=["late_delivery", *topics_extra], order_ids=[order_id],
                conflicts=conflicts,
            )
        seller = delivery.seller_fault
        # late_delivery policy: compensation is the total freight_value of the order.
        return Draft(
            issue="late_delivery_seller" if seller else "late_delivery_logistics",
            status="action_required", confidence=0.9 if conflicts else CONFIDENCE_CLEAR,
            causes=["SELLER_HANDOVER_AFTER_SHIPPING_LIMIT" if seller else "CARRIER_TRANSIT_DELAY"],
            parties=[("seller", s) for s in items.seller_ids] if seller
            else [("logistics_provider", carrier_id)],
            lines=[RefundLine("LATE_DELIVERY_FREIGHT", items.freight_total, order_id)],
            actions=["REFUND_FREIGHT_VALUE"],
            cite=["get_order", "get_order_items", "get_shipment"],
            policy_topics=["late_delivery", *topics_extra], order_ids=[order_id],
            item_ids=items.item_ids, seller_ids=items.seller_ids, shipment_ids=shipment_ids,
            conflicts=conflicts,
        )

    if pay.kind == "split":  # several captures whose sum equals items + freight
        return Draft(
            issue="valid_split_payment", status="no_action", confidence=0.9,
            causes=["SPLIT_PAYMENT_SUM_MATCHES_ORDER_VALUE"], parties=[("unknown", None)],
            actions=["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"], cite=["get_payments", "get_order_items"],
            policy_topics=["payments"], order_ids=[order_id], payment_refs=pay.payment_refs,
        )

    # Nothing anomalous: the evidence says the opposite of what the customer claims.
    topic = "late_delivery" if claims & {"late", "not_received"} else "payments"
    return Draft(
        issue="unsupported_claim", status="no_action",
        confidence=0.9 if delivery.assessable else 0.7,
        causes=["CLAIM_CONTRADICTED_BY_EVIDENCE"], parties=[("customer", None)],
        actions=["REJECT_UNSUPPORTED_CLAIM"], cite=["get_order", "get_shipment"],
        policy_topics=[topic, *topics_extra], order_ids=[order_id], shipment_ids=shipment_ids,
        conflicts=conflicts,
    )


# --------------------------------------------------------------------------------------------
# Output + verifier
# --------------------------------------------------------------------------------------------


def render(ctx: Context, draft: Draft) -> dict[str, Any]:
    lines = [
        {"reason_code": ln.reason_code, "amount_brl": float(ln.amount), "entity_id": ln.entity_id}
        for ln in draft.lines
    ]
    total = sum((ln.amount for ln in draft.lines), Decimal("0"))
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": ctx.case_id,
        "assessment": {
            "primary_issue": draft.issue, "case_status": draft.status,
            "confidence": round(draft.confidence, 2),
        },
        "affected_entities": {
            "order_ids": dedupe(draft.order_ids), "item_ids": dedupe(draft.item_ids),
            "seller_ids": dedupe(draft.seller_ids),
            "payment_references": dedupe(draft.payment_refs),
            "shipment_ids": dedupe(draft.shipment_ids),
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": c, "rank": i + 1} for i, c in enumerate(draft.causes)],
            "responsible_parties": [{"party_type": t, "party_id": p} for t, p in draft.parties],
        },
        "evidence_refs": ctx.refs_for(draft.cite)[:30],
        "data_conflicts": draft.conflicts,
        "financial_resolution": {
            "currency": "BRL", "recommended_refund_brl": float(total), "refund_lines": lines,
        },
        "resolution_actions": dedupe(draft.actions),
    }


def verify(ctx: Context, output: dict[str, Any]) -> list[str]:
    """Verifier: return the invariants the draft breaks (empty list = PASS)."""
    broken: list[str] = []
    assessment = output["assessment"]
    money_part = output["financial_resolution"]
    line_sum = sum((money(ln["amount_brl"]) for ln in money_part["refund_lines"]), Decimal("0"))
    refund = money(money_part["recommended_refund_brl"])

    if line_sum != refund:
        broken.append("REFUND_LINES_SUM_MISMATCH")
    if assessment["case_status"] == "no_action" and refund != 0:
        broken.append("NO_ACTION_WITH_REFUND")
    if assessment["case_status"] == "action_required" and not output["resolution_actions"]:
        broken.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if assessment["case_status"] == "action_required" and refund <= 0:
        broken.append("ACTION_REQUIRED_WITHOUT_REFUND")
    if assessment["primary_issue"] == "insufficient_evidence" and (
        refund != 0 or assessment["confidence"] > 0.5
    ):
        broken.append("INSUFFICIENT_EVIDENCE_NOT_LOW_CONFIDENCE")
    if not 0 <= assessment["confidence"] <= 1:
        broken.append("CONFIDENCE_OUT_OF_RANGE")
    if not set(output["evidence_refs"]) <= ctx.received_refs:
        broken.append("CITED_REF_NOT_RECEIVED_IN_CASE")
    if set(output["affected_entities"]["order_ids"]) - {ctx.order_id}:
        broken.append("ENTITY_NOT_IN_CASE")
    if ctx.captured_total is not None and refund > ctx.captured_total:
        broken.append("REFUND_EXCEEDS_CAPTURED")
    return broken


def downgrade(output: dict[str, Any]) -> dict[str, Any]:
    """A failed check never gets 'fixed': keep the evidence, drop the money, ask a human."""
    output["assessment"]["case_status"] = "needs_investigation"
    output["assessment"]["confidence"] = min(output["assessment"]["confidence"], 0.4)
    output["financial_resolution"] = {"currency": "BRL", "recommended_refund_brl": 0.0,
                                      "refund_lines": []}
    output["resolution_actions"] = [ESCALATE]
    return output


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    ctx = Context(case, gateway, trace)

    if ctx.order_id is None:  # nothing to look up: say so, cite nothing
        draft = Draft(
            issue="insufficient_evidence", status="needs_investigation",
            confidence=CONFIDENCE_ABSENT, causes=["NO_ORDER_REFERENCED"],
            parties=[("unknown", None)], actions=[ESCALATE],
        )
    else:
        order_id = ctx.order_id
        order, items = await order_agent(ctx)
        if items is None:  # absence of the order is itself evidence
            await payment_agent(ctx, None)
            draft = draft_not_found(ctx)
        elif order.get("order_status") in ("canceled", "unavailable"):
            refunds = await refund_agent(ctx)
            if refunds:
                draft = draft_refund(ctx, refunds, order_id)
            else:
                pay = await payment_agent(ctx, items)
                draft = draft_paid_order(ctx, order, items, pay, order_id)
        else:
            pay = await payment_agent(ctx, items)
            delivery, shipment = await shipment_agent(ctx, order, items)
            draft = draft_delivered_order(ctx, items, pay, delivery, shipment, order_id)
        await policy_agent(ctx, draft)

    ctx.assign("verifier", "VERIFY_DRAFT")
    output = render(ctx, draft)
    broken = verify(ctx, output)
    if broken:
        output = downgrade(output)
    ctx.trace.emit(
        case_id=ctx.case_id, event_type="verification_completed", actor="verifier",
        decision_code="PASS" if not broken else f"DOWNGRADED_{broken[0]}"[:80],
        evidence_refs=output["evidence_refs"][:20],
        attributes={"checks_failed": len(broken)},
    )
    return output
