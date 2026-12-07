"""The revalidation itself: re-check one published view, write its FLAGS row.

One function does the work ({@link revalidate_view}) and both entry points call it — the
event-driven worker (``handler.py``) and the scheduled backstop (``sweep.py``). They differ
only in what makes them run and in what they can know about *why*; the check is the same
check, because a view that the sweep calls clean and the worker calls drifted would be two
answers to one question.

## It runs the SAME validator the publish gate runs

``publish_gate_findings`` over facts from ``infra.semantic_resolution``. Not a copy, not a
subset: the drift plane's whole claim is "this view would no longer pass the gate it passed
when it was published", and that claim is only true if it is literally the same gate.

Publish-gate rules rather than save-time rules, deliberately — an ACTIVE row *is* a
published document, so the publish-only rules (the visible-section budget, at-least-one
content section, the title binding resolving) are exactly the ones that should still hold.

## What it is allowed to conclude

`domain/view_drift.py` owns the mapping from a result to a flag, so this module holds no
policy. What it holds is the two facts the pure half cannot reach:

* **the type's state**, which comes from the triggering EVENT rather than from the
  ``ENTITYTYPE#`` projection — see ``type_state_for_detail_type`` for why that avoids a
  race with ``project_schema_types``, which deletes the row this would otherwise read;
* **the SYSTEM-partition routing**, which is a metric and a structured log rather than a
  tenant-visible severity (the AC's "SYSTEM-partition findings route to the ops plane
  while the tenant surface shows an informational state").

## Failure posture

Every failure raises out of {@link revalidate_view}; what differs is what the CALLER does
with it, and {@link is_infrastructure_failure} is how it decides.

* A **document** failure — a definition this plane cannot read — is isolated by the
  caller's fan-out loop and counted. One poison row must not prevent the other nine views
  in the partition from being checked, and the failing view keeps its previous FLAGS row:
  stale, but honestly timestamped.
* An **infrastructure** failure — the FLAGS write, or an AWS call underneath the
  resolution — is re-raised by the caller so the record returns to the queue and
  eventually the DLQ. It is not a property of one document; every other view would fail
  the same way, so isolating it would report a successful batch while the drift plane
  silently stopped updating.

Two reads deliberately do NOT raise, because their failure must not become an accusation:
the entity-type projection read (reports ``present``) and the workflow tombstone read
(reports nothing deleted). An unavailable table is an unknown, and an unknown accuses
nobody — the sweep re-checks on its cadence.

A **Schema Service** outage is a third case and needs no special handling here, because
the resolution layer already degrades honestly: an unresolvable field set makes
``field_set_resolved`` false, which raises {@link FLAG_UNCHECKED}. The row that gets
written says "this view was not checked" rather than "this view is clean", so the outage
is recorded in the one place a reader would otherwise be misled.

"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.metrics import MetricUnit
from botocore.exceptions import BotoCoreError, ClientError
from domain.view_definitions import (
    SCOPE_PLATFORM,
    SYSTEM_PARTITION_TENANT_ID,
    scope_for_partition,
)
from domain.view_drift import (
    FLAG_UNCHECKED,
    TYPE_STATE_PRESENT,
    TYPE_STATE_REMOVED,
    ViewFlag,
    build_flags_row,
    deleted_workflow_refs,
    flags_for,
    needs_attention,
    referenced_workflow_ids,
)
from domain.view_semantics import publish_gate_findings, unresolved_field_set
from domain.workflow_projection import deleted_workflow_ids
from infra.repositories import EntityRepository
from infra.semantic_resolution import build_resolution_inputs
from infra.views_repository import ViewsRepository

logger = Logger(child=True)
metrics = Metrics()

#: Emitted once per view whose re-check found something a tenant admin must fix.
METRIC_VIEWS_NEEDING_ATTENTION = "EntityViewsNeedingAttention"
#: Emitted once per view whose re-check found something on a PLATFORM seed. This is the
#: ops-plane half of the AC's last clause: nobody in the tenant can fix a platform view,
#: so the signal has to leave the tenant surface and reach an operator.
METRIC_PLATFORM_VIEWS_DRIFTED = "EntityViewsPlatformDrift"
#: Emitted on every clean re-check, so "the drift plane stopped running" is visible as an
#: absence of datapoints rather than as silence indistinguishable from health.
METRIC_VIEWS_CHECKED = "EntityViewsChecked"
#: Tenant-scope views checked — the denominator of the unchecked RATE. Separate from
#: {@link METRIC_VIEWS_CHECKED} because that one counts every scope, and a rate whose two
#: halves count different populations is not a rate.
METRIC_TENANT_VIEWS_CHECKED = "EntityViewTenantChecked"
#: Emitted per view whose field set did not resolve, so its bindings were NOT judged.
#:
#: Its own metric because it is neither health nor drift, and conflating it with either
#: loses the one thing an operator needs to know: the plane is running and concluding
#: nothing. A steady stream here means the resolver is unreachable — which is exactly what
#: a missing `execute-api:Invoke` grant looks like, and exactly what it looked like on the
#: first deployment of this worker.
METRIC_VIEWS_UNCHECKED = "EntityViewsUnchecked"

_views = ViewsRepository()
_entities = EntityRepository()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def is_infrastructure_failure(exc: BaseException) -> bool:
    """Whether a failure is about the PLATFORM rather than about one view's document.

    Both callers' fan-out loops ask this to decide between isolating a failure and letting
    it reach the DLQ, and it lives here so they cannot answer it differently — a sweep that
    swallowed what the worker escalated would be two failure policies for one check.

    The two botocore bases are the whole test, and between them they cover the cases that
    matter: ``ClientError`` is every throttle, ``AccessDenied`` and
    ``ConditionalCheckFailed`` the SDK returns, and ``BotoCoreError`` is every
    connect/timeout/credential failure beneath it. A ``TypeError`` from an unexpected
    definition shape is neither, which is correct — that IS a property of the one document.

    Deliberately not an exception type of our own. An in-house wrapper would have to be
    raised at every AWS call site to be complete, and the first call site that forgot would
    silently downgrade an outage to a per-view warning.
    """
    return isinstance(exc, ClientError | BotoCoreError)


def revalidate_view(
    active_row: dict[str, Any],
    *,
    partition_tenant_id: str,
    trigger: str,
    checked_by: str,
    absent_type_state: str | None = None,
) -> list[ViewFlag]:
    """Re-check one ACTIVE view and write its FLAGS row. Returns the flags written.

    ## ``absent_type_state`` composes two facts; neither caller holds both

    The EVENT supplies what an absent projection row MEANS — ``SchemaDeprecated`` and
    ``SchemaArchived`` both cause ``project_schema_types`` to delete the row, so absence
    alone cannot tell "deprecated, still resolvable during the grace period" from "gone".
    The PROJECTION supplies which type is absent, which the event cannot say because
    neither detail-type carries a scope or a slug.

    So the caller passes the meaning and this function does the observing. That is why
    this is not the earlier ``type_state_override``: an override asserted a state
    outright, which forced the event path to drop its assertion whenever it fanned out to
    a partition (it would have reported every type in the tenant as removed on the
    strength of one archived schema) — and dropping it made
    {@link FLAG_TYPE_DEPRECATED} unreachable in every code path. Composed this way the
    event's knowledge survives the fan-out: only the type that actually vanished is
    flagged, and it is flagged with the right one of the two.

    ``None`` means the caller knows nothing, and absence is read as
    {@link TYPE_STATE_REMOVED} — the sweep's case, and the weaker claim.
    """
    entity_type_id = str(active_row.get("entity_type_id") or "")
    definition = active_row.get("definition") or {}
    scope = str(active_row.get("scope") or scope_for_partition(partition_tenant_id))
    version = active_row.get("version")

    type_state = _observed_type_state(
        partition_tenant_id, entity_type_id, absent_state=absent_type_state or TYPE_STATE_REMOVED
    )

    inputs = build_resolution_inputs(definition, partition_tenant_id, entity_type_id, scope=scope)
    findings = publish_gate_findings(definition, inputs)
    field_set_resolved = not unresolved_field_set(definition, inputs)

    flags = flags_for(
        findings=findings,
        field_set_resolved=field_set_resolved,
        type_state=type_state,
        deleted_workflows=_deleted_workflows(definition, partition_tenant_id),
        scope=scope,
    )

    _views.put_flags(
        partition_tenant_id,
        build_flags_row(
            entity_type_id=entity_type_id,
            scope=scope,
            flags=flags,
            findings=findings,
            field_set_resolved=field_set_resolved,
            checked_version=int(version) if version is not None else None,
            trigger=trigger,
            checked_by=checked_by,
            now=_now(),
        ),
    )

    _report(
        entity_type_id=entity_type_id,
        partition_tenant_id=partition_tenant_id,
        scope=scope,
        flags=flags,
        findings_count=len(findings),
        field_set_resolved=field_set_resolved,
        trigger=trigger,
    )
    return flags


def _observed_type_state(
    partition_tenant_id: str, entity_type_id: str, *, absent_state: str
) -> str:
    """Presence of the ``ENTITYTYPE#`` projection row, read as a type state.

    Presence always means {@link TYPE_STATE_PRESENT}. ABSENCE means whatever
    ``absent_state`` says it means, because the projection genuinely cannot tell the two
    absences apart: ``project_schema_types`` deletes the row for both ``SchemaDeprecated``
    and ``SchemaArchived``. The caller that saw the event knows which one happened.

    Presence WINS over the caller's assertion, and that ordering is deliberate — it is
    what makes the fan-out safe. A ``SchemaDeprecated`` re-check sweeps every view in the
    partition carrying ``absent_state="deprecated"``, and the nine types that were not
    deprecated still have their rows, so they read ``present`` and are not accused. Only
    the type whose row the other worker actually deleted is flagged.

    Falls back through the SYSTEM partition the same way ``_entity_type_row`` does, so a
    tenant view of a platform-shipped type is not reported as typeless.

    A READ FAILURE reports ``present``, not the absent state. "The type is gone" is the
    most consequential thing this plane can say about a view, and saying it because
    DynamoDB was briefly unavailable would be the never-false-flag rule broken in its
    worst direction. An unreadable projection is an unknown, and an unknown accuses
    nobody.
    """
    for partition in (partition_tenant_id, SYSTEM_PARTITION_TENANT_ID):
        try:
            rows = _entities.list_entity_types(partition)
        except Exception:
            logger.warning(
                "entity-type projection read failed; treating the type as present",
                extra={"partition": partition, "entity_type_id": entity_type_id},
                exc_info=True,
            )
            return TYPE_STATE_PRESENT
        if any(row.get("entity_type_id") == entity_type_id for row in rows):
            return TYPE_STATE_PRESENT
    return absent_state


def _deleted_workflows(definition: Any, partition_tenant_id: str) -> frozenset[str]:
    """Which of this view's bound workflow ids are known-deleted (tombstoned).

    Bounded by the definition: only the handful of ids the action slots actually bind are
    point-read, so the cost does not grow with how many pipelines the tenant has ever
    deleted. Returns early when the view binds none, which is the common case and saves
    the read entirely.

    ## The SYSTEM partition is skipped, and that is a real gap, stated

    Workflows are projected per tenant. A ``scope: platform`` seed lives in
    ``TENANT#SYSTEM``, which has no pipelines of its own, so every id it binds would look
    deleted there — a mass false flag on exactly the views no tenant admin can fix. The
    honest answer is to check nothing: a platform seed binding a workflow is not verified
    by this plane. (Platform seeds ship no ``actions`` today, so nothing is currently
    unchecked; the guard is here so the first one that does cannot produce a false flag.)

    A READ FAILURE returns the empty set — accusing nobody — matching
    {@link _observed_type_state}'s posture. The sweep re-checks on its cadence.
    """
    if partition_tenant_id == SYSTEM_PARTITION_TENANT_ID:
        return frozenset()
    referenced = referenced_workflow_ids(definition)
    if not referenced:
        return frozenset()
    try:
        tombstones = _entities.workflow_tombstones(partition_tenant_id, referenced)
    except Exception:
        logger.warning(
            "workflow tombstone read failed; no workflow is reported missing",
            extra={"partition": partition_tenant_id},
            exc_info=True,
        )
        return frozenset()
    return deleted_workflow_refs(definition, deleted_workflow_ids(tombstones))


def _is_drift(flags: list[ViewFlag]) -> bool:
    """Whether any flag says the view DRIFTED, as opposed to "we could not check it".

    {@link FLAG_UNCHECKED} is the one flag that is not a statement about the document, so
    it must not feed the platform-drift signal. On a platform seed every flag is recorded
    at ``info`` severity — a tenant admin cannot fix a platform view — which makes that
    metric the only thing anyone sees, so an unreachable resolver would page an operator
    with "a platform-scope entity view failed revalidation" when nothing had failed
    validation at all. Observed on the first deployment, where a missing IAM grant made
    every view unchecked.
    """
    return any(flag.kind != FLAG_UNCHECKED for flag in flags)


def _report(
    *,
    entity_type_id: str,
    partition_tenant_id: str,
    scope: str,
    flags: list[ViewFlag],
    findings_count: int,
    field_set_resolved: bool,
    trigger: str,
) -> None:
    """Telemetry for one re-check — and the ops-plane route for a platform seed.

    Every check emits {@link METRIC_VIEWS_CHECKED}, including a clean one. Without that,
    "no attention datapoints" would mean either a healthy tenant or a worker that has
    stopped, and an alarm cannot tell those apart.
    """
    metrics.add_metric(name=METRIC_VIEWS_CHECKED, unit=MetricUnit.Count, value=1)
    if scope != SCOPE_PLATFORM:
        # The DENOMINATOR of the unchecked-rate alarm, and it has to exclude platform scope
        # for the same reason the numerator does: mixing an always-unchecked platform seed
        # into the denominator dilutes the rate, so a deployment where every TENANT view is
        # unresolvable would read as 33% and never alarm. Both halves count the same
        # population or the ratio means nothing.
        metrics.add_metric(name=METRIC_TENANT_VIEWS_CHECKED, unit=MetricUnit.Count, value=1)
    if needs_attention(flags):
        metrics.add_metric(name=METRIC_VIEWS_NEEDING_ATTENTION, unit=MetricUnit.Count, value=1)
    if not field_set_resolved and scope != SCOPE_PLATFORM:
        # "Could not check" is an ops signal and it is NOT drift. Kept separate because the
        # remediations are unrelated — fix the view versus fix the resolver — and because
        # counting it as drift is a false alarm on a platform seed, where every flag is
        # `info` and this metric is the only thing an operator sees.
        #
        # PLATFORM scope is excluded, and that exclusion is the difference between an alarm
        # and noise. A platform seed lives in the SYSTEM partition, whose field set is
        # unresolvable by construction — the resolve route is tenant-scoped and the
        # authorizer rejects SYSTEM as a tenant id (filed). So a shipped seed is ALWAYS
        # unchecked, and a rate alarm counting it would sit at 100% on every fresh
        # deployment, paging for a known condition nobody in the loop can fix. The seed's
        # own FLAGS row still records it, which is where that fact belongs.
        metrics.add_metric(name=METRIC_VIEWS_UNCHECKED, unit=MetricUnit.Count, value=1)
    if scope == SCOPE_PLATFORM and _is_drift(flags):
        # The ops plane. A platform view's drift is invisible to every tenant admin by
        # design (they cannot edit it), so this metric plus the log below is the ONLY
        # place it can be noticed.
        metrics.add_metric(name=METRIC_PLATFORM_VIEWS_DRIFTED, unit=MetricUnit.Count, value=1)

    logger.info(
        "Revalidated entity view",
        extra={
            "entity_type_id": entity_type_id,
            "partition": partition_tenant_id,
            "scope": scope,
            "trigger": trigger,
            "flag_kinds": [flag.kind for flag in flags],
            "findings": findings_count,
            "field_set_resolved": field_set_resolved,
            "needs_attention": needs_attention(flags),
        },
    )
