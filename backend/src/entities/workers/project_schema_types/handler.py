"""Project schema types worker — maintains the entity-type + relationship-type catalogs.

Consumes Schema Service block events (``media-lake.schema``) via EventBridge → SQS and
keeps the tenant **type** projections in the entities table in sync, so
``GET /entities/types`` and ``GET /entities/relationship-types`` reflect types
authored in the Schema Builder without the Entity Service ever reading the
Schema Service directly. A **single generalized worker** handles both scopes
(no separate workers), routed by ``detail.scope``.

Routing:
- ``BlockVersionPublished``:
    - ``scope=entity``       → upsert the entity-type catalog row (SK ``ENTITYTYPE#``) and
      record the published major as resolvable (``major_statuses`` / ``resolvable_major``)
    - ``scope=relationship`` → upsert the relationship-type catalog row (SK ``RELTYPE#``),
      carrying the contract (sourceTypes/targetTypes/cardinality/reverseLabel/
      allowCircular/endpointConstraints) from the event's snake_case ``relationship``
      block so the Entity Service can enforce endpoints/cardinality/kind
      constraints at link time
    - any other scope        → ignored (asset/collection blocks are not types here)
- ``BlockVersionDeprecated`` / ``BlockVersionArchived`` → demote that major on the
  entity-type row: deprecated stays resolvable only while no major is active, archived is
  dropped. ``resolvable_major`` is what ``GET /entities?type=`` reads its field
  capabilities from.
- ``BlockDeprecated`` / ``BlockArchived`` → remove the row from **both** prefixes. These
  events carry only the block id + ``tenant_id`` (no scope), so the delete is attempted
  against both projections keyed by that id (a harmless no-op when the record is not that
  kind of type).

**Why the rule names every detail-type.** An EventBridge pattern that matches no event is
silent by construction: when this worker's rule once missed the block publish, every entity
and relationship type imported from a template package was absent from these catalogs while
the Schema Service held it active, and the failure surfaced two services away as ``404
Relationship type 'mentions' not found or not published`` from the link route. The
vocabulary is owned by ``domain.schema_events`` so an omission is a name error.

"""

import json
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
from domain.field_summary import field_summaries_for_row
from domain.schema_events import (
    PRESENTATION_DETAIL_TYPES,
    PUBLISH_DETAIL_TYPES,
    RETIRE_DETAIL_TYPES,
    SETTINGS_DETAIL_TYPES,
    VERSION_RETIRE_DETAIL_TYPES,
    normalise_publish_detail,
)
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository

from shared_utilities import background_middleware
from shared_utilities.event_constants import EventTypes

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)
_repository = EntityRepository()

_ENTITY_SCOPE = "entity"
_RELATIONSHIP_SCOPE = "relationship"
# The vocabulary is OWNED by `domain.schema_events`, not spelled here. A shared constant
# turns an omitted detail-type into a name error instead of a silently empty catalog.
_REMOVED = RETIRE_DETAIL_TYPES
_VERSION_DEPRECATED = EventTypes.BLOCK_VERSION_DEPRECATED
_MAJOR_ACTIVE = "active"
_MAJOR_DEPRECATED = "deprecated"


def _origin_for(tenant_id: str) -> str:
    """Types published under the reserved SYSTEM tenant are platform-owned."""
    return "system" if tenant_id == SYSTEM_TENANT_ID else "tenant"


def _stored_majors(
    tenant_id: str, schema_id: str, *, scope: str = _ENTITY_SCOPE
) -> tuple[dict[str, str], int | None]:
    """The type row's ``major_statuses`` and ``majors_revision``; empty for a tombstone.

    The row is written with a full put, so a republish or a presentation edit has to carry
    the stored majors through or it would erase what the version events recorded. A
    tombstone (the block was retired) carries none: a re-publish starts the set over.
    """
    if scope == _RELATIONSHIP_SCOPE:
        row = _repository.get_relationship_type(tenant_id, schema_id, consistent=True) or {}
    else:
        row = _repository.get_entity_type(tenant_id, schema_id) or {}
    if row.get("removed"):
        return {}, None
    statuses = {str(k): str(v) for k, v in (row.get("major_statuses") or {}).items()}
    revision = row.get("majors_revision")
    return statuses, int(revision) if revision is not None else None


def _ontology_refs(detail: dict[str, Any]) -> list[str]:
    """The block's interop CURIEs (``omc:NarrativeLocation``) off its presentation.

    An annotation, shown and never enforced, so a malformed entry is dropped rather than
    failing the projection of a type that is otherwise fine.
    """
    raw = (detail.get("presentation") or {}).get("ontology_refs") or []
    return [str(ref) for ref in raw if isinstance(ref, str) and ":" in ref][:8]


def _project_entity_type(
    tenant_id: str, schema_id: str, detail: dict[str, Any], *, published_major: int | None
) -> None:
    """Upsert an entity-type catalog row from a ``scope=entity`` publish or presentation edit.

    ``published_major`` is the major a publish made active; ``None`` for a presentation
    edit, which moves no major. A presentation edit carries no field summary and the row
    write is a full replace, so the summary the last publish stored is read and written
    back rather than dropped.
    """
    slug = detail.get("name")
    if not slug:
        logger.warning(
            "Entity-scope block event missing namespace; cannot project entity type",
            extra={"schema_id": schema_id, "tenant_id": tenant_id},
        )
        return
    major_statuses, majors_revision = _stored_majors(tenant_id, schema_id)
    if published_major:
        major_statuses[str(published_major)] = _MAJOR_ACTIVE
    display_name = detail.get("display_name") or slug
    # The presentation block carries the labels the UI actually renders. Before
    # it rode the event this function had only `name` and `display_name`, so
    # `plural_display_name` defaulted to the singular and `icon` was never
    # written — every list-section header read "Person" and every type badge got
    # the default cube, regardless of what the schema declared.
    presentation = detail.get("presentation") or {}
    plural_display_name = presentation.get("plural_display_name") or None
    icon = presentation.get("icon") or None
    origin = _origin_for(tenant_id)
    # The type's field summary: what the view validator and the wizard read instead of
    # resolving the compiled artifact.
    fields = field_summaries_for_row(detail.get("fields"))
    existing: dict[str, Any] = {}
    if published_major is None or fields is None:
        existing = _repository.get_entity_type(tenant_id, schema_id) or {}
    if fields is None and published_major is None:
        fields = field_summaries_for_row(existing.get("fields"))
    # The loose-blob switch and the closure of the live version. A publish carries both as of
    # its own `publish_seq`; a presentation edit carries neither, so the stored ones stay. A
    # settings change newer than the publish being projected keeps its (newer) switch.
    open_version = (
        bool(existing.get("open")) if published_major is None else bool(detail.get("open"))
    )
    loose_blob_index = (
        bool(detail.get("loose_blob_index"))
        if published_major
        else bool(existing.get("loose_blob_index"))
    )
    settings_seq = int(existing.get("settings_seq") or 0)
    if published_major:
        event_seq = int(detail.get("publish_seq") or 0)
        if settings_seq > event_seq:
            loose_blob_index = bool(existing.get("loose_blob_index"))
        else:
            settings_seq = event_seq
    wrote = _repository.upsert_entity_type(
        tenant_id,
        schema_id,
        slug=slug,
        display_name=display_name,
        plural_display_name=plural_display_name,
        icon=icon,
        # Field-role pointers: persisted so the read-plane
        # projection worker can resolve display sub-docs without reading the
        # Schema Service back. Written-when-present, like ``icon``.
        title_field=presentation.get("title_field") or None,
        subtitle_field=presentation.get("subtitle_field") or None,
        thumbnail_field=presentation.get("thumbnail_field") or None,
        # The geo display role: the read-plane projector copies this field's point
        # into every relationship document's counterpart block.
        geo_field=presentation.get("geo_field") or None,
        # Identity hue.
        color=presentation.get("color") or None,
        # The ordered summary columns a card shows — the consumer
        # `list_columns` was waiting for. Coerced to a list of non-empty strings here
        # rather than trusted: this arrives off an EventBridge detail body, and a
        # malformed value would otherwise reach DynamoDB and then the wire.
        # `facet_order` is deliberately NOT projected: it has no runtime consumer
        # anywhere today — it rides the schema record so authored intent survives.
        list_columns=[
            str(column)
            for column in (presentation.get("list_columns") or [])
            if isinstance(column, str) and column
        ],
        # Display only: the fields a detail card folds, and the order it draws them in.
        # Coerced like `list_columns`, for the same reason: this is an event body.
        field_display=_display_list(presentation.get("field_display")),
        unnamed_keys="hidden" if presentation.get("unnamed_keys") == "hidden" else "more",
        ontology_refs=_ontology_refs(detail),
        status="active",
        origin=origin,
        # The ordering fact. Two event families feed this row and delivery is
        # unordered, so the repository's put is conditional on it — a redelivered
        # stale event is a logged no-op, not a revert.
        source_updated_at=str(detail.get("updated_at") or "") or None,
        major_statuses=major_statuses,
        majors_revision=majors_revision,
        fields=fields,
        open_version=open_version,
        loose_blob_index=loose_blob_index,
        settings_seq=settings_seq,
    )
    logger.info(
        "Projected entity type" if wrote else "Skipped stale entity-type projection",
        extra={"schema_id": schema_id, "slug": slug, "tenant_id": tenant_id, "origin": origin},
    )
    if not wrote and published_major:
        # The row's labels are newer than this publish (a presentation edit overtook it on
        # the queue), but the major it announces is still a fact the row must record. The
        # newer put carried the majors it read, which may predate this one.
        _record_major(tenant_id, schema_id, published_major)


def _display_list(raw: Any) -> list[dict[str, str]]:
    """The display list off an event body as ``{name, show}`` entries, in the order given.

    Entries without a non-empty string name are dropped, a name already seen is skipped, and a
    missing or unknown ``show`` reads as ``card``.
    """
    if not isinstance(raw, list):
        return []
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not name or name in seen:
            continue
        seen.add(name)
        show = entry.get("show")
        entries.append(
            {"name": name, "show": show if show in ("card", "more", "hidden") else "card"}
        )
    return entries


def _record_major(tenant_id: str, schema_id: str, major: int) -> None:
    """Add ``major`` as active on the type row without touching its labels."""
    major_statuses, majors_revision = _stored_majors(tenant_id, schema_id)
    if major_statuses.get(str(major)) == _MAJOR_ACTIVE:
        return
    major_statuses[str(major)] = _MAJOR_ACTIVE
    _repository.set_entity_type_majors(
        tenant_id, schema_id, major_statuses, expected_revision=majors_revision
    )


def _project_relationship_type(
    tenant_id: str, schema_id: str, detail: dict[str, Any], *, published_major: int | None = None
) -> None:
    """Upsert a relationship-type catalog row from a ``scope=relationship`` publish.

    Reads the snake_case ``relationship`` contract block on ``BlockVersionPublished``.
    Publish-time completeness is enforced upstream by the Schema Service, so the block is
    expected to carry source/target endpoints + cardinality + reverse label.
    """
    slug = detail.get("name")
    if not slug:
        logger.warning(
            "Relationship-scope block event missing namespace; cannot project type",
            extra={"schema_id": schema_id, "tenant_id": tenant_id},
        )
        return
    display_name = detail.get("display_name") or slug
    contract = detail.get("relationship") or {}
    origin = _origin_for(tenant_id)
    # The row is replaced whole, so the majors the version events recorded are carried through,
    # and the major this publish made active is added: the newest live one is what the
    # artifact is read at when the row carries no field summary.
    major_statuses, majors_revision = _stored_majors(
        tenant_id, schema_id, scope=_RELATIONSHIP_SCOPE
    )
    if published_major:
        major_statuses[str(published_major)] = _MAJOR_ACTIVE
    _repository.upsert_relationship_type(
        tenant_id,
        schema_id,
        name=slug,
        display_name=display_name,
        reverse_label=contract.get("reverse_label", ""),
        source_types=contract.get("source_types") or [],
        target_types=contract.get("target_types") or [],
        cardinality=contract.get("cardinality", "many_to_many"),
        allow_circular=bool(contract.get("allow_circular", False)),
        endpoint_constraints=contract.get("endpoint_constraints") or {},
        # Hierarchy-contract classification: target-is-parent
        # edges the context-summary ancestry walker keys on. Absent = False.
        hierarchy=bool(contract.get("hierarchy", False)),
        # The legal type pairings and the edge values each determines. The ONLY copy
        # link-time enforcement reads, so dropping it would silently widen a paired
        # contract back to its cross product and stop stamping its edge values.
        endpoint_pairs=contract.get("endpoint_pairs") or [],
        ontology_refs=_ontology_refs(detail),
        status="active",
        origin=origin,
        # The contract's EDGE fields: what the link path checks an edge's values against
        # and what the relationship-type wire offers the link dialog.
        fields=field_summaries_for_row(detail.get("fields")),
        major_statuses=major_statuses,
        majors_revision=majors_revision,
    )
    logger.info(
        "Projected relationship type",
        extra={"schema_id": schema_id, "slug": slug, "tenant_id": tenant_id, "origin": origin},
    )


def _retire_major(tenant_id: str, schema_id: str, detail_type: str, detail: dict) -> None:
    """Demote one major on the type row after a version-level retire.

    Deprecated majors stay resolvable as a fallback (the Schema Service's own rule);
    archived ones are dropped. The event carries no scope, so the block's entity-type row and
    its relationship-type row are both tried; a block is only ever one of the two, and an
    absent or withdrawn row has nothing to demote.
    """
    major = detail.get("major")
    if not major:
        raise ValueError(f"{detail_type} for {schema_id} carries no major")
    key = str(int(major))
    for scope, set_majors in (
        (_ENTITY_SCOPE, _repository.set_entity_type_majors),
        (_RELATIONSHIP_SCOPE, _repository.set_relationship_type_majors),
    ):
        major_statuses, majors_revision = _stored_majors(tenant_id, schema_id, scope=scope)
        if key not in major_statuses:
            continue
        if detail_type == _VERSION_DEPRECATED:
            major_statuses[key] = _MAJOR_DEPRECATED
        else:
            major_statuses.pop(key)
        wrote = set_majors(tenant_id, schema_id, major_statuses, expected_revision=majors_revision)
        logger.info(
            "Demoted type major" if wrote else "No live type row to demote",
            extra={
                "schema_id": schema_id,
                "tenant_id": tenant_id,
                "major": major,
                "detail_type": detail_type,
                "scope": scope,
            },
        )
        return
    logger.info(
        "Retired major is not recorded on a type row; nothing to demote",
        extra={"schema_id": schema_id, "tenant_id": tenant_id, "major": major},
    )


def record_handler(record: SQSRecord) -> None:
    """Project a single Schema event into the entity-type / relationship-type catalog."""
    envelope = json.loads(record.body)
    event_id = envelope.get("id", "unknown")
    detail_type = envelope.get("detail-type")
    detail = envelope.get("detail") or {}
    tenant_id = detail.get("tenant_id")
    # The catalog row is keyed by the block id (``SK = RELTYPE#{id}``).
    schema_id = detail.get("block_id")

    if not tenant_id or not schema_id:
        raise ValueError(f"Missing tenant_id/block_id in event {event_id}")

    if detail_type in PUBLISH_DETAIL_TYPES:
        detail = normalise_publish_detail(detail_type, detail)
        scope = detail.get("scope")
        if scope == _ENTITY_SCOPE:
            _project_entity_type(
                tenant_id, schema_id, detail, published_major=int(detail.get("major") or 0)
            )
        elif scope == _RELATIONSHIP_SCOPE:
            _project_relationship_type(
                tenant_id, schema_id, detail, published_major=int(detail.get("major") or 0)
            )
        # Any other scope (asset/collection/...) is not a type catalog entry here.
    elif detail_type in SETTINGS_DETAIL_TYPES:
        # An in-place settings change. Only the loose-blob switch is kept on the type row; the
        # index flags and applies-to are read from the mapping and the capabilities document.
        if detail.get("scope") == _ENTITY_SCOPE and "loose_blob_index" in detail:
            moved = _repository.set_entity_type_loose_blob_index(
                tenant_id,
                schema_id,
                enabled=bool(detail.get("loose_blob_index")),
                seq=int(detail.get("publish_seq") or 0),
            )
            logger.info(
                "Projected the loose-blob switch" if moved else "Skipped the loose-blob switch",
                extra={"schema_id": schema_id, "tenant_id": tenant_id, "moved": moved},
            )
    elif detail_type in VERSION_RETIRE_DETAIL_TYPES:
        _retire_major(tenant_id, schema_id, detail_type, detail)
    elif detail_type in PRESENTATION_DETAIL_TYPES:
        # A mutable presentation edit — no new major, so ONLY the catalog row is
        # re-labelled. Entity scope only: a relationship
        # block carries no type-default presentation, and collections are not
        # projected here at all. Two guards worth naming:
        #
        # * ``status`` gates the write: an event whose block had ALREADY been
        #   deprecated/archived when the PATCH ran carries that status and is ignored, so
        #   it does no work for a type being withdrawn. It does NOT close the reorder case
        #   on its own — an event emitted while the block was still active, redelivered
        #   after the retire, carries ``active`` — which is why the retire now leaves a
        #   stamped tombstone instead of deleting the row: the stale edit's older stamp
        #   fails the same conditional write every other stale projection fails.
        # * The repository put is conditional on ``updated_at`` (the event's
        #   ordering fact), so a redelivered stale edit is a logged no-op.
        detail = normalise_publish_detail(detail_type, detail)
        if detail.get("scope") == _ENTITY_SCOPE:
            if str(detail.get("status") or "active") == "active":
                _project_entity_type(tenant_id, schema_id, detail, published_major=None)
            else:
                logger.info(
                    "Ignored presentation update for non-active block",
                    extra={
                        "schema_id": schema_id,
                        "tenant_id": tenant_id,
                        "status": detail.get("status"),
                    },
                )
    elif detail_type in _REMOVED:
        # Deprecate/Archive carry only the block id (no scope), so attempt removal
        # from BOTH projections — id-keyed deletes are safe no-ops when the
        # schema isn't that kind of type.
        #
        # The entity-type side leaves a stamped TOMBSTONE rather than deleting, so a
        # presentation edit emitted while the block was still active cannot be redelivered
        # afterwards and recreate the row. The event's own EventBridge `time` is the stamp:
        # it is the removal's emission time, comparable with the producer stamps the
        # projection guard already orders by, which a clock read in this worker would not be.
        _repository.remove_entity_type(tenant_id, schema_id, removed_at=envelope.get("time"))
        _repository.remove_relationship_type(tenant_id, schema_id)
        logger.info(
            "Removed type projections (entity + relationship)",
            extra={"schema_id": schema_id, "detail_type": detail_type, "tenant_id": tenant_id},
        )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Lambda handler for projecting Schema type events into the catalogs."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
