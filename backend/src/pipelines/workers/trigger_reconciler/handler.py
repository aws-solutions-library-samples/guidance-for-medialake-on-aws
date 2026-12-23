"""Compound-trigger reconciler — the repair path for the asset-conditions-trigger.

The trigger worker's state machine is correct when every constituent event is
delivered. The platform does not promise that: ``publish_event`` swallows
``PutEvents`` failures, an EventBridge target can drop under sustained
throttling, and a delivery can be acknowledged after the row moved but before the
start landed. Each of those leaves a row that is *true* in the assets service and
*stuck* in the trigger-state table. This scheduled Lambda finds those rows and
finishes them.

Two repairs, both idempotent
----------------------------
1. **Re-drive.** A row that is ``eligible`` (never leased) or ``pending_start`` with an
   expired lease, and has been that way longer than the grace period, is re-driven:
   a ``TriggerReconcileRequested`` message is put on the pipeline's own trigger
   queue. The trigger worker — the single start path — takes it from there under
   the SAME deterministic execution name, so a re-drive can never start twice.

2. **Backfill.** A row ``pending`` on exactly one condition for longer than the grace
   period has its missing condition read from the assets service (SigV4, the same
   client the catalog uses) and, if the fact holds there, recorded as an observation
   exactly as if the lost event had arrived. If that makes the row eligible, it is
   re-driven in the same pass.

Why "exactly one" missing: a row missing every condition has seen nothing yet and
is more likely a genuinely early asset than a lost event; backfilling it would turn
this Lambda into a poller over every asset in the tenant. One missing is the
signature of a lost or late event.

Scope and cost
--------------
Runs every 15 minutes. Queries the table's sparse ``OPEN`` index (spec
pipeline-state-live-entities) in its eight shards for trigger rows that still
have a start to make and were last written before the grace period; the trigger
repository writes the index attributes only on such rows, so the read never touches
node state rows (the same table holds them) and costs what the open rows cost. It
groups the rows by pipeline and resolves each pipeline's compiled ``TriggerSpec``
once from its stored configuration. Asset reads are one ``GET`` per backfill
candidate. Every action is counted so a spike in re-drives is visible as a symptom
of lost events, which is what it is.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.sqs_send import send_message
from shared_utilities.time_utils import utc_iso
from shared_utilities.trigger_envelope import OriginKind, build_envelope

logger = Logger()
tracer = Tracer()
metrics = Metrics()

TRIGGER_STATE_TABLE = os.environ.get("TRIGGER_STATE_TABLE", "")
PIPELINES_TABLE = os.environ.get("PIPELINES_TABLE", "")
#: Asset reads go to the platform's single shared API endpoint
#: (``PLATFORM_API_BASE_URL``, resolved lazily by ``shared_utilities.service_urls``).
#: A row must be stuck at least this long before it is repaired — the normal path
#: is the trigger worker, and this must never race a delivery that is seconds away.
GRACE_MINUTES = int(os.environ.get("TRIGGER_RECONCILE_GRACE_MINUTES", "20"))
#: Bound on rows repaired per invocation so one bad day cannot exhaust the Lambda.
MAX_REPAIRS_PER_RUN = int(os.environ.get("TRIGGER_RECONCILE_MAX_REPAIRS", "200"))

RECONCILE_DETAIL_TYPE = "TriggerReconcileRequested"
#: The sparse index of open trigger rows (``infra/constructs/data/pipeline_trigger_state_table``).
OPEN_INDEX = "OPEN"

_repo: Any = None
_ddb: Any = None
_sqs: Any = None


def _dynamodb():
    global _ddb  # noqa: PLW0603
    if _ddb is None:
        import boto3  # noqa: PLC0415

        _ddb = boto3.resource("dynamodb")
    return _ddb


def _sqs_client():
    global _sqs  # noqa: PLW0603
    if _sqs is None:
        import boto3  # noqa: PLC0415

        _sqs = boto3.client("sqs")
    return _sqs


def _state_repo():
    global _repo  # noqa: PLW0603
    if _repo is None:
        from infra.trigger_state_repository import TriggerStateRepository  # noqa: PLC0415

        _repo = TriggerStateRepository(TRIGGER_STATE_TABLE, dynamodb_resource=_dynamodb())
    return _repo


# ---------------------------------------------------------------------------
# Pipeline spec resolution
# ---------------------------------------------------------------------------


@dataclass
class PipelineTrigger:
    spec: Any  # TriggerSpec
    queue_url: str
    tenant_id: str
    pipeline_id: str


def _load_pipeline_trigger(tenant_id: str, pipeline_id: str) -> PipelineTrigger | None:
    """The pipeline's compiled compound spec + its trigger queue URL, or None.

    None when the pipeline is gone, not deployed, or no longer carries an
    ``asset-conditions-trigger`` — in every case the stale rows are left to TTL.
    """
    from domain.trigger_conditions import TriggerSpec  # noqa: PLC0415

    table = _dynamodb().Table(PIPELINES_TABLE)
    item = table.get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": f"PIPELINE#{pipeline_id}"}).get(
        "Item"
    )
    if not item or str(item.get("status") or "") != "deployed":
        return None
    manifest = item.get("resource_manifest") or "{}"
    manifest = json.loads(manifest) if isinstance(manifest, str) else manifest
    queue_arn = str(manifest.get("sqs_queue_arn") or "")
    if not queue_arn:
        return None
    configuration = item.get("configuration") or {}
    configuration = json.loads(configuration) if isinstance(configuration, str) else configuration
    trigger_node = next(
        (
            n
            for n in configuration.get("nodes", [])
            if (n.get("nodeType") or n.get("node_type"))
            in ("asset-conditions-trigger", "metadata-trigger")
        ),
        None,
    )
    if trigger_node is None:
        return None
    instance_id = str(trigger_node.get("instanceId") or trigger_node.get("instance_id") or "")
    cfg = trigger_node.get("configuration") or {}
    if (trigger_node.get("nodeType") or trigger_node.get("node_type")) == "metadata-trigger":
        from domain.trigger_conditions import metadata_trigger_config  # noqa: PLC0415

        spec = TriggerSpec.from_config(instance_id, metadata_trigger_config(cfg))
    else:
        spec = TriggerSpec.from_config(
            instance_id,
            {"conditions": cfg.get("conditions") or [], "pairing": cfg.get("pairing") or {}},
        )
    queue_name = queue_arn.rsplit(":", 1)[-1]
    queue_url = _sqs_client().get_queue_url(QueueName=queue_name)["QueueUrl"]
    return PipelineTrigger(
        spec=spec, queue_url=queue_url, tenant_id=tenant_id, pipeline_id=pipeline_id
    )


# ---------------------------------------------------------------------------
# Asset reads (backfill)
# ---------------------------------------------------------------------------


def _asset_get(tenant_id: str, path: str) -> dict[str, Any] | None:
    """SigV4 GET against the assets API; ``None`` on any non-200.

    The base URL is the platform's one shared endpoint (``PLATFORM_API_BASE_URL``,
    read through ``shared_utilities.service_urls`` — the ``/v1`` form, so bare
    resource paths are appended). No per-service URL variable exists any more.
    """
    from infra.sigv4_http import signed_get  # noqa: PLC0415

    from shared_utilities.service_urls import base_url_configured, get_base_url  # noqa: PLC0415

    if not base_url_configured():
        logger.warning("PLATFORM_API_BASE_URL not configured; backfill disabled")
        return None
    url = f"{get_base_url()}/{path.lstrip('/')}"
    resp = signed_get(url, tenant_id=tenant_id)
    if resp.status_code != 200:
        logger.info(
            "Asset read for backfill returned non-200",
            extra={"url": url, "status": resp.status_code},
        )
        return None
    body = resp.json()
    return body.get("data") if isinstance(body, dict) else None


def observation_from_asset_state(cond: Any, tenant_id: str, asset_id: str) -> Any:
    """Read the assets service for ``cond`` and return an Observation, or None.

    Only the read this condition needs; the mapping from the API's camelCase read
    shapes is :func:`domain.trigger_conditions.observation_from_asset_read`, shared
    with the trigger worker's explicit starts.
    """
    from domain.trigger_conditions import (  # noqa: PLC0415
        ConditionKind,
        observation_from_asset_read,
    )

    now = utc_iso()
    if cond.kind is ConditionKind.REPRESENTATION:
        data = _asset_get(tenant_id, f"assets/{asset_id}?include=representations")
        if not data:
            return None
        return observation_from_asset_read(cond, asset=data, seen_at=now, event_id="reconciler")
    data = _asset_get(tenant_id, f"assets/{asset_id}/metadata")
    if not data:
        return None
    return observation_from_asset_read(cond, metadata=data, seen_at=now, event_id="reconciler")


# ---------------------------------------------------------------------------
# Repairs
# ---------------------------------------------------------------------------


def _enqueue_redrive(pt: PipelineTrigger, asset_id: str, execution_name: str) -> None:
    """Put a reconcile event on the pipeline's trigger queue (the single start path)."""
    envelope = build_envelope(
        origin=OriginKind.SERVICE_EVENT,
        subject_asset_ids=[asset_id],
        params={},
        triggered_by="trigger-reconciler",
    )
    event = {
        "source": "media-lake.pipelines",
        "detail-type": RECONCILE_DETAIL_TYPE,
        "detail": {
            "tenant_id": pt.tenant_id,
            "pipeline_id": pt.pipeline_id,
            "asset_id": asset_id,
            "execution_name": execution_name,
            "envelope": envelope,
        },
    }
    send_message(pt.queue_url, event, tenant_id=pt.tenant_id, client=_sqs_client())


@dataclass
class RunReport:
    scanned: int = 0
    redriven: int = 0
    backfilled: int = 0
    backfill_misses: int = 0
    skipped_no_pipeline: int = 0
    errors: list[str] = field(default_factory=list)


def _open_rows(table: Any, now: datetime) -> list[dict[str, Any]]:
    """Every open trigger row last written before ``now - grace``, from the OPEN index.

    ``open_sk`` is ``{updated_at}#{pipeline_id}``, so the key condition is the age
    check: a row written within the grace period belongs to the live path.
    """
    from domain.state_keys import OPEN_SHARDS  # noqa: PLC0415

    cutoff = (now - timedelta(minutes=GRACE_MINUTES)).isoformat().replace("+00:00", "Z")
    rows: list[dict[str, Any]] = []
    for shard in range(OPEN_SHARDS):
        kwargs: dict[str, Any] = {
            "IndexName": OPEN_INDEX,
            "KeyConditionExpression": "open_pk = :pk AND open_sk < :cutoff",
            "ExpressionAttributeValues": {":pk": f"OPEN#{shard}", ":cutoff": cutoff},
        }
        while True:
            page = table.query(**kwargs)
            # Only trigger-state rows (SK=TS#...). The table also holds the trigger's
            # per-pipeline admission ledger (SK=CONC#..., workers/trigger _admit_start);
            # parsing one as a trigger state would raise and stop the whole pass.
            rows.extend(
                item for item in page.get("Items", []) if str(item.get("SK", "")).startswith("TS#")
            )
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return rows


def reconcile(*, now: datetime | None = None) -> RunReport:
    """One pass. Pure orchestration over the repository + asset reads."""
    from domain.trigger_conditions import (  # noqa: PLC0415
        TriggerStatus,
        apply_observation,
    )
    from infra.trigger_state_repository import RevisionConflict  # noqa: PLC0415

    now = now or datetime.now(UTC)
    report = RunReport()
    repo = _state_repo()
    table = _dynamodb().Table(TRIGGER_STATE_TABLE)

    rows = _open_rows(table, now)
    report.scanned = len(rows)

    pipeline_cache: dict[tuple[str, str], PipelineTrigger | None] = {}
    repairs = 0
    for item in rows:
        if repairs >= MAX_REPAIRS_PER_RUN:
            break
        state = repo._from_item(item)  # noqa: SLF001 — same module family
        if state.status is TriggerStatus.STARTED:
            continue  # an index entry the GSI has not caught up with removing
        key = (state.tenant_id, state.pipeline_id)
        if key not in pipeline_cache:
            try:
                pipeline_cache[key] = _load_pipeline_trigger(*key)
            except Exception as exc:  # noqa: BLE001 — one bad pipeline must not stop the sweep
                logger.exception("Failed to load pipeline trigger", extra={"pipeline_id": key[1]})
                report.errors.append(f"{key[1]}: {exc}")
                pipeline_cache[key] = None
        pt = pipeline_cache[key]
        if pt is None:
            report.skipped_no_pipeline += 1
            continue
        spec = pt.spec

        try:
            if state.status is TriggerStatus.ELIGIBLE or (
                state.status is TriggerStatus.PENDING_START and state.is_lease_expired(utc_iso())
            ):
                _enqueue_redrive(pt, state.asset_id, state.execution_name)
                report.redriven += 1
                repairs += 1
                metrics.add_metric(name="TriggerReconcileRedriven", unit="Count", value=1)
                continue

            if state.status is TriggerStatus.PENDING:
                missing = [c for c in spec.conditions if c.id not in state.observed]
                if len(missing) != 1:
                    continue
                cond = missing[0]
                obs = observation_from_asset_state(cond, state.tenant_id, state.asset_id)
                if obs is None:
                    report.backfill_misses += 1
                    metrics.add_metric(name="TriggerReconcileBackfillMiss", unit="Count", value=1)
                    continue
                result = apply_observation(spec, state, cond.id, obs)
                if not result.changed:
                    continue
                try:
                    new_state = repo.put(result.state, now_epoch=int(now.timestamp()))
                except RevisionConflict:
                    continue  # a live delivery beat us; it owns the row now
                report.backfilled += 1
                repairs += 1
                metrics.add_metric(name="TriggerReconcileBackfilled", unit="Count", value=1)
                if result.became_eligible:
                    _enqueue_redrive(pt, new_state.asset_id, new_state.execution_name)
                    report.redriven += 1
                    metrics.add_metric(name="TriggerReconcileRedriven", unit="Count", value=1)
        except Exception as exc:  # noqa: BLE001 — per-row isolation
            logger.exception(
                "Reconcile failed for row",
                extra={"asset_id": state.asset_id, "pipeline_id": state.pipeline_id},
            )
            report.errors.append(f"{state.pipeline_id}/{state.asset_id}: {exc}")

    logger.info(
        "Trigger reconcile pass complete",
        extra={
            "scanned": report.scanned,
            "redriven": report.redriven,
            "backfilled": report.backfilled,
            "backfill_misses": report.backfill_misses,
            "skipped_no_pipeline": report.skipped_no_pipeline,
            "errors": len(report.errors),
        },
    )
    return report


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    if not TRIGGER_STATE_TABLE or not PIPELINES_TABLE:
        logger.error("TRIGGER_STATE_TABLE / PIPELINES_TABLE not configured")
        return {"ok": False}
    report = reconcile()
    return {
        "ok": not report.errors,
        "scanned": report.scanned,
        "redriven": report.redriven,
        "backfilled": report.backfilled,
        "backfill_misses": report.backfill_misses,
        "errors": report.errors[:20],
    }
