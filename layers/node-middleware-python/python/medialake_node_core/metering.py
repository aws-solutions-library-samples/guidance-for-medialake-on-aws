"""Per-step usage metering — the facts a cost figure is derived from.

The middleware records METERED UNITS, never dollars. That separation is the
whole design:

* **Units are facts.** "This run consumed 4.2 GB-seconds of Lambda and 1,830
  Bedrock input tokens" is true forever. It belongs on the immutable step row.
* **Prices are policy.** They change, they differ by region, they are discounted
  by Savings Plans and commitments. Baking a price into the row at write time
  would freeze a number that was only ever an estimate, and a later correction
  could not reach it without rewriting history.

So the row stores units and the read path prices them against a *named, versioned*
price book. A repricing then explains itself ("this figure uses price book
2026-07-01") instead of silently changing.

Two provenances are tracked, because they are not equally trustworthy:

* ``measured`` — the middleware timed or counted it itself. The Lambda compute
  meter is measured: it is derived from the handler's own wall clock, which is
  close to but NOT the platform's billed duration (that includes INIT and is
  reported only in the REPORT log line the function cannot read).
* ``reported`` — a node read the real number out of a service response (Bedrock
  token counts, MediaConvert output duration). This is the authoritative kind.

Nothing here computes money. See ``pipelines/domain/price_book.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = [
    "FARGATE_GB_SECOND",
    "FARGATE_SERVICE",
    "FARGATE_VCPU_SECOND",
    "LAMBDA_GB_SECOND",
    "LAMBDA_REQUEST",
    "LAMBDA_SERVICE",
    "CostMeter",
    "MeteredUnit",
    "batch_compute_meters",
    "fargate_compute_meters",
    "lambda_compute_meters",
]

#: Service + unit tokens for the compute meter every Lambda-backed node emits.
LAMBDA_SERVICE = "aws-lambda"
LAMBDA_GB_SECOND = "gb-second"
LAMBDA_REQUEST = "request"

#: Service + unit tokens for the container tier. A DISTINCT service token is
#: mandatory, not cosmetic: Fargate and Lambda are priced differently, so
#: emitting Fargate consumption under "aws-lambda" would look precise and price
#: the wrong resource. Fargate charges vCPU and memory separately, hence two
#: unit tokens and no per-request unit.
FARGATE_SERVICE = "aws-fargate"
FARGATE_VCPU_SECOND = "vcpu-second"
FARGATE_GB_SECOND = "gb-second"

#: AWS Batch on EC2 GPU instances (the ``aws_batch`` node tier). A third
#: distinct service token for the same reason as Fargate's: EC2 GPU capacity is
#: priced per instance-hour, of which the GPU is the dominant component, so the
#: meter carries the job's reserved vCPU, memory AND GPU seconds and the price
#: book prices the GPU-second (the vCPU/GB rows are attributed, unpriced
#: context). Under-reports like the others: instance launch and image pull are
#: not in the handler's wall time.
BATCH_SERVICE = "aws-batch-ec2"
BATCH_VCPU_SECOND = "vcpu-second"
BATCH_GB_SECOND = "gb-second"
BATCH_GPU_SECOND = "gpu-second"

#: Provenance values. ``measured`` is the middleware's own observation;
#: ``reported`` came from the service that did the work.
_MEASURED = "measured"
_REPORTED = "reported"


@dataclass(frozen=True)
class MeteredUnit:
    """One quantity of one billable unit consumed by a step.

    Attributes:
        service: Billing service token, e.g. ``"aws-lambda"``, ``"bedrock"``.
        unit: Unit token, e.g. ``"gb-second"``, ``"input-token"``, ``"minute"``.
        quantity: How many of ``unit`` were consumed. Never rounded here —
            rounding is a presentation concern and doing it at record time would
            lose small quantities entirely (a 20ms call is not zero).
        resource: Optional sub-identity the price may depend on, e.g. a Bedrock
            model id. Two records of the same service+unit for DIFFERENT
            resources must not be summed together, because they may not cost the
            same per unit.
        source: ``"measured"`` (middleware observation) or ``"reported"``
            (from the service's own response).
    """

    service: str
    unit: str
    quantity: float
    resource: str | None = None
    source: str = _REPORTED

    def key(self) -> tuple[str, str, str | None]:
        """Aggregation key — service, unit and resource, but NOT quantity."""
        return (self.service, self.unit, self.resource)

    def to_dict(self) -> dict[str, Any]:
        """Wire form. ``resource`` is omitted when absent rather than null."""
        record: dict[str, Any] = {
            "service": self.service,
            "unit": self.unit,
            "quantity": self.quantity,
            "source": self.source,
        }
        if self.resource:
            record["resource"] = self.resource
        return record


class CostMeter:
    """Collects the units a node consumed. Exposed to handlers as ``ctx.cost``.

    A handler records what a service told it::

        response = bedrock.invoke_model(...)
        usage = response["usage"]
        ctx.cost.record("bedrock", "input-token", usage["inputTokens"], resource=model_id)
        ctx.cost.record("bedrock", "output-token", usage["outputTokens"], resource=model_id)

    Records are aggregated by (service, unit, resource) so a node that calls a
    service in a loop produces one line rather than a thousand. Recording is
    best-effort and never raises: a metering bug must not fail a step that did
    its actual job. Bad input is dropped with a warning instead.
    """

    def __init__(self, logger: Any = None) -> None:
        self._records: dict[tuple[str, str, str | None], MeteredUnit] = {}
        self._logger = logger

    def record(
        self,
        service: str,
        unit: str,
        quantity: float,
        *,
        resource: str | None = None,
        source: str = _REPORTED,
    ) -> None:
        """Record consumption of ``quantity`` of ``unit`` from ``service``.

        Silently ignores a non-positive or non-numeric quantity and a blank
        service/unit — those describe nothing, and a zero line would read as
        "this service was used and cost nothing", which is a different claim.
        """
        if not service or not unit:
            self._warn("metering record dropped: service and unit are required")
            return
        try:
            amount = float(quantity)
        except (TypeError, ValueError):
            self._warn("metering record dropped: quantity is not a number")
            return
        if amount <= 0 or amount != amount:  # NaN != NaN
            return

        unit_record = MeteredUnit(
            service=service,
            unit=unit,
            quantity=amount,
            resource=resource or None,
            source=source,
        )
        existing = self._records.get(unit_record.key())
        if existing is None:
            self._records[unit_record.key()] = unit_record
            return
        # Same service+unit+resource: sum. Provenance degrades to `measured`
        # only if it already was — a reported number stays reported.
        self._records[unit_record.key()] = MeteredUnit(
            service=existing.service,
            unit=existing.unit,
            quantity=existing.quantity + amount,
            resource=existing.resource,
            source=existing.source,
        )

    def record_measured(
        self, service: str, unit: str, quantity: float, *, resource: str | None = None
    ) -> None:
        """Record a unit the middleware observed rather than a service reported."""
        self.record(service, unit, quantity, resource=resource, source=_MEASURED)

    def records(self) -> list[MeteredUnit]:
        """Every recorded unit, in insertion order."""
        return list(self._records.values())

    def to_wire(self) -> list[dict[str, Any]]:
        """Wire form for the NodeRun event. Empty list when nothing was metered."""
        return [record.to_dict() for record in self.records()]

    def _warn(self, message: str) -> None:
        if self._logger is not None:
            try:
                self._logger.warning(message)
            except Exception:  # logging must never break metering
                pass


def lambda_compute_meters(duration_ms: float, memory_mb: int) -> list[MeteredUnit]:
    """Compute meters for one Lambda invocation.

    ``duration_ms`` is the HANDLER's measured wall time, not the platform's
    billed duration — the latter includes INIT and is only ever disclosed in the
    REPORT line, which a function cannot read about itself. So this
    under-reports a cold start, and it is marked ``measured`` to say so. Being
    slightly low and honest about the basis beats a precise-looking number
    derived from a guess at initialisation overhead.

    Returns an empty list for a non-positive duration or memory: a step that
    reports no time consumed no more billed 0 GB-seconds than it billed some
    unknown amount, and inventing a zero would claim it was free.
    """
    if duration_ms <= 0 or memory_mb <= 0:
        return []
    gb_seconds = (memory_mb / 1024.0) * (duration_ms / 1000.0)
    return [
        MeteredUnit(
            service=LAMBDA_SERVICE,
            unit=LAMBDA_GB_SECOND,
            quantity=gb_seconds,
            source=_MEASURED,
        ),
        MeteredUnit(
            service=LAMBDA_SERVICE,
            unit=LAMBDA_REQUEST,
            quantity=1,
            source=_MEASURED,
        ),
    ]


def fargate_compute_meters(duration_ms: float, vcpu: float, memory_mb: int) -> list[MeteredUnit]:
    """Compute meters for one ECS Fargate task running a node.

    Fargate prices vCPU and memory **separately**, so this returns two meters
    where the Lambda equivalent returns one GB-second meter plus a request
    meter. There is no per-request charge for a task.

    ``duration_ms`` is the HANDLER's measured wall time, which is *less* than
    the billed task lifetime: Fargate bills from image pull through task stop,
    so container start, image pull and the adapter's own bootstrap are all
    excluded here, as is any per-task billing minimum. Like the Lambda meter
    this is therefore marked ``measured`` and under-reports rather than
    inflating a guess at startup overhead into the number. An operator
    comparing this against the AWS bill should expect the bill to be somewhat
    higher, and the ``measured`` provenance is what says so.

    Returns an empty list when any input is non-positive: a step whose sizing
    is unknown is reported unmetered, which the cost view renders as "not
    attributed" — strictly better than claiming it was free.
    """
    if duration_ms <= 0 or vcpu <= 0 or memory_mb <= 0:
        return []
    seconds = duration_ms / 1000.0
    return [
        MeteredUnit(
            service=FARGATE_SERVICE,
            unit=FARGATE_VCPU_SECOND,
            quantity=vcpu * seconds,
            source=_MEASURED,
        ),
        MeteredUnit(
            service=FARGATE_SERVICE,
            unit=FARGATE_GB_SECOND,
            quantity=(memory_mb / 1024.0) * seconds,
            source=_MEASURED,
        ),
    ]


def batch_compute_meters(
    duration_ms: float, vcpu: float, memory_mb: int, gpus: int
) -> list[MeteredUnit]:
    """Compute meters for one AWS Batch (EC2 GPU) job running a node.

    Three meters — vCPU-, GB- and GPU-seconds — under :data:`BATCH_SERVICE`.
    Batch itself is free; what is billed is the EC2 GPU instance-hour, and the
    GPU count is the dimension that actually tracks that cost (a g5.xlarge and a
    g5.2xlarge share one GPU and differ mainly in vCPU/RAM). The price book
    prices ``gpu-second``; the other two are recorded so the step's reserved
    resources are visible but are deliberately left unpriced to avoid counting
    the same instance-hour three times.

    Same ``measured`` provenance and the same under-reporting caveat as the
    Fargate meter — instance launch and image pull are not in the handler's
    wall time. Empty when any input is non-positive.
    """
    if duration_ms <= 0 or vcpu <= 0 or memory_mb <= 0 or gpus <= 0:
        return []
    seconds = duration_ms / 1000.0
    return [
        MeteredUnit(
            service=BATCH_SERVICE, unit=BATCH_VCPU_SECOND, quantity=vcpu * seconds, source=_MEASURED
        ),
        MeteredUnit(
            service=BATCH_SERVICE,
            unit=BATCH_GB_SECOND,
            quantity=(memory_mb / 1024.0) * seconds,
            source=_MEASURED,
        ),
        MeteredUnit(
            service=BATCH_SERVICE, unit=BATCH_GPU_SECOND, quantity=gpus * seconds, source=_MEASURED
        ),
    ]
