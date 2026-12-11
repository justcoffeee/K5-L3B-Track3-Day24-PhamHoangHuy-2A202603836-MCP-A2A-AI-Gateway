"""Pure business rules for the L3A workflow: no I/O, no gateway, easy to test.

Every rule here mirrors a ``get_policy`` answer (refund, late_delivery, refund_sla, payments,
data_sources). The agents in ``workflow.py`` fetch the evidence and the policy; this module only
turns evidence dicts into findings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

CENT = Decimal("0.01")


def money(value: Any) -> Decimal:
    """Exact 2-decimal money; floats go through ``str`` so 0.1 stays 0.10."""
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "").replace(" ", "T"))


def calendar_day(value: str | None) -> date | None:
    parsed = parse_ts(value)
    return parsed.date() if parsed else None


def dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))


# --------------------------------------------------------------------------------------------
# What the customer says. Only a hint: it breaks ties and never replaces evidence.
# --------------------------------------------------------------------------------------------

CLAIM_PATTERNS: dict[str, re.Pattern[str]] = {
    "late": re.compile(r"\blate\b|after the promised|promised date|compensation", re.I),
    "not_received": re.compile(r"never received|did not receive|didn't receive", re.I),
    "multi_charge": re.compile(
        r"twice|same charge|double charge|more than one charge|several payments", re.I
    ),
    "amount": re.compile(
        r"more than the price|does not match|amount taken|something is wrong with the payment",
        re.I,
    ),
}


def read_claims(message: str) -> set[str]:
    return {name for name, pattern in CLAIM_PATTERNS.items() if pattern.search(message)}


# --------------------------------------------------------------------------------------------
# Order / items
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ItemsSummary:
    item_ids: list[str]
    seller_ids: list[str]
    price_total: Decimal
    freight_total: Decimal
    latest_shipping_limit: datetime | None

    @property
    def order_value(self) -> Decimal:
        return self.price_total + self.freight_total


def summarize_items(items_data: dict[str, Any]) -> ItemsSummary:
    items = items_data.get("items") or []
    limits = [parse_ts(i.get("shipping_limit_date")) for i in items]
    limits = [x for x in limits if x]
    return ItemsSummary(
        item_ids=dedupe([i["item_id"] for i in items]),
        seller_ids=dedupe([i.get("seller_id") for i in items]),
        price_total=sum((money(i.get("price", 0)) for i in items), Decimal("0")),
        freight_total=sum((money(i.get("freight_value", 0)) for i in items), Decimal("0")),
        latest_shipping_limit=max(limits) if limits else None,
    )


# --------------------------------------------------------------------------------------------
# Payments (policy topic ``payments`` and ``refund``)
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RefundLine:
    reason_code: str
    amount: Decimal
    entity_id: str | None


@dataclass
class PaymentFindings:
    kind: str  # none | split | duplicate | mismatch | short | absent
    captured_total: Decimal
    payment_refs: list[str]
    lines: list[RefundLine] = field(default_factory=list)


def captured_payments(payments_data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = [p for p in payments_data.get("payments") or [] if p.get("status") == "captured"]
    return sorted(rows, key=lambda p: (p.get("payment_sequential", 0), p.get("captured_at", "")))


def analyze_payments(payments_data: dict[str, Any], order_value: Decimal | None) -> PaymentFindings:
    """Classify the captures of one order. ``order_value`` is items price + freight."""
    rows = captured_payments(payments_data)
    refs = dedupe([p["payment_reference"] for p in rows])
    total = sum((money(p["payment_value"]) for p in rows), Decimal("0"))
    if not rows:
        return PaymentFindings("absent", total, refs)

    # duplicate_capture: same authorization_id and the same amount -> refund the later copies.
    groups: dict[tuple[str, Decimal], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["authorization_id"], money(row["payment_value"])), []).append(row)
    duplicates = [extra for group in groups.values() for extra in group[1:]]
    if duplicates:
        lines = [
            RefundLine("DUPLICATE_CAPTURE", money(d["payment_value"]), d["payment_reference"])
            for d in duplicates
        ]
        return PaymentFindings("duplicate", total, refs, lines)

    if order_value is None:
        return PaymentFindings("none", total, refs)
    if total > order_value:  # overcharge: refund the difference
        last = rows[-1]["payment_reference"]
        line = RefundLine("OVERCHARGE_DIFFERENCE", total - order_value, last)
        return PaymentFindings("mismatch", total, refs, [line])
    if total < order_value:
        return PaymentFindings("short", total, refs)
    return PaymentFindings("split" if len(rows) > 1 else "none", total, refs)


# --------------------------------------------------------------------------------------------
# Delivery (policy topics ``late_delivery`` and ``data_sources``)
# --------------------------------------------------------------------------------------------


@dataclass
class DeliveryFindings:
    assessable: bool  # False when the delivery date is unknown
    late: bool
    delivered_at: str | None  # the authoritative value (carrier tracking wins)
    estimated_at: str | None
    seller_fault: bool | None  # None when the handover time or the limit is unknown
    conflicts: list[dict[str, Any]] = field(default_factory=list)


def analyze_delivery(
    order: dict[str, Any], shipment: dict[str, Any], items: ItemsSummary
) -> DeliveryFindings:
    shipment_found = shipment.get("found", True) is not False
    ship_delivered = shipment.get("delivered_at") if shipment_found else None
    order_delivered = order.get("order_delivered_customer_date")

    conflicts: list[dict[str, Any]] = []
    if ship_delivered and order_delivered and ship_delivered != order_delivered:
        # data_sources: carrier tracking (shipment) is authoritative over the order record.
        conflicts.append({
            "field": "delivered_at",
            "sources": ["order", "shipment"],
            "selected_source": "shipment",
            "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
        })
    delivered = ship_delivered or order_delivered
    estimated = (shipment.get("estimated_delivery_date") if shipment_found else None) or order.get(
        "order_estimated_delivery_date"
    )
    if not delivered or not estimated:
        return DeliveryFindings(False, False, delivered, estimated, None, conflicts)

    # Late is judged on calendar days; the handover check below compares the full timestamp.
    late = calendar_day(delivered) > calendar_day(estimated)
    handed = parse_ts(
        (shipment.get("handed_to_carrier_at") if shipment_found else None)
        or order.get("order_delivered_carrier_date")
    )
    limit = items.latest_shipping_limit or (
        parse_ts(shipment.get("shipping_limit_date")) if shipment_found else None
    )
    seller_fault = (handed > limit) if (handed and limit) else None
    return DeliveryFindings(True, late, delivered, estimated, seller_fault, conflicts)


# --------------------------------------------------------------------------------------------
# Refund records (policy topic ``refund_sla``)
# --------------------------------------------------------------------------------------------


def refund_within_sla(refund: dict[str, Any], received_at: str) -> bool:
    expected, received = parse_ts(refund.get("expected_by")), parse_ts(received_at)
    return bool(expected and received and received <= expected)
