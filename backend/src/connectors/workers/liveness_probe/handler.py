"""Scheduled connector-liveness probe.

Runs on a schedule (fleet-wide, not tenant-scoped) and, per connector:

1. **Re-verifies delivery config:** EventBridge rule enabled + S3 notification configured
   + source-bucket read access. A config failure flags the connector degraded via
   ``config_verification_failed`` — but *mere event silence never does* (a quiet bucket is
   healthy; a genuine stall is caught by the queue-non-empty + no-ingest band).
2. **Stamps ``last_successful_ingest`` (6.6):** derived from the connector's existing
   ``ObjectsIngested`` metric, so the "no ingest > 30 min while queue non-empty" band can fire —
   no per-object write path required.
3. **Emits the ``HumanReviewBacklog`` gauge:** gives the windowed backlog chart a real
   CloudWatch time-series (the backlog itself is only a DynamoDB count).

Self-contained (boto3 + the connector domain layer), matching the other connector workers.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

try:  # pragma: no cover - runtime path (domain layer unpacks at root)
    from domain import provisioning as run_state
    from domain.keys import connector_pk, status_gsi2pk
    from domain.liveness import (
        build_backlog_metric_datum,
        evaluate_config_verification,
        ingest_count_window,
        latest_ingest_series,
        realtime_metric_expression,
    )
    from domain.naming import ConnectorResourceNames
    from domain.queue_stats import (
        DEBOUNCE_MS,
        QUEUE_STATS_MESSAGE_TYPE,
        build_item_stats,
        build_realtime_payload,
        tenant_channel,
    )
    from domain.route_refilter import (
        ROUTE_PATTERN_VERSION,
        STALE_FIELD,
        VERSION_FIELD,
        plan_route_reconcile,
    )
    from domain.version_retention import (
        EFFECTIVE_FIELD,
        RETENTION_CHANGED,
        effective_policy,
        policy_changed,
        retention_changed_detail,
    )
    from infra import satellite_directory
    from infra.queue_stats_gateway import (
        sample_depths,
        stamp_queue_stats,
        try_acquire_sample_slot,
    )
except ImportError:  # pragma: no cover - test path (backend/src root)
    from connectors.domain import provisioning as run_state
    from connectors.domain.keys import connector_pk, status_gsi2pk
    from connectors.domain.liveness import (
        build_backlog_metric_datum,
        evaluate_config_verification,
        ingest_count_window,
        latest_ingest_series,
        realtime_metric_expression,
    )
    from connectors.domain.naming import ConnectorResourceNames
    from connectors.domain.queue_stats import (
        DEBOUNCE_MS,
        QUEUE_STATS_MESSAGE_TYPE,
        build_item_stats,
        build_realtime_payload,
        tenant_channel,
    )
    from connectors.domain.route_refilter import (
        ROUTE_PATTERN_VERSION,
        STALE_FIELD,
        VERSION_FIELD,
        plan_route_reconcile,
    )
    from connectors.domain.version_retention import (
        EFFECTIVE_FIELD,
        RETENTION_CHANGED,
        effective_policy,
        policy_changed,
        retention_changed_detail,
    )
    from connectors.infra import satellite_directory
    from connectors.infra.queue_stats_gateway import (
        sample_depths,
        stamp_queue_stats,
        try_acquire_sample_slot,
    )

logger = Logger()
tracer = Tracer()
metrics = Metrics()

CONNECTORS_TABLE = os.environ.get("CONNECTORS_TABLE", "")
HUMAN_REVIEW_TABLE = os.environ.get("HUMAN_REVIEW_TABLE", "")
CONNECTOR_METRICS_NAMESPACE = "MediaLake/Connectors"
INGEST_LOOKBACK_HOURS = 2
MAX_CONNECTORS = 500

_names = ConnectorResourceNames.from_env()
_dynamodb: Any = None
_events: Any = None
_v2: Any = None
_s3: Any = None
_cloudwatch: Any = None
_sqs: Any = None


def _ddb() -> Any:
    global _dynamodb  # noqa: PLW0603
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


def _events_client() -> Any:
    global _events  # noqa: PLW0603
    if _events is None:
        _events = boto3.client("events")
    return _events


def _v2_client() -> Any:
    global _v2  # noqa: PLW0603
    if _v2 is None:
        _v2 = boto3.client("eventbridgev2")
    return _v2


def _s3_client() -> Any:
    global _s3  # noqa: PLW0603
    if _s3 is None:
        _s3 = boto3.client("s3")
    return _s3


def _cw_client() -> Any:
    global _cloudwatch  # noqa: PLW0603
    if _cloudwatch is None:
        _cloudwatch = boto3.client("cloudwatch")
    return _cloudwatch


def _sqs_client() -> Any:
    global _sqs  # noqa: PLW0603
    if _sqs is None:
        _sqs = boto3.client("sqs")
    return _sqs


def _error_code(exc: ClientError) -> str:
    return exc.response.get("Error", {}).get("Code", "")


# ---------------------------------------------------------------------------
# Config verification (each gather never false-flags on a transient/ambiguous error)
# ---------------------------------------------------------------------------


def _rule_enabled(events_client: Any, rule_name: str) -> bool:
    try:
        return events_client.describe_rule(Name=rule_name).get("State") == "ENABLED"
    except ClientError as exc:
        # Definitively missing → disabled; anything else is unknown → don't false-flag.
        return _error_code(exc) not in ("ResourceNotFoundException",)


def _subscribers_running(v2_client: Any, arns: list[str]) -> bool:
    """Every one of the connector's V2 subscribers exists, runs, and is not revoked."""
    for arn in arns:
        try:
            sub = v2_client.describe_subscriber(SubscriberArn=arn)
        except ClientError as exc:
            # Definitively missing → broken; anything else is unknown → don't false-flag.
            if _error_code(exc) == "ResourceNotFoundException":
                return False
            continue
        if sub.get("Revoked") or sub.get("State") != "RUNNING":
            return False
    return True


def _subscriber_arns(connector: dict) -> list[str]:
    raw = connector.get("event_bridge_subscriber_arns") or ""
    return [a for a in str(raw).split(",") if a]


def _notification_configured(s3_client: Any, bucket: str) -> bool:
    if not bucket:
        return False
    try:
        resp = s3_client.get_bucket_notification_configuration(Bucket=bucket)
        return "EventBridgeConfiguration" in resp
    except ClientError:
        # Can't read the config → ambiguous; only flag when we positively know it's absent.
        return True


def _access_ok(s3_client: Any, bucket: str) -> bool:
    if not bucket:
        return False
    try:
        s3_client.head_bucket(Bucket=bucket)
        return True
    except ClientError as exc:
        code = _error_code(exc)
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        # Only a genuinely-missing bucket is a config failure. A 403 is ambiguous — the probe's
        # own role cannot read customer cross-account buckets, so treating AccessDenied as
        # "degraded" would false-flag healthy connectors. Don't flag on 403.
        return not (code in ("404", "NoSuchBucket") or status == 404)


def verify_connector_config(
    connector: dict, *, events_client: Any, s3_client: Any, v2_client: Any = None
):
    """Gather + decide the connector's config-verification outcome.

    A connector routed through the EventsV2 bus records its subscriber ARNs and has
    no classic rule, so its route is verified on those subscribers; a connector
    still on a classic rule (outside the bus Region) is verified on the rule.
    """
    connector_id = connector.get("connector_id", "")
    bucket = (connector.get("config") or {}).get("bucketName", "")
    arns = _subscriber_arns(connector)
    if arns and v2_client is not None:
        route_enabled = _subscribers_running(v2_client, arns)
    else:
        route_enabled = _rule_enabled(events_client, _names.eventbridge_rule(connector_id))
    return evaluate_config_verification(
        rule_enabled=route_enabled,
        notification_configured=_notification_configured(s3_client, bucket),
        access_ok=_access_ok(s3_client, bucket),
    )


def probe_last_ingest(cw_client: Any, connector_id: str, *, now: datetime) -> str | None:
    """Most-recent realtime ObjectsIngested timestamp for the connector (or None)."""
    try:
        resp = cw_client.get_metric_data(
            MetricDataQueries=[
                {
                    "Id": "ingested",
                    "Expression": realtime_metric_expression("ObjectsIngested", connector_id, 300),
                    "Period": 300,
                    "ReturnData": True,
                }
            ],
            StartTime=now - timedelta(hours=INGEST_LOOKBACK_HOURS),
            EndTime=now,
        )
        (series,) = resp.get("MetricDataResults") or [{}]
        return latest_ingest_series(series.get("Timestamps", []), series.get("Values", []))
    except (ClientError, ValueError):
        return None


def probe_ingest_count(
    cw_client: Any, connector_id: str, *, start: datetime, end: datetime, period: int = 300
) -> int | None:
    """Objects the connector ingested in ``[start, end)`` (realtime and sync), or ``None``."""
    try:
        total = 0.0
        kwargs: dict[str, Any] = {
            "MetricDataQueries": [
                {
                    "Id": "count",
                    "Expression": realtime_metric_expression(
                        "ObjectsIngested", connector_id, period, origin=None
                    ),
                    "Period": period,
                    "ReturnData": True,
                }
            ],
            "StartTime": start,
            "EndTime": end,
        }
        while True:
            resp = cw_client.get_metric_data(**kwargs)
            for series in resp.get("MetricDataResults") or []:
                if series.get("StatusCode") not in (None, "Complete", "PartialData"):
                    return None
                total += sum(float(v) for v in series.get("Values") or [])
            token = resp.get("NextToken")
            if not token:
                return int(round(total))
            kwargs["NextToken"] = token
    except (ClientError, ValueError):
        return None


def _advance_ingest_count(
    connectors_table: Any, tenant_id: str, connector: dict, *, cw_client: Any, now: datetime
) -> None:
    """Add the next closed window of ingests to ``object_count`` (once per window).

    ``object_count`` was created at 0 and never written, so every connector read 0
    objects, including in the delete dialog. The write is
    conditional on the watermark this probe read, so a concurrent or retried sweep
    cannot add the same window twice.
    """
    connector_id = connector.get("connector_id", "")
    prev = connector.get("ingest_counted_until")
    window = ingest_count_window(
        counted_until=prev, created_at=connector.get("created_at"), now=now
    )
    if window is None:
        return
    start, end = window
    count = probe_ingest_count(cw_client, connector_id, start=start, end=end)
    if count is None:
        return
    values: dict[str, Any] = {":n": count, ":zero": 0, ":end": end.isoformat()}
    if prev:
        condition = "ingest_counted_until = :prev"
        values[":prev"] = prev
    else:
        condition = "attribute_not_exists(ingest_counted_until)"
    try:
        connectors_table.update_item(
            Key={"PK": connector_pk(tenant_id, connector_id), "SK": "INFO"},
            UpdateExpression=(
                "SET object_count = if_not_exists(object_count, :zero) + :n, "
                "ingest_counted_until = :end"
            ),
            ConditionExpression=condition,
            ExpressionAttributeValues=values,
        )
    except ClientError as exc:
        if _error_code(exc) != "ConditionalCheckFailedException":
            raise
        # Another sweep advanced it first; that sweep counted this window.


def _human_review_count(hr_table: Any, tenant_id: str, connector_id: str) -> int:
    if hr_table is None:
        return 0
    try:
        resp = hr_table.query(
            KeyConditionExpression=Key("PK").eq(connector_pk(tenant_id, connector_id))
            & Key("SK").begins_with("HUMAN_REVIEW#"),
            Select="COUNT",
        )
        return resp.get("Count", 0)
    except ClientError:
        return 0


def _scan_connectors(connectors_table: Any) -> list[dict]:
    items: list[dict] = []
    start_key: dict | None = None
    while len(items) < MAX_CONNECTORS:
        # A deleted connector keeps its INFO row (soft delete) but has no routes; probing
        # it would report a broken config and raise the connectors health band.
        kwargs: dict[str, Any] = {
            "FilterExpression": Attr("SK").eq("INFO") & Attr("status").ne("deleted")
        }
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        resp = connectors_table.scan(**kwargs)
        items.extend(resp.get("Items", []))
        start_key = resp.get("LastEvaluatedKey")
        if not start_key:
            break
    return items[:MAX_CONNECTORS]


def sweep_stalled_provisioning(
    connectors_table: Any, connectors: list[dict], *, now: datetime
) -> int:
    """Mark a provisioning run that stopped updating ``failed`` (``PROVISIONING_STALLED``).

    A run updates its record before every step and the worker's own limit is five minutes,
    so a run with no update for fifteen is dead: its Lambda was killed, or never started.
    Without this a connector would stay ``provisioning`` for ever, refusing every command.
    The write is conditional on the block the sweep read, so a run that moved on meanwhile
    is left alone. Returns how many runs were failed.
    """
    from shared_utilities import publish_realtime  # noqa: PLC0415
    from shared_utilities.event_constants import EventSources  # noqa: PLC0415

    failed = 0
    for connector in connectors:
        connector_id = connector.get("connector_id", "")
        tenant_id = connector.get("tenant_id", "")
        if not connector_id or not tenant_id or not run_state.is_stalled(connector, now):
            continue
        updates = run_state.stalled_updates(connector, now)
        seen = run_state.of(connector).get("updated_at")
        try:
            values: dict[str, Any] = {
                ":status": updates["status"],
                ":msg": updates["status_message"],
                ":block": updates["provisioning"],
                ":gsi2pk": status_gsi2pk(tenant_id, updates["status"]),
                ":now": now.isoformat(),
                ":deleted": "deleted",
            }
            guard = "attribute_exists(PK) AND #s <> :deleted"
            if seen:
                guard += " AND #p.updated_at = :seen"
                values[":seen"] = seen
            connectors_table.update_item(
                Key={"PK": connector_pk(tenant_id, connector_id), "SK": "INFO"},
                UpdateExpression=(
                    "SET #s = :status, status_message = :msg, #p = :block, "
                    "GSI2PK = :gsi2pk, updated_at = :now"
                ),
                ConditionExpression=guard,
                ExpressionAttributeNames={"#s": "status", "#p": "provisioning"},
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if _error_code(exc) != "ConditionalCheckFailedException":
                logger.exception(
                    "Stalled provisioning not failed", extra={"connector_id": connector_id}
                )
            continue
        failed += 1
        logger.warning("Provisioning stalled; marked failed", extra={"connector_id": connector_id})
        try:
            publish_realtime(
                source=EventSources.CONNECTORS,
                tenant_id=tenant_id,
                channels=[run_state.tenant_channel(tenant_id)],
                message_type=run_state.MESSAGE_TYPE,
                payload=run_state.frame(connector_id, updates["status"], updates["provisioning"]),
                coalesce_key=connector_id,
            )
        except Exception:  # noqa: BLE001 — the record is the truth; the frame is a push
            logger.warning("Provisioning frame not published", extra={"connector_id": connector_id})
    return failed


def _persist_signals(
    connectors_table: Any,
    tenant_id: str,
    connector_id: str,
    *,
    config_failed: bool,
    reasons: list[str],
    last_ingest: str | None,
    now_iso: str,
) -> None:
    set_parts = [
        "config_verification_failed = :cvf",
        "config_verification_reasons = :cvr",
        "health_check.last_check = :now",
        "updated_at = :now",
    ]
    values: dict[str, Any] = {":cvf": config_failed, ":cvr": reasons, ":now": now_iso}
    if last_ingest:
        set_parts.append("last_successful_ingest = :lsi")
        values[":lsi"] = last_ingest
    connectors_table.update_item(
        Key={"PK": connector_pk(tenant_id, connector_id), "SK": "INFO"},
        UpdateExpression="SET " + ", ".join(set_parts),
        ExpressionAttributeValues=values,
    )


def _sample_queue_stats_floor(
    connectors_table: Any,
    sqs_client: Any,
    tenant_id: str,
    connector_id: str,
    *,
    human_review_pending: int,
    now: datetime,
) -> None:
    """Queue-stats convergence floor (best-effort).

    The event-driven sampler (workers/queue_stats) covers active connectors;
    this 5-minute pass covers paused/quiet ones whose queues change without
    emitting events. Shares the sampler's debounce slot so it never doubles up
    with a just-taken event-driven sample, and publishes on the same realtime
    channel so subscribers can't tell the floor from the live path.
    """
    from shared_utilities import publish_realtime
    from shared_utilities.event_constants import EventSources

    item = try_acquire_sample_slot(
        connectors_table,
        tenant_id,
        connector_id,
        now_ms=int(now.timestamp() * 1000),
        interval_ms=DEBOUNCE_MS,
    )
    if item is None:  # an event-driven sample landed within the last second
        return
    depths = sample_depths(sqs_client, item)
    stats = build_item_stats(
        queue_depth=depths["queue_depth"],
        sqs_dlq_depth=depths["sqs_dlq_depth"],
        lambda_dlq_depth=depths["lambda_dlq_depth"],
        human_review_pending=human_review_pending,
        sampled_at=now.isoformat(),
    )
    stamp_queue_stats(connectors_table, tenant_id, connector_id, stats)
    publish_realtime(
        source=EventSources.CONNECTORS,
        tenant_id=tenant_id,
        channels=[tenant_channel(tenant_id)],
        message_type=QUEUE_STATS_MESSAGE_TYPE,
        payload=build_realtime_payload(connector_id, stats),
        coalesce_key=connector_id,
    )


#: AWS error codes that mean the role or the rule write was refused.
_DENIED_CODES = frozenset({"AccessDenied", "AccessDeniedException", "UnauthorizedOperation"})


class RouteRefilterDenied(Exception):  # noqa: N818 — a named outcome, not an error type
    """A route in another account could not be reached: role not assumable or PutRule refused."""


def reconcile_routes(
    connectors_table: Any,
    connectors: list[dict],
    *,
    v2_client: Any,
    events_client_for: Any,
    remote_events_client_for: Any = None,
    main_account: str,
    main_region: str,
) -> dict[str, int]:
    """Re-filter routes built with an older event pattern, a few per run.

    Adding a detail type to the shared S3 list
    changes no connector record, so existing routes keep the old one until they are
    re-filtered here. ``events_client_for(region)`` returns a classic EventBridge
    client for the Region a classic rule lives in. ``remote_events_client_for(item)``
    returns one that has assumed the role for a route in another account (cross-account,
    satellite) and raises :class:`RouteRefilterDenied` when it cannot; that connector
    keeps ``route_pattern_stale`` and is retried next run. One failure is logged and
    retried next run; it never stops the sweep.
    """
    refilter, mark_stale = plan_route_reconcile(
        connectors, main_account=main_account, main_region=main_region
    )
    done = failed = denied = 0
    for item in refilter:
        connector = item["connector"]
        try:
            if item["location"] == "remote":
                if remote_events_client_for is None:
                    raise RouteRefilterDenied("no credentials for a route in another account")
                try:
                    client = remote_events_client_for(item)
                    client.put_rule(
                        Name=item["rule_name"], EventPattern=item["pattern"], State="ENABLED"
                    )
                except ClientError as exc:
                    if exc.response.get("Error", {}).get("Code") not in _DENIED_CODES:
                        raise
                    raise RouteRefilterDenied(str(exc)) from exc
            elif item["location"] == "v2":
                for arn in item["subscriber_arns"]:
                    v2_client.update_subscriber(
                        SubscriberArn=arn,
                        FilterConfiguration={
                            "Filters": [{"Scope": "DATA", "Pattern": item["pattern"]}]
                        },
                    )
            else:
                events_client_for(item["region"]).put_rule(
                    Name=item["rule_name"], EventPattern=item["pattern"], State="ENABLED"
                )
            connectors_table.update_item(
                Key={
                    "PK": connector_pk(connector["tenant_id"], connector["connector_id"]),
                    "SK": "INFO",
                },
                UpdateExpression="SET #v = :v REMOVE #s",
                ExpressionAttributeNames={"#v": VERSION_FIELD, "#s": STALE_FIELD},
                ExpressionAttributeValues={":v": ROUTE_PATTERN_VERSION},
            )
            done += 1
        except RouteRefilterDenied as exc:
            denied += 1
            logger.warning(
                "Route re-filter denied; connector stays stale",
                extra={"connector_id": connector.get("connector_id"), "reason": str(exc)},
            )
            if not connector.get(STALE_FIELD):
                mark_stale.append(connector)
        except Exception:  # noqa: BLE001 — retried on the next run
            failed += 1
            logger.exception(
                "Route re-filter failed", extra={"connector_id": connector.get("connector_id")}
            )
    for connector in mark_stale:
        try:
            connectors_table.update_item(
                Key={
                    "PK": connector_pk(connector["tenant_id"], connector["connector_id"]),
                    "SK": "INFO",
                },
                UpdateExpression="SET #s = :t",
                ExpressionAttributeNames={"#s": STALE_FIELD},
                ExpressionAttributeValues={":t": True},
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "Could not mark route stale", extra={"connector_id": connector.get("connector_id")}
            )
    metrics.add_metric(name="ConnectorRoutesRefiltered", unit=MetricUnit.Count, value=done)
    metrics.add_metric(name="ConnectorRouteRefilterFailed", unit=MetricUnit.Count, value=failed)
    metrics.add_metric(name="RouteRefilterDenied", unit=MetricUnit.Count, value=denied)
    return {
        "refiltered": done,
        "refilter_failed": failed,
        "refilter_denied": denied,
        "marked_stale": len(mark_stale),
    }


#: How often a match_s3 connector's retention is re-read from its bucket. A bucket's
#: lifecycle and versioning change without an S3 event, so this is the only way the
#: catalog notices.
RETENTION_REFRESH_HOURS = 24
#: Connectors re-evaluated per probe run.
RETENTION_BUDGET_PER_RUN = 20


def _publish_retention_change(connector: dict, detail: dict) -> None:
    """Audit a retention change the probe found (best-effort, like its other signals)."""
    from shared_utilities.events import publish_detail  # noqa: PLC0415

    try:
        publish_detail(
            "media-lake.connectors",
            RETENTION_CHANGED,
            detail,
            tenant_id=connector.get("tenant_id"),
            event_bus_name=os.environ.get("EVENT_BUS_NAME"),
        )
    except Exception:  # noqa: BLE001 — the stored policy is the source of truth
        logger.exception(
            "Retention change not published", extra={"connector_id": connector.get("connector_id")}
        )


def refresh_retention(
    connectors_table: Any,
    connectors: list[dict],
    *,
    s3_client_for: Any,
    now: datetime,
    push_worker_env: Any = None,
    publish_retention_change: Any = None,
) -> dict[str, int]:
    """Re-evaluate the retention of ``match_s3`` connectors whose evaluation is stale.

    ``s3_client_for(connector)`` returns the S3 client that can read the connector's
    bucket configuration. A change is stored; an unchanged policy only moves its
    ``evaluated_at``. One failure is logged and retried next run.
    """
    cutoff = now - timedelta(hours=RETENTION_REFRESH_HOURS)
    refreshed = changed = 0
    for connector in connectors:
        if refreshed >= RETENTION_BUDGET_PER_RUN:
            break
        current = connector.get(EFFECTIVE_FIELD) or {}
        if (
            current.get("mode") != "match_s3"
            and (connector.get("version_retention") or {}).get("mode") != "match_s3"
        ):
            continue
        try:
            evaluated = datetime.fromisoformat(str(current.get("evaluated_at")))
        except ValueError:
            evaluated = None
        if evaluated is not None and evaluated > cutoff:
            continue
        try:
            policy = effective_policy(connector, s3_client=s3_client_for(connector), now=now)
            connectors_table.update_item(
                Key={
                    "PK": connector_pk(connector["tenant_id"], connector["connector_id"]),
                    "SK": "INFO",
                },
                UpdateExpression="SET #e = :p",
                ExpressionAttributeNames={"#e": EFFECTIVE_FIELD},
                ExpressionAttributeValues={":p": policy},
            )
            refreshed += 1
            if policy_changed(current, policy):
                changed += 1
                if publish_retention_change is not None:
                    publish_retention_change(
                        connector,
                        retention_changed_detail(connector, current, policy, trigger="scheduled"),
                    )
                if push_worker_env is not None and connector.get("lambda_function_name"):
                    push_worker_env(connector["lambda_function_name"], policy)
                logger.info(
                    "Effective version retention changed",
                    extra={"connector_id": connector["connector_id"], "policy": policy},
                )
        except Exception:  # noqa: BLE001 — retried next run
            logger.exception(
                "Retention refresh failed", extra={"connector_id": connector.get("connector_id")}
            )
    return {"retention_refreshed": refreshed, "retention_changed": changed}


def run_probe(
    *,
    connectors_table: Any,
    hr_table: Any,
    events_client: Any,
    s3_client: Any,
    cw_client: Any,
    sqs_client: Any = None,
    v2_client: Any = None,
    now: datetime | None = None,
    reconcile_routes_enabled: bool = False,
    events_client_for: Any = None,
    remote_events_client_for: Any = None,
    s3_client_for: Any = None,
) -> dict[str, int]:
    """Probe every connector; persist signals + emit backlog gauges. Returns a summary.

    ``reconcile_routes_enabled`` also re-filters routes built with an older event
    pattern (:func:`reconcile_routes`); the scheduled handler turns it on.

    ``sqs_client`` enables the queue-stats convergence floor; ``None`` skips it
    (keeps the probe's core sweep independent of the realtime feature).
    """
    now = now or datetime.now(UTC)
    now_iso = now.isoformat()
    connectors = _scan_connectors(connectors_table)
    backlog_data: list[dict] = []
    degraded = 0
    backlogged = 0
    stalled = sweep_stalled_provisioning(connectors_table, connectors, now=now)

    for connector in connectors:
        connector_id = connector.get("connector_id", "")
        tenant_id = connector.get("tenant_id", "")
        if not connector_id or not tenant_id:
            continue
        if run_state.of(connector).get("state") == run_state.RUNNING or run_state.is_provisioning(
            connector
        ):
            # Being built: it has no route, queue or notification to verify yet, and
            # probing it would report a broken config. The run ends it, or the sweep.
            continue
        if run_state.is_awaiting_setup(connector):
            # Built, but the customer's side is not deployed: nothing to verify until a
            # passing setup check makes it active.
            continue
        if connector.get("tick_schedule_name"):
            # A poll connector: no event rule, bucket notification or queue to verify
            # or sample. Its worker records each source's health on its state rows.
            continue
        try:
            verification = verify_connector_config(
                connector, events_client=events_client, s3_client=s3_client, v2_client=v2_client
            )
            last_ingest = probe_last_ingest(cw_client, connector_id, now=now)
            backlog = _human_review_count(hr_table, tenant_id, connector_id)
            _persist_signals(
                connectors_table,
                tenant_id,
                connector_id,
                config_failed=verification.failed,
                reasons=verification.reasons,
                last_ingest=last_ingest,
                now_iso=now_iso,
            )
            _advance_ingest_count(
                connectors_table, tenant_id, connector, cw_client=cw_client, now=now
            )
            if sqs_client is not None:
                _sample_queue_stats_floor(
                    connectors_table,
                    sqs_client,
                    tenant_id,
                    connector_id,
                    human_review_pending=backlog,
                    now=now,
                )
            backlog_data.append(build_backlog_metric_datum(connector_id, backlog, now=now))
            if verification.failed:
                degraded += 1
            if backlog > 0:
                backlogged += 1
        except Exception:  # one bad connector must not abort the fleet sweep
            logger.exception(
                "Liveness probe failed for connector", extra={"connector_id": connector_id}
            )

    _emit_backlog_metrics(cw_client, backlog_data)
    _emit_domain_health_gauge(probed=len(connectors), degraded=degraded, backlogged=backlogged)
    summary = {
        "probed": len(connectors),
        "degraded": degraded,
        "backlog_emitted": len(backlog_data),
        "provisioning_stalled": stalled,
    }
    if reconcile_routes_enabled:
        summary.update(
            reconcile_routes(
                connectors_table,
                [c for c in connectors if c.get("connector_id") and c.get("tenant_id")],
                v2_client=v2_client,
                events_client_for=events_client_for or (lambda region: events_client),  # noqa: ARG005
                remote_events_client_for=remote_events_client_for,
                main_account=os.environ.get("AWS_ACCOUNT_ID", ""),
                main_region=os.environ.get("AWS_REGION", "us-east-1"),
            )
        )
    if s3_client_for is not None:
        summary.update(
            refresh_retention(
                connectors_table,
                [c for c in connectors if c.get("connector_id") and c.get("tenant_id")],
                s3_client_for=s3_client_for,
                now=now,
                push_worker_env=_push_retention_env if s3_client_for is not None else None,
                publish_retention_change=_publish_retention_change,
            )
        )
    metrics.add_metric(name="ConnectorsProbed", unit=MetricUnit.Count, value=len(connectors))
    metrics.add_metric(name="ConnectorsConfigDegraded", unit=MetricUnit.Count, value=degraded)
    logger.info("Liveness probe complete", extra=summary)
    return summary


def _emit_domain_health_gauge(*, probed: int, degraded: int, backlogged: int) -> None:
    """Publish the connectors domain's non-metric health as an EMF gauge.

    Two of this probe's findings cannot be derived from Lambda or queue metrics at
    all. A connector whose EventBridge rule was disabled or whose bucket
    notification was removed ingests nothing and errors on nothing — by metrics it
    is indistinguishable from a bucket where no files arrived. And a human-review
    backlog is a table count, not a queue depth. Without this the band timeline
    would show a silently broken fleet as quiet.

    This probe is already scheduled for its own reasons, so the gauge costs one
    extra log line per sweep and needs no new schedule — which is what keeps it
    inside the rule that nothing polls for health's sake.

    A sweep that probed nothing publishes ``unknown``, not ``healthy``: a deployment
    with no connectors has told us nothing about whether connector ingestion works.
    Config failure is ``degraded`` rather than ``error`` because the rest of the
    fleet keeps ingesting; the affected connector's own page carries the detail.
    """
    from shared_utilities.health import HealthBand
    from shared_utilities.health_gauge import emit_health_gauges

    if probed == 0:
        signals: dict[str, Any] = {}
    else:
        signals = {
            "config-verification": (HealthBand.DEGRADED if degraded else HealthBand.HEALTHY),
            "human-review-backlog": (HealthBand.DEGRADED if backlogged else HealthBand.HEALTHY),
        }

    try:
        emit_health_gauges("connectors", signals)
    except Exception:  # noqa: BLE001 - telemetry must not fail the sweep
        logger.warning("Could not publish the connectors health gauge")


def _emit_backlog_metrics(cw_client: Any, data: list[dict]) -> None:
    """PutMetricData the HumanReviewBacklog gauges in CloudWatch batches of 20."""
    for i in range(0, len(data), 20):
        try:
            cw_client.put_metric_data(
                Namespace=CONNECTOR_METRICS_NAMESPACE, MetricData=data[i : i + 20]
            )
        except ClientError:
            logger.warning("Failed to emit HumanReviewBacklog batch")


@tracer.capture_lambda_handler
@metrics.log_metrics
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, int]:  # noqa: ARG001
    """Scheduled entry point — sweeps the fleet."""
    if not CONNECTORS_TABLE:
        logger.error("CONNECTORS_TABLE not set — cannot run liveness probe")
        return {"probed": 0, "degraded": 0, "backlog_emitted": 0}
    ddb = _ddb()
    return run_probe(
        connectors_table=ddb.Table(CONNECTORS_TABLE),
        hr_table=ddb.Table(HUMAN_REVIEW_TABLE) if HUMAN_REVIEW_TABLE else None,
        events_client=_events_client(),
        s3_client=_s3_client(),
        cw_client=_cw_client(),
        sqs_client=_sqs_client(),
        v2_client=_v2_client(),
        reconcile_routes_enabled=True,
        events_client_for=_events_client_for,
        remote_events_client_for=_remote_events_client_for,
        s3_client_for=_bucket_config_client_for,
    )


def _push_retention_env(function_name: str, policy: dict) -> None:
    """Set the Worker's VERSION_RETENTION to ``policy`` (other env vars untouched)."""
    import json  # noqa: PLC0415

    client = boto3.client("lambda")
    current = client.get_function_configuration(FunctionName=function_name)
    env = dict((current.get("Environment") or {}).get("Variables") or {})
    env["VERSION_RETENTION"] = json.dumps(policy, default=str)
    client.update_function_configuration(FunctionName=function_name, Environment={"Variables": env})


def _bucket_config_client_for(connector: dict) -> Any:
    """An S3 client for the bucket's Region. Same-account buckets only: a
    cross-account bucket's configuration is re-read when the connector is updated."""
    account = str(connector.get("deployment_account_id") or "")
    if account and account != os.environ.get("AWS_ACCOUNT_ID", account):
        raise RuntimeError("cross-account bucket: re-evaluated on connector update")
    region = (
        (connector.get("config") or {}).get("bucketRegion")
        or connector.get("bucket_region")
        or os.environ.get("AWS_REGION")
    )
    return boto3.client("s3", region_name=region)


def _remote_events_client_for(item: dict[str, Any]) -> Any:
    """EventBridge client in the account a route lives in, through its satellite's role.

    Reads the satellite's provisioning role and external id from the satellite
    directory, assumes the role as ``ml-route-refilter`` and returns a client for the
    route's Region. Raises :class:`RouteRefilterDenied` when no satellite is known for
    the account or the role cannot be assumed.
    """
    creds_source = item["credentials"]
    satellite = satellite_directory.satellite_for_account(
        creds_source["tenant_id"], creds_source["account_id"], active_only=False
    )
    role_arn = (satellite or {}).get("provisioningRoleArn") or ""
    external_id = (satellite or {}).get("externalId") or ""
    if not (role_arn and external_id):
        raise RouteRefilterDenied(f"no provisioning role for account {creds_source['account_id']}")
    try:
        creds = boto3.client("sts").assume_role(
            RoleArn=role_arn,
            RoleSessionName="ml-route-refilter",
            ExternalId=external_id,
            DurationSeconds=900,
        )["Credentials"]
    except ClientError as exc:
        raise RouteRefilterDenied(f"AssumeRole refused for {role_arn}: {exc}") from exc
    return boto3.client(
        "events",
        region_name=item["region"],
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
    )


_regional_events: dict[str, Any] = {}


def _events_client_for(region: str) -> Any:
    """Classic EventBridge client for the Region a connector's classic rule lives in."""
    if not region or region == os.environ.get("AWS_REGION"):
        return _events_client()
    if region not in _regional_events:
        _regional_events[region] = boto3.client("events", region_name=region)
    return _regional_events[region]
