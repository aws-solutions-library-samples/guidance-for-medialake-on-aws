"""Dynamic-rule evaluator — keeps smart collections current.

Two trigger paths, one reconciliation:

1. **Scheduled sweep** (every 15 min) — re-evaluates dynamic/hybrid collections.
2. **Change-driven** (``AssetMetadataUpdated``) — re-evaluates when an asset's
   metadata/embeddings actually land, so a smart collection populates at the
   right time instead of on a blind timer.

Reconciliation is **bidirectional and exclusion-aware** (the service owns the
rules): it adds newly-matching assets, removes rule-added assets that no longer
match, never removes a manually-added asset, and never re-adds an asset the user
excluded.

Rules compile to OpenSearch queries against the asset index. A condition on a
field that no enrichment has populated yet simply matches nothing — the
collection fills in once the data exists.
"""

from __future__ import annotations

import os
import time
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import DynamicRuleEvaluated
from domain.models import MembershipType, get_current_timestamp
from domain.rule_matching import (  # noqa: F401
    RuleMatchTruncatedError,
    build_query,
    matching_asset_ids,
    unevaluable_rule_ids,
)
from domain.services import CollectionsService
from infra.repositories import CollectionsRepository

logger = Logger()
tracer = Tracer()
metrics = Metrics()

TABLE_NAME = os.environ["COLLECTIONS_TABLE_NAME"]
OPENSEARCH_ENDPOINT = os.environ.get("OPENSEARCH_ENDPOINT", "")


class RuleQueryFailedError(RuntimeError):
    """A rule's search query failed, so reconciliation was skipped.

    Raised rather than swallowed: reconciliation is bidirectional, so acting on a
    partial match set would remove memberships that still match.
    """


@tracer.capture_method
def _matching_asset_ids(client: Any, tenant_id: str, rule: Any) -> set[str]:
    """Run a rule against the asset index (shared translation).

    Delegates to ``domain.rule_matching`` so the scheduled evaluator and the
    API's rule preview cannot drift apart.
    """
    # fail_on_truncation: a capped set would make bidirectional reconciliation
    # delete every match beyond the cap.
    return matching_asset_ids(client, tenant_id, rule, fail_on_truncation=True)


def _publish(event: Any) -> None:
    try:
        from shared_utilities import publish_event

        publish_event(event)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to publish rule-evaluation event")


class _Publisher:
    """Best-effort domain-event publisher for the worker."""

    def publish(self, event: Any) -> None:
        _publish(event)


class _RealtimePublisher:
    """Pushes live updates via the platform's generalized realtime transport.

    Background evaluation is the case a live view most needs pushed to it —
    nothing the user did caused the membership change.
    """

    def publish_realtime(
        self,
        *,
        tenant_id: str,
        channels: list[str],
        message_type: str,
        payload: dict[str, Any],
        coalesce_key: str | None = None,
    ) -> None:
        try:
            from shared_utilities import EventSources
            from shared_utilities.events import publish_realtime

            publish_realtime(
                source=EventSources.COLLECTIONS,
                tenant_id=tenant_id,
                channels=channels,
                message_type=message_type,
                payload=payload,
                coalesce_key=coalesce_key,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Realtime publish failed")


@tracer.capture_method
def evaluate_collection(
    client: Any, tenant_id: str, collection_id: str, *, triggered_by: str
) -> dict[str, int]:
    """Evaluate every active rule on one collection and reconcile membership."""
    repository = CollectionsRepository(TABLE_NAME, tenant_id)
    service = CollectionsService(repository, _Publisher(), _RealtimePublisher())

    collection = repository.get_collection(collection_id)
    if collection.membership_type == MembershipType.MANUAL.value:
        return {"added": 0, "removed": 0}

    rules = [r for r in repository.list_rules(collection_id) if r.is_active]
    if not rules:
        return {"added": 0, "removed": 0}

    if not repository.acquire_evaluation_lease(collection_id, "rule-evaluator"):
        # The API's "Evaluate Now" (or a previous scheduled run) holds the lease.
        # Two concurrent reconciliations of one collection would race each
        # other's add/remove decisions, so yield rather than pile on.
        logger.info(
            "Evaluation already in progress — skipping",
            extra={"collection_id": collection_id},
        )
        return {"added": 0, "removed": 0}

    try:
        started = time.monotonic()
        matched: set[str] = set()
        per_rule_counts: dict[str, int] = {}
        query_failed = False
        # Shared with the API's evaluate path so the two cannot drift.
        unevaluable = list(unevaluable_rule_ids(rules))
        skip = set(unevaluable)
        for rule in rules:
            if rule.rule_id in skip:
                logger.info("Skipping unevaluable rule", extra={"rule_id": rule.rule_id})
                continue
            try:
                rule_matches = _matching_asset_ids(client, tenant_id, rule)
            except RuleMatchTruncatedError:
                # Permanent for this rule as written, so retrying cannot help:
                # treat it like any other rule this build cannot evaluate rather
                # than failing the collection forever.
                logger.warning(
                    "Rule match set truncated — skipping reconciliation",
                    extra={"rule_id": rule.rule_id},
                )
                unevaluable.append(rule.rule_id)
                skip.add(rule.rule_id)
                continue
            except Exception:  # noqa: BLE001 - recorded, then aborts reconciliation
                logger.exception("Rule query failed", extra={"rule_id": rule.rule_id})
                query_failed = True
                continue
            per_rule_counts[rule.rule_id] = len(rule_matches)
            matched |= rule_matches

        if query_failed:
            # Reconciliation is BIDIRECTIONAL: an incomplete match set would read
            # as "these assets no longer match" and remove them. A transient
            # search failure must never delete membership, so abort and let the
            # invocation retry — the handler isolates this per collection.
            metrics.add_metric(name="RuleEvaluationIncomplete", unit=MetricUnit.Count, value=1)
            raise RuleQueryFailedError(
                f"Rule query failed for collection {collection_id}; skipped reconciliation"
            )

        if unevaluable:
            # Same protection, different cause — and deliberately NOT an error.
            # A deferred rule type is permanent, so raising would fail this
            # collection on every scheduled run forever. Report it as skipped.
            metrics.add_metric(name="RuleEvaluationSkipped", unit=MetricUnit.Count, value=1)
            logger.warning(
                "Collection has rules that cannot be evaluated yet — "
                "reconciliation skipped to avoid removing their assets",
                extra={
                    "collection_id": collection_id,
                    "unevaluable_rules": len(unevaluable),
                },
            )
            return {"added": 0, "removed": 0, "skipped": len(unevaluable)}

        stats = service.reconcile_rule_membership(collection_id, matched, actor="rule-evaluator")
        duration_ms = int((time.monotonic() - started) * 1000)

        now = get_current_timestamp()
        for rule in rules:
            if rule.rule_id not in per_rule_counts:
                # Never evaluated — stamping last_evaluated_at would report a
                # rule as freshly evaluated with 0 matches.
                continue
            # Each rule records its OWN match count; the union would misreport
            # every rule as matching everything.
            repository.put_rule(
                rule.model_copy(
                    update={
                        "last_evaluated_at": now,
                        "match_count": per_rule_counts[rule.rule_id],
                    }
                )
            )

        # Collection-wide stats: name a single rule only when one produced them.
        single_rule = rules[0] if len(rules) == 1 else None
        _publish(
            DynamicRuleEvaluated(
                collection_id=collection_id,
                tenant_id=tenant_id,
                rule_id=single_rule.rule_id if single_rule else "",
                rule_name=single_rule.name if single_rule else f"{len(rules)} rules",
                assets_added=stats["added"],
                assets_removed=stats["removed"],
                total_matches=len(matched),
                evaluation_duration_ms=duration_ms,
                triggered_by=triggered_by,
            )
        )
        logger.info(
            "Evaluated collection",
            extra={
                "collection_id": collection_id,
                "matches": len(matched),
                **stats,
                "duration_ms": duration_ms,
            },
        )
        return stats
    finally:
        # Always release: a crashed evaluation must not wedge the collection
        # until the lease TTL expires.
        repository.release_evaluation_lease(collection_id)


def _targets(event: dict[str, Any]) -> tuple[str, list[str], str]:
    """Resolve ``(tenant_id, collection_ids, triggered_by)`` from the payload.

    Supports a direct invocation (explicit collection ids), and the
    change-driven path where only a tenant is known and the dynamic collections
    are discovered.
    """
    detail = event.get("detail") or {}
    tenant_id = str(
        event.get("tenant_id")
        or event.get("tenantId")
        or detail.get("tenant_id")
        or detail.get("tenantId")
        or ""
    )
    raw_ids = (
        event.get("collection_ids")
        or event.get("collectionIds")
        or detail.get("collection_ids")
        or detail.get("collectionIds")
        or []
    )
    collection_ids = [str(c) for c in raw_ids if c]
    triggered_by = "scheduler" if event.get("source") == "aws.events" else "event"
    if event.get("detail-type") == "AssetMetadataUpdated":
        triggered_by = "asset_metadata_updated"
    return tenant_id, collection_ids, triggered_by


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """Evaluate dynamic rules for the requested collections."""
    from opensearch_client import get_client

    tenant_id, collection_ids, triggered_by = _targets(event)

    # get_client() reads OPENSEARCH_ENDPOINT from the environment and takes no
    # arguments. The old conditional passed it positionally whenever the variable
    # WAS set -- i.e. always, in a real deployment -- so this crashed every run.
    client = get_client()

    if not tenant_id:
        # A bare EventBridge schedule carries no tenant, so this is the
        # fan-out path: enumerate work across tenants and evaluate each
        # collection inside its OWN tenant scope.
        #
        # Isolation: the tenant is read off each row (never from the event), and
        # every read/write below runs through a tenant-scoped repository for that
        # one tenant. See ``infra/sweep.py`` for why this cannot leak to the API.
        if collection_ids:
            logger.error(
                "collection_ids supplied without a tenant — refusing to guess a tenant scope",
                extra={"count": len(collection_ids)},
            )
            metrics.add_metric(name="RuleEvaluationMissingTenant", unit=MetricUnit.Count, value=1)
            return {"status": "invalid", "evaluated": 0, "reason": "no tenant scope"}
        return _sweep_all_tenants(client, triggered_by)

    return _evaluate_tenant(client, tenant_id, collection_ids, triggered_by)


@tracer.capture_method
def _sweep_all_tenants(client: Any, triggered_by: str) -> dict[str, Any]:
    """Evaluate every tenant's rule-driven collections (scheduled fan-out)."""
    from infra.sweep import CollectionsSweepScanner

    scanner = CollectionsSweepScanner(TABLE_NAME)
    totals = {"added": 0, "removed": 0}
    evaluated = 0
    failed = 0
    tenants: set[str] = set()

    for target in scanner.iter_collections():
        if target.membership_type == MembershipType.MANUAL.value:
            continue
        if target.status != "active":
            continue
        tenants.add(target.tenant_id)
        try:
            stats = evaluate_collection(
                client,
                target.tenant_id,
                target.collection_id,
                triggered_by=triggered_by,
            )
            totals["added"] += stats["added"]
            totals["removed"] += stats["removed"]
            evaluated += 1
        except Exception:  # noqa: BLE001 - isolate per collection
            failed += 1
            logger.exception(
                "Collection evaluation failed",
                extra={
                    "tenant_id": target.tenant_id,
                    "collection_id": target.collection_id,
                },
            )
            metrics.add_metric(name="RuleEvaluationFailed", unit=MetricUnit.Count, value=1)

    metrics.add_metric(name="RuleEvaluations", unit=MetricUnit.Count, value=evaluated)
    metrics.add_metric(name="RuleAssetsAdded", unit=MetricUnit.Count, value=totals["added"])
    metrics.add_metric(name="RuleAssetsRemoved", unit=MetricUnit.Count, value=totals["removed"])
    logger.info(
        "Scheduled sweep complete",
        extra={
            "tenants": len(tenants),
            "evaluated": evaluated,
            "failed": failed,
            **totals,
        },
    )
    # Per-collection isolation keeps one bad collection from stopping the sweep,
    # but the run must not report success when work was lost: a swallowed
    # RuleQueryFailedError means membership was deliberately NOT reconciled, and
    # a caller that sees "ok" has no reason to alarm or retry.
    return {
        "status": "ok" if failed == 0 else "partial",
        "tenants": len(tenants),
        "evaluated": evaluated,
        "failed": failed,
        **totals,
    }


@tracer.capture_method
def _evaluate_tenant(
    client: Any, tenant_id: str, collection_ids: list[str], triggered_by: str
) -> dict[str, Any]:
    """Evaluate one tenant's collections (explicitly targeted invocation)."""
    repository = CollectionsRepository(TABLE_NAME, tenant_id)

    if not collection_ids:
        # Discover the tenant's rule-driven collections, paging to exhaustion —
        # stopping at the first page would silently leave later collections
        # never evaluated.
        cursor: str | None = None
        while True:
            page, cursor = repository.list_collections(limit=200, cursor=cursor)
            collection_ids.extend(
                c.collection_id for c in page if c.membership_type != MembershipType.MANUAL.value
            )
            if not cursor:
                break

    totals = {"added": 0, "removed": 0}
    evaluated = 0
    failed = 0
    for collection_id in collection_ids:
        try:
            stats = evaluate_collection(client, tenant_id, collection_id, triggered_by=triggered_by)
            totals["added"] += stats["added"]
            totals["removed"] += stats["removed"]
            evaluated += 1
        except Exception:  # noqa: BLE001 - isolate per collection
            failed += 1
            logger.exception("Collection evaluation failed", extra={"collection_id": collection_id})
            metrics.add_metric(name="RuleEvaluationFailed", unit=MetricUnit.Count, value=1)

    metrics.add_metric(name="RuleEvaluations", unit=MetricUnit.Count, value=evaluated)
    metrics.add_metric(name="RuleAssetsAdded", unit=MetricUnit.Count, value=totals["added"])
    metrics.add_metric(name="RuleAssetsRemoved", unit=MetricUnit.Count, value=totals["removed"])
    # See _sweep_all_tenants: isolation must not be reported as success.
    return {
        "status": "ok" if failed == 0 else "partial",
        "evaluated": evaluated,
        "failed": failed,
        **totals,
    }
