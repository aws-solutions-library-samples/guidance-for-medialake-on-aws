"""Single-object ingestion trace + outcome vocabulary + breaker-state model.

Pure — no I/O. The Debug Console reconstructs an object's ingestion path as an ordered
step-timeline (Received → Prefix check → Classified → POST /assets Decision → Outcome) from
whatever signals are known (the Human Review item on failure, the by-location Asset lookup on
success, the duplicate-review store when held). This module owns:

- ``build_ingestion_trace`` — assembles the ordered steps, sets per-step status, draws error
  text from the shared error taxonomy, anchors the decisive/failed step, and never
  carries secrets (it is built from typed signals, not raw events/credentials).
- ``classify_outcome`` — the grouped outcome vocabulary
  (Became-an-Asset / Idempotent / Held / Not-an-Asset-by-design / Failed / Pending).
- ``BreakerView`` — a pure descriptor of the Asset Service circuit-breaker state
  (closed / half-open / open + N waiting) the Debug Console header renders.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from shared_utilities.error_taxonomy import classify


class TraceStage(StrEnum):
    RECEIVED = "received"
    PREFIX_CHECK = "prefix_check"
    CLASSIFIED = "classified"
    ASSET_DECISION = "asset_decision"
    OUTCOME = "outcome"


class StepStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    SKIPPED = "skipped"  # intentionally not evaluated (e.g. prefix-rejected short-circuit)
    HELD = "held"  # pending a human gate (duplicate review)
    PENDING = "pending"  # not yet reached / unknown


class OutcomeGroup(StrEnum):
    """Grouped outcome vocabulary for the outcome pill."""

    BECAME_AN_ASSET = "became_an_asset"
    IDEMPOTENT = "idempotent"  # known object, unchanged (no_op)
    HELD = "held"  # pending duplicate review
    NOT_AN_ASSET_BY_DESIGN = "not_an_asset_by_design"  # prefix-rejected / dedup-prevented
    FAILED = "failed"
    PENDING = "pending"  # still in flight / unknown


# Asset Service decisions that mint or attach an Asset.
_ASSET_DECISIONS = frozenset({"new_asset", "new_version", "reconcile", "derivative"})
# Decisions where the object is intentionally not an Asset.
_BY_DESIGN_DECISIONS = frozenset({"prevented", "duplicate_prevented", "prefix_rejected"})


@dataclass
class TraceSignals:
    """What is known about one object's ingestion (typed — never raw events/credentials)."""

    origin: str = "realtime"  # realtime | sync
    prefix_matched: bool | None = None  # None = not evaluated
    media_type: str | None = None
    fmt: str | None = None
    grouping: str | None = None
    checksum: str | None = None
    asset_decision: str | None = None  # new_asset|no_op|new_version|reconcile|derivative|prevented
    resulting_asset_id: str | None = None
    pending_duplicate_review: bool = False
    error_code: str | None = None  # set if the object failed
    failed_stage: str | None = None  # TraceStage value where it failed (classified|asset_decision)


@dataclass
class TraceStep:
    stage: str
    status: str
    detail: str = ""
    error_code: str | None = None
    retryability: str | None = None
    is_anchor: bool = False


@dataclass
class IngestionTrace:
    steps: list[TraceStep]
    outcome: str
    anchor_stage: str | None = None
    no_secrets: bool = field(default=True, init=False)  # invariant: assembled from typed signals


def classify_outcome(signals: TraceSignals) -> OutcomeGroup:
    """Map the known signals to the grouped outcome vocabulary."""
    if signals.error_code:
        return OutcomeGroup.FAILED
    if signals.pending_duplicate_review:
        return OutcomeGroup.HELD
    if signals.prefix_matched is False:
        return OutcomeGroup.NOT_AN_ASSET_BY_DESIGN
    decision = signals.asset_decision
    if decision == "no_op":
        return OutcomeGroup.IDEMPOTENT
    if decision in _BY_DESIGN_DECISIONS:
        return OutcomeGroup.NOT_AN_ASSET_BY_DESIGN
    if decision in _ASSET_DECISIONS or signals.resulting_asset_id:
        return OutcomeGroup.BECAME_AN_ASSET
    return OutcomeGroup.PENDING


def _outcome_detail(outcome: OutcomeGroup, signals: TraceSignals) -> str:
    if outcome == OutcomeGroup.BECAME_AN_ASSET:
        return (
            f"Registered as asset {signals.resulting_asset_id}"
            if signals.resulting_asset_id
            else "Registered as an asset"
        )
    if outcome == OutcomeGroup.IDEMPOTENT:
        return "Known object, unchanged — no-op (idempotent)"
    if outcome == OutcomeGroup.HELD:
        return "Pending duplicate review (not yet an asset)"
    if outcome == OutcomeGroup.NOT_AN_ASSET_BY_DESIGN:
        return "Not an asset by design (prefix-rejected or dedup-prevented)"
    if outcome == OutcomeGroup.FAILED:
        return "Ingestion failed"
    return "In flight"


def build_ingestion_trace(signals: TraceSignals) -> IngestionTrace:
    """Assemble the ordered ingestion step-timeline for one object.

    The decisive step is anchored: the FAILED step when the object failed, otherwise the
    terminal OUTCOME step. Steps after a short-circuit (prefix-rejected) or a failure are
    marked SKIPPED so the timeline reads truthfully.
    """
    outcome = classify_outcome(signals)
    failed_stage = signals.failed_stage
    classification = classify(signals.error_code) if signals.error_code else None

    steps: list[TraceStep] = []

    # 1. Received — the object entered the pipeline.
    steps.append(
        TraceStep(
            stage=TraceStage.RECEIVED.value,
            status=StepStatus.OK.value,
            detail=f"Received (origin: {signals.origin})",
        )
    )

    # 2. Prefix check.
    if signals.prefix_matched is False:
        steps.append(
            TraceStep(
                stage=TraceStage.PREFIX_CHECK.value,
                status=StepStatus.SKIPPED.value,
                detail="Skipped — outside the connector's allow/deny prefix scope",
            )
        )
        steps.append(TraceStep(stage=TraceStage.CLASSIFIED.value, status=StepStatus.SKIPPED.value))
        steps.append(
            TraceStep(stage=TraceStage.ASSET_DECISION.value, status=StepStatus.SKIPPED.value)
        )
    else:
        prefix_detail = "In scope" if signals.prefix_matched else "Not evaluated"
        steps.append(
            TraceStep(
                stage=TraceStage.PREFIX_CHECK.value,
                status=StepStatus.OK.value,
                detail=prefix_detail,
            )
        )

        # 3. Classified.
        classify_failed = failed_stage == TraceStage.CLASSIFIED.value
        if classify_failed:
            steps.append(_error_step(TraceStage.CLASSIFIED, classification))
            steps.append(
                TraceStep(stage=TraceStage.ASSET_DECISION.value, status=StepStatus.SKIPPED.value)
            )
        else:
            axes = (
                " × ".join(x for x in (signals.media_type, signals.fmt, signals.grouping) if x)
                or "unknown"
            )
            csum = f", CRC64NVME {signals.checksum}" if signals.checksum else ""
            steps.append(
                TraceStep(
                    stage=TraceStage.CLASSIFIED.value,
                    status=StepStatus.OK.value,
                    detail=f"{axes}{csum}",
                )
            )

            # 4. POST /assets decision.
            if failed_stage == TraceStage.ASSET_DECISION.value:
                steps.append(_error_step(TraceStage.ASSET_DECISION, classification))
            elif signals.pending_duplicate_review:
                steps.append(
                    TraceStep(
                        stage=TraceStage.ASSET_DECISION.value,
                        status=StepStatus.HELD.value,
                        detail="Held for duplicate review",
                    )
                )
            else:
                steps.append(
                    TraceStep(
                        stage=TraceStage.ASSET_DECISION.value,
                        status=StepStatus.OK.value,
                        detail=f"Decision: {signals.asset_decision or 'n/a'}",
                    )
                )

    # 5. Outcome (terminal).
    outcome_status = {
        OutcomeGroup.FAILED: StepStatus.FAILED,
        OutcomeGroup.HELD: StepStatus.HELD,
        OutcomeGroup.PENDING: StepStatus.PENDING,
    }.get(outcome, StepStatus.OK)
    steps.append(
        TraceStep(
            stage=TraceStage.OUTCOME.value,
            status=outcome_status.value,
            detail=_outcome_detail(outcome, signals),
            error_code=(classification.code if classification else None),
            retryability=(classification.retryability.value if classification else None),
        )
    )

    # Anchor the decisive step: the FAILED step, else the OUTCOME.
    anchor_stage = (
        failed_stage if (signals.error_code and failed_stage) else TraceStage.OUTCOME.value
    )
    for step in steps:
        if step.stage == anchor_stage:
            step.is_anchor = True

    return IngestionTrace(steps=steps, outcome=outcome.value, anchor_stage=anchor_stage)


def assemble_trace_signals(
    *,
    origin: str = "realtime",
    prefix_matched: bool | None = None,
    hr_item: dict | None = None,
    asset_hit: dict | None = None,
    pending_duplicate_review: bool = False,
) -> TraceSignals:
    """Assemble ``TraceSignals`` from the gathered per-object evidence (pure).

    Precedence: a prefix reject short-circuits; else a Human Review item (failure) drives the
    trace; else a by-location Asset hit (success/no-op). Only typed fields are copied — never
    raw events or credentials (preserves the no-secrets invariant).
    """
    signals = TraceSignals(
        origin=origin,
        prefix_matched=prefix_matched,
        pending_duplicate_review=pending_duplicate_review,
    )
    if prefix_matched is False:
        return signals
    if hr_item:
        signals.origin = hr_item.get("origin") or origin
        signals.error_code = hr_item.get("error_code")
        failure_class = hr_item.get("failure_class")
        signals.failed_stage = (
            TraceStage.CLASSIFIED.value
            if failure_class == "classification"
            else TraceStage.ASSET_DECISION.value
        )
        return signals
    if asset_hit:
        signals.asset_decision = asset_hit.get("decision") or "new_asset"
        signals.resulting_asset_id = asset_hit.get("assetId")
        signals.media_type = asset_hit.get("mediaType")
        signals.fmt = asset_hit.get("format")
        signals.checksum = asset_hit.get("checksum")
    return signals


def step_to_dict(step: TraceStep) -> dict:
    """Serialize a TraceStep to the camelCase wire shape."""
    return {
        "stage": step.stage,
        "status": step.status,
        "detail": step.detail,
        "errorCode": step.error_code,
        "retryability": step.retryability,
        "isAnchor": step.is_anchor,
    }


def _error_step(stage: TraceStage, classification) -> TraceStep:
    return TraceStep(
        stage=stage.value,
        status=StepStatus.FAILED.value,
        detail=f"Failed: {classification.code}" if classification else "Failed",
        error_code=(classification.code if classification else None),
        retryability=(classification.retryability.value if classification else None),
    )


# ---------------------------------------------------------------------------
# Circuit-breaker view (Debug Console header / replay gate / bulk respect)
# ---------------------------------------------------------------------------


class BreakerState(StrEnum):
    CLOSED = "closed"
    HALF_OPEN = "half_open"
    OPEN = "open"


@dataclass
class BreakerView:
    """Pure, serializable descriptor of the Asset Service breaker state for the UI header.

    ``replay_allowed`` is False only while OPEN — the Debug Console disables replay with an
    inline reason and re-enables it when the breaker half-opens. ``waiting`` is the
    number of requests parked behind an OPEN breaker (rendered as "OPEN + N waiting").
    """

    state: str = BreakerState.CLOSED.value
    waiting: int = 0

    @property
    def replay_allowed(self) -> bool:
        return self.state != BreakerState.OPEN.value

    @property
    def label(self) -> str:
        if self.state == BreakerState.OPEN.value:
            return f"OPEN + {self.waiting} waiting" if self.waiting else "OPEN"
        if self.state == BreakerState.HALF_OPEN.value:
            return "half-open"
        return "closed"
