"""Derive search's field bindings from one content-index reconcile run.

    indexes: content_index_reconcile ──ContentIndexReconciled──► this worker
                                                                     │
                                             read the kind's field mappings from the
                                             tenant's read alias, derive the bindings
                                                                     │
                            write the next binding revision ──► ProjectionRevisionActivated
                                                                     └──► config's copy

**It replaces ``apply_block_mapping``.** That worker owned the OpenSearch mapping: it read a
published block, wrote a ``PUT _mapping`` against the shared projection, read it back and
then published the bindings. The indexes service maps the tenant's index now, and its
``ContentIndexReconciled`` carries every flagged block path with its catalog ``field_id``,
so what remains here is the translation from a mapped path to per-operation query targets
(``logic.py``).

**The one read is of search's own read alias** (``GET {alias}/_mapping/field/{paths}``,
one call per kind), to bind only what the index really maps. A path the read does not
return stays unbound until the next reconcile, which is the fail-closed direction: an
unbound field is not queried, while a binding to an unmapped field would compile clauses
OpenSearch answers with silence. A failed read raises, so the record is retried.

**The revision moves only when something changed.** A reconcile emits on every run,
including the 15-minute sweep, so projecting unconditionally would mint a revision per
sweep. Bindings are merged over the latest revision by ``field_id``: re-deriving a field
replaces its binding, and a field this run does not report (a seeded platform binding, or
a path whose index read failed) is carried forward.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.field_binding import BindingProjection, FieldBinding
from infra import profile_store
from infra.content_kinds import PROJECTION_FOR_KIND, kind_of

try:  # Lambda loads handler.py as a top-level module; the suite imports the package.
    import logic
except ModuleNotFoundError:
    from workers.derive_bindings import logic

from shared_utilities import EventTypes, background_middleware, content_indexes, publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)

_SOURCE = "media-lake.search"

#: The families whose fields come from schema blocks. Vectors bind by route, not by path.
_SCHEMA_FAMILIES = frozenset({"assets", "entities"})

#: Only a run that applied the catalog reports mapped paths.
_ACTIVE = "active"


@dataclass
class ProjectionRevisionActivated:
    """A binding revision became active; config keeps its own copy (a fat event)."""

    projection: str = ""
    revision: int = 0
    tenant_id: str = ""
    manifest_hash: str = ""
    bindings: list[dict[str, Any]] = field(default_factory=list)
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.PROJECTION_REVISION_ACTIVATED, init=False)


def _client() -> Any:
    from infra.search_gateway import _client as search_client

    return search_client()


def _wire(binding: FieldBinding) -> dict[str, Any]:
    return {
        "field_id": binding.field_id,
        "mapping_type": binding.mapping_type,
        "sort_mapping_type": binding.sort_mapping_type,
        "source_path": binding.source_path,
        "normalizer": binding.normalizer,
        "logical_name": binding.logical_name,
        "operations": {op.value: path for op, path in binding.operation_fields.items()},
    }


def _project_kind(
    tenant_id: str, family: str, kind: str, flagged: dict[str, Any], *, reconcile: int
) -> int | None:
    """Bind one kind's mapped paths; return the new revision, or ``None`` when unchanged."""
    projection = PROJECTION_FOR_KIND[kind]
    expected_family, document_kind = kind_of(projection)
    if expected_family.value != family:
        logger.warning(
            "Flagged path kind does not belong to the reconciled family; skipped",
            extra={"family": family, "kind": kind},
        )
        return None
    paths = [logic.physical_path(key) for key in sorted(flagged)]
    mapped = content_indexes.get_field_mapping(
        _client(), family, tenant_id, paths, kind=document_kind
    )

    current = profile_store.latest_binding_projection(tenant_id, projection)
    revision = (current.revision if current else 0) + 1
    derived = logic.bindings_for_kind(flagged, mapped, projection=projection, revision=revision)
    existing = dict(current.bindings) if current else {}
    changed = [
        binding
        for binding in derived
        if binding.field_id not in existing
        or not logic.same_binding(existing[binding.field_id], binding)
    ]
    if not changed:
        return None

    # Carried-forward bindings keep their own recorded revision; only the projection's
    # revision advances, because re-stamping them would claim they were re-derived.
    merged = {**existing, **{binding.field_id: binding for binding in changed}}
    manifest_hash = f"content-index:{family}:{reconcile}"
    profile_store.put_binding_projection(
        tenant_id,
        BindingProjection(
            projection=projection,
            revision=revision,
            manifest_hash=manifest_hash,
            bindings=merged,
        ),
    )
    logger.info(
        "Published binding revision",
        extra={
            "tenant_id": tenant_id,
            "projection": projection,
            "revision": revision,
            "changed": [binding.logical_name for binding in changed],
            "total_bindings": len(merged),
        },
    )
    # The whole set travels, not a delta, so a consumer that missed a revision still lands
    # in the right state. The query path is already correct if this fails, so it is logged.
    try:
        publish_event(
            ProjectionRevisionActivated(
                projection=projection,
                revision=revision,
                tenant_id=tenant_id,
                manifest_hash=manifest_hash,
                bindings=[_wire(binding) for binding in merged.values()],
            )
        )
    except Exception:  # noqa: BLE001 - see the comment above
        logger.exception(
            "Binding revision written but ProjectionRevisionActivated was not emitted; the "
            "field is queryable but will not appear in the authoring picker",
            extra={"projection": projection, "revision": revision},
        )
    return revision


def process_event(detail_type: str, detail: dict[str, Any]) -> dict[str, int]:
    """Derive the bindings of one reconcile. Returns ``{projection: new revision}``."""
    if detail_type != EventTypes.CONTENT_INDEX_RECONCILED:
        logger.debug("Ignoring %s", detail_type)
        return {}
    tenant_id = str(detail.get("tenant_id") or "")
    family = str(detail.get("family") or "")
    if not tenant_id or not family:
        raise ValueError("ContentIndexReconciled without tenant_id or family")
    if family not in _SCHEMA_FAMILIES or detail.get("state") != _ACTIVE:
        return {}
    reconcile = int(detail.get("revision") or 0)
    published: dict[str, int] = {}
    for kind, flagged in logic.flagged_by_kind(detail.get("flagged_paths") or {}).items():
        if kind not in PROJECTION_FOR_KIND:
            continue
        revision = _project_kind(tenant_id, family, kind, dict(flagged), reconcile=reconcile)
        if revision is not None:
            published[PROJECTION_FOR_KIND[kind]] = revision
    return published


def record_handler(record: SQSRecord) -> None:
    """Handle one SQS-wrapped EventBridge message."""
    body = json.loads(record.body)
    process_event(body.get("detail-type", ""), body.get("detail") or {})


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Derive field bindings from content-index reconcile runs."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
