"""Produced-asset ingest.

Populates an execution's ``produced_assets`` asynchronously and eventually-
consistently from Assets domain events, as typed ``ProducedAssetRef`` records.
The write is an idempotent MERGE keyed on the artifact, so at-least-once and
out-of-order delivery converge on the same result rather than depending on which
event happened to arrive first. This makes the produced-asset consumer a distinct
writer on the ``EXEC#`` row (owns only ``produced_assets``/``involved_assets``);
Callers surface a "resolving" state until the set settles rather than implying
completeness.

This is the CATALOG axis of "what did this run produce". Raw objects a node wrote
without registering them are a different axis, carried per-step on
``StepExecution.artifacts``/``document_uris`` and surfaced by the step inspector.
The two counts can legitimately differ — a node may write three files and
register two of them as components of one representation — so a reader must label
them distinctly rather than presenting either as "the outputs".

Three kinds of catalog artifact, which are genuinely different facts:

- ``AssetCreated`` -> ``kind=asset``: a NET-NEW asset was minted.
- ``RepresentationRegistered`` -> ``kind=representation``: a new variant (e.g. a
  proxy) was added to an existing asset.
- ``RepresentationSuperseded`` -> ``kind=version``: an existing variant got new
  bytes — "run #b2f7 -> Proxy v4" is this path.

All three are attributed to an execution only when ``produced_by`` carries a
pipeline run id (i.e. produced by a pipeline node-run).
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.produced_ref import ProducedAssetRef, ProducedComponentRef, ProducedKind

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_REPRESENTATION_REGISTERED = "RepresentationRegistered"
_ASSET_CREATED = "AssetCreated"
_REPRESENTATION_SUPERSEDED = "RepresentationSuperseded"
#: A re-registration that changed nothing (same id, same bytes). The catalog did
#: not move, but the RUN did register it — so for attribution it is a
#: representation touch, exactly like a first registration. Triggers ignore it;
#: this worker must not, or a re-run's produced-asset chips would go blank.
_REPRESENTATION_REAFFIRMED = "RepresentationReaffirmed"

#: detail-type -> what the run actually produced. This mapping is the whole reason
#: the events are consumed separately instead of being flattened.
_KIND_BY_EVENT: dict[str, ProducedKind] = {
    _ASSET_CREATED: ProducedKind.ASSET,
    _REPRESENTATION_REGISTERED: ProducedKind.REPRESENTATION,
    _REPRESENTATION_REAFFIRMED: ProducedKind.REPRESENTATION,
    _REPRESENTATION_SUPERSEDED: ProducedKind.VERSION,
}
_PRODUCED_EVENT_TYPES = frozenset(_KIND_BY_EVENT)

_EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")
_repo = None


def _get_execution_repository():
    global _repo  # noqa: PLW0603
    if _repo is None:
        from infra.repositories import ExecutionRepository

        _repo = ExecutionRepository(_EXECUTIONS_TABLE)
    return _repo


def _first(detail: dict[str, Any], *keys: str) -> Any:
    """First present value among ``keys``.

    Assets events are published via ``asdict()`` so the wire detail is snake_case,
    except ``produced_by``'s nested keys which the contract pins as camelCase.
    Rather than encode that asymmetry at each read site, both spellings are
    accepted — a consumer that silently misses a field it was built to read is the
    failure mode this avoids (it is exactly how the graph projector's PRODUCED_BY
    edge went dark).
    """
    for key in keys:
        value = detail.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _parse_components(detail: dict[str, Any]) -> list[ProducedComponentRef]:
    """Build component refs from the event's ``components`` records."""
    records = detail.get("components") or []
    components: list[ProducedComponentRef] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        component_id = record.get("component_id") or record.get("componentId")
        if not component_id:
            continue
        components.append(
            ProducedComponentRef(
                component_id=component_id,
                kind=record.get("kind"),
                format=record.get("format"),
            )
        )
    return components


def parse_produced_asset(
    detail: dict[str, Any],
    *,
    kind: ProducedKind = ProducedKind.REPRESENTATION,
    event_time: str | None = None,
) -> dict[str, Any] | None:
    """Extract ``(tenant_id, execution_id, asset_ref)`` from a produced-asset detail.

    Returns None when the output was not produced by a pipeline node-run (no
    pipeline run id on the ``produced_by`` provenance) or required identity is
    missing — those are normal skips, not errors.

    ``kind`` is supplied by the caller from the detail-type, because the payload
    itself does not say which of the three things happened. ``event_time`` is
    the EventBridge envelope time — the production moment's provenance;
    the detail's own timestamp wins when it carries one.
    """
    produced_by = detail.get("produced_by") or detail.get("producedBy") or {}
    execution_id = produced_by.get("pipeline_run_id") or produced_by.get("pipelineRunId")
    if not execution_id:
        return None
    tenant_id = _first(detail, "tenant_id", "tenantId")
    asset_id = _first(detail, "asset_id", "assetId")
    if not (tenant_id and asset_id):
        return None

    version_id = _first(detail, "version_id", "versionId")
    asset_ref = ProducedAssetRef(
        asset_id=asset_id,
        kind=kind,
        representation_id=_first(detail, "representation_id", "representationId"),
        # Classification snapshot at production time — what lets a chip say
        # "Viewing Proxy" instead of "rep-8f3a".
        purposes=list(_first(detail, "purposes") or []),
        structure=_first(detail, "structure"),
        version_id=str(version_id) if version_id else None,
        size_bytes=_first(detail, "size_bytes", "sizeBytes"),
        components=_parse_components(detail),
        node_run_id=produced_by.get("node_run_id") or produced_by.get("nodeRunId"),
        produced_at=(
            _first(detail, "produced_at", "producedAt", "created_at", "createdAt") or event_time
        ),
    )
    return {"tenant_id": tenant_id, "execution_id": execution_id, "asset_ref": asset_ref}


# Back-compat alias (the earlier name) — some tests/imports reference this.
parse_representation_registered = parse_produced_asset


def _resolve_step_name(tenant_id: str, node_run_id: str | None) -> str | None:
    """Resolve the producing node run to its SFN state name, best-effort.

    One query on the sparse node-run index. Best-effort on purpose: this only
    enriches a "made by <step>" link, so a miss (the step row has not landed yet —
    both are async consumers) must degrade to no link rather than dropping the
    produced ref entirely. A later event for the same artifact merges the step
    name in if it resolves then.
    """
    if not node_run_id:
        return None
    try:
        return _get_execution_repository().find_step_name_for_node_run(tenant_id, node_run_id)
    except Exception:  # noqa: BLE001 — enrichment must never fail the ingest
        logger.warning("Could not resolve step name", extra={"node_run_id": node_run_id})
        return None


def _process_record(record: dict[str, Any]) -> bool:
    body = json.loads(record.get("body", "{}"))
    detail_type = body.get("detail-type", "")
    kind = _KIND_BY_EVENT.get(detail_type)
    if kind is None:
        return False
    parsed = parse_produced_asset(body.get("detail", {}), kind=kind, event_time=body.get("time"))
    if parsed is None:
        return False
    asset_ref: ProducedAssetRef = parsed["asset_ref"]
    asset_ref.step_name = _resolve_step_name(parsed["tenant_id"], asset_ref.node_run_id)
    repo = _get_execution_repository()
    return repo.add_produced_asset(parsed["tenant_id"], parsed["execution_id"], asset_ref)


def process_records(records: list[dict[str, Any]]) -> int:
    """Process a batch; returns count of newly-added produced-asset refs."""
    added = 0
    for record in records:
        try:
            if _process_record(record):
                added += 1
        except Exception:  # noqa: BLE001 — one bad record must not fail the batch
            logger.exception("Failed to process RepresentationRegistered event")
    return added


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS entry point — attribute produced representations to their execution."""
    added = process_records(event.get("Records", []))
    logger.info("Attributed produced assets", extra={"added": added})
    return {"added": added}
