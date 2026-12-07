"""Versioned price book — turns metered units into an attributed cost.

WHAT THIS IS: cost *attribution*. It answers "which step in this pipeline is
expensive, and why" by pricing the units each step reported consuming.

WHAT THIS IS NOT: a bill. It deliberately does not model Savings Plans,
committed-use discounts, the free tier, cross-AZ data transfer, or per-account
negotiated rates. The published us-east-1 on-demand rates below will therefore
differ from an invoice — usually by being higher. Reconciling against Cost
Explorer is a separate, validation-only exercise; using Cost Explorer as the
per-step SOURCE does not work, because it is too coarse (no step grain) and lags
by up to a day.

TWO RULES THAT KEEP THIS HONEST:

1. **The version travels with the number.** Every response stamps
   :data:`PRICE_BOOK_VERSION`. A figure whose basis is unnamed cannot be
   reproduced or disputed, and a silent rate update would rewrite history.
   Because rows store units and pricing happens here on read, correcting a rate
   reprices the past *visibly* rather than invisibly.

2. **Unpriced is not free.** A metered unit with no entry here is reported as
   metered-but-unpriced, never as ``0.0``. A zero reads as "this service costs
   nothing", which is the single most misleading thing a cost view can say.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

__all__ = [
    "PRICE_BOOK_REGION",
    "PRICE_BOOK_VERSION",
    "PriceBookEntry",
    "price_for",
    "price_units",
]

#: Bump when ANY rate below changes. Stamped on every priced response so a
#: number can always be traced back to the rates that produced it.
PRICE_BOOK_VERSION = "2026-08-31"

#: The region these published on-demand rates are taken from. Other regions
#: differ, so a deployment elsewhere will see attribution that is directionally
#: right but not rate-exact — stated here rather than left for a reader to
#: assume it is universal.
PRICE_BOOK_REGION = "us-east-1"

#: ``(service, unit) -> USD per unit``. Decimal, not float: money arithmetic on
#: binary floats accumulates error, and a cost total summed over thousands of
#: steps is exactly where that shows up.
#:
#: Resource-specific rates (e.g. per Bedrock model) are keyed by
#: ``(service, unit, resource)`` in :data:`_RESOURCE_RATES` and take precedence.
_RATES: dict[tuple[str, str], Decimal] = {
    # Lambda, arm64 on-demand.
    ("aws-lambda", "gb-second"): Decimal("0.0000133334"),
    ("aws-lambda", "request"): Decimal("0.0000002"),
    # Fargate, ARM (Graviton) on-demand. Published as $0.03238 per vCPU-hour
    # and $0.00356 per GB-hour (AWS Pricing API, usagetypes
    # USE1-Fargate-ARM-vCPU-Hours / USE1-Fargate-ARM-GB-Hours), divided by 3600
    # to per-second so the quantity a node measures needs no unit conversion.
    #
    # Fargate charges vCPU and memory SEPARATELY, unlike Lambda's single
    # GB-second, so a container step reports two compute meters rather than one.
    ("aws-fargate", "vcpu-second"): Decimal("0.0000089944"),
    ("aws-fargate", "gb-second"): Decimal("0.0000009889"),
    # AWS Batch on EC2 GPU instances (aws_batch node tier). Batch is free; the
    # instance-hour is the cost, and the GPU is what the tier is bought for, so
    # the GPU-second carries the whole price: g4dn.xlarge on-demand us-east-1
    # ($0.526/h, one T4) / 3600. The job's vCPU- and GB-seconds are recorded but
    # deliberately UNPRICED so one instance-hour is not counted three times.
    # Spot capacity is cheaper; this is the on-demand ceiling.
    ("aws-batch-ec2", "gpu-second"): Decimal("0.0001461111"),
    # Step Functions Standard workflows.
    ("aws-states", "state-transition"): Decimal("0.000025"),
    # S3 Standard requests (storage itself is a bucket-level cost, not per-step).
    ("aws-s3", "put-request"): Decimal("0.000005"),
    ("aws-s3", "get-request"): Decimal("0.0000004"),
    # MediaConvert basic tier, per output minute.
    ("mediaconvert", "minute-sd"): Decimal("0.0075"),
    ("mediaconvert", "minute-hd"): Decimal("0.0150"),
    ("mediaconvert", "minute-uhd"): Decimal("0.0300"),
    # Transcribe batch, per audio second.
    ("transcribe", "second"): Decimal("0.0004"),
    # Rekognition image analysis, per image (first tier).
    ("rekognition", "image"): Decimal("0.001"),
    # Polly standard, per character.
    ("polly", "character"): Decimal("0.000004"),
    # Translate, per character.
    ("translate", "character"): Decimal("0.000015"),
}

#: ``(service, unit, resource) -> USD per unit``. Bedrock is per-model, so a
#: single ``("bedrock", "input-token")`` rate would be meaningless — the spread
#: between models is more than an order of magnitude. A model absent here is
#: reported unpriced rather than charged at some other model's rate.
_RESOURCE_RATES: dict[tuple[str, str, str], Decimal] = {
    (
        "bedrock",
        "input-token",
        "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
    ): Decimal("0.000003"),
    (
        "bedrock",
        "output-token",
        "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
    ): Decimal("0.000015"),
    ("bedrock", "input-token", "amazon.titan-embed-text-v2:0"): Decimal("0.00000002"),
}


class PriceBookEntry:
    """One priced (or deliberately unpriced) metered unit.

    ``cost_usd`` is ``None`` — not ``0`` — when no rate is known. Callers must
    surface that as "metered, unpriced"; treating it as zero would let an
    expensive unpriced service disappear from a cost view entirely.
    """

    __slots__ = ("cost_usd", "quantity", "resource", "service", "source", "unit")

    def __init__(
        self,
        *,
        service: str,
        unit: str,
        quantity: float,
        resource: str | None,
        source: str,
        cost_usd: Decimal | None,
    ) -> None:
        self.service = service
        self.unit = unit
        self.quantity = quantity
        self.resource = resource
        self.source = source
        self.cost_usd = cost_usd

    @property
    def priced(self) -> bool:
        """True when a rate was found for this unit."""
        return self.cost_usd is not None

    def to_dict(self) -> dict[str, Any]:
        """Wire form. ``cost_usd`` stays null when unpriced."""
        record: dict[str, Any] = {
            "service": self.service,
            "unit": self.unit,
            "quantity": self.quantity,
            "source": self.source,
            "cost_usd": float(self.cost_usd) if self.cost_usd is not None else None,
        }
        if self.resource:
            record["resource"] = self.resource
        return record


def price_for(service: str, unit: str, resource: str | None = None) -> Decimal | None:
    """USD per unit, or ``None`` when this book has no rate.

    A resource-specific rate wins over the generic one. When a resource is given
    but unknown, the generic rate is NOT used as a fallback for services that are
    priced per resource — see :func:`_is_resource_priced`. Charging an unknown
    Bedrock model at some default rate would produce a confident wrong number.
    """
    if resource:
        specific = _RESOURCE_RATES.get((service, unit, resource))
        if specific is not None:
            return specific
    if _is_resource_priced(service):
        return None
    return _RATES.get((service, unit))


def _is_resource_priced(service: str) -> bool:
    """True when this service's rates are only meaningful per resource."""
    return any(key[0] == service for key in _RESOURCE_RATES)


def price_units(units: list[dict[str, Any]] | None) -> tuple[list[PriceBookEntry], Decimal, bool]:
    """Price a step's metered units.

    Returns ``(entries, total_usd, complete)``. ``complete`` is False when ANY
    unit could not be priced — the total is then a LOWER BOUND, and the caller
    must say so rather than presenting it as the cost.

    Malformed records are skipped rather than raising: a cost view is a
    read-only lens, and one bad row must not take the whole execution's view
    down with it.
    """
    entries: list[PriceBookEntry] = []
    total = Decimal("0")
    complete = True

    for record in units or []:
        if not isinstance(record, dict):
            complete = False
            continue
        service = str(record.get("service") or "")
        unit = str(record.get("unit") or "")
        if not service or not unit:
            complete = False
            continue
        try:
            quantity = float(record.get("quantity") or 0)
        except (TypeError, ValueError):
            complete = False
            continue
        if quantity <= 0:
            continue

        resource = record.get("resource") or None
        rate = price_for(service, unit, resource)
        cost = None if rate is None else rate * Decimal(str(quantity))
        if cost is None:
            complete = False
        else:
            total += cost

        entries.append(
            PriceBookEntry(
                service=service,
                unit=unit,
                quantity=quantity,
                resource=str(resource) if resource else None,
                source=str(record.get("source") or "reported"),
                cost_usd=cost,
            )
        )

    return entries, total, complete
