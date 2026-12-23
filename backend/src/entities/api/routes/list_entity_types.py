"""GET /entities/types — list the entity-type catalog for the tenant.

Returns the built-in system entity types merged with any tenant-authored
types projected from the Schema Service (``scope=entity``). This is what the
UI uses to render one list section per type and to populate the create
dialog — so it is gated by ``entities:read`` (an entity-domain permission),
NOT ``schemas:list``: a user who can read entities must be able to see the
type catalog even without Schema Service access.

Registered BEFORE ``GET /entities/<entity_id>`` (see handler.py import order)
so the literal ``/entities/types`` path is not captured by the ``<entity_id>``
matcher.
"""

from domain.entity_types import (
    DEFAULT_ENTITY_TYPE_ICON,
    ORIGIN_TENANT,
    STATUS_ACTIVE,
    EntityType,
    EntityTypePresentation,
    merge_entity_types,
)
from domain.field_summary import field_summaries_from_row
from handler import app, tracer
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository

from models import EntityTypeResponse
from shared_utilities import get_current_context, paginated_response

_repository = EntityRepository()


_FIELD_SHOW = ("card", "more", "hidden")


def _field_display(raw: object) -> tuple[tuple[str, str], ...]:
    """A stored display list as ``(name, show)`` pairs; a malformed entry is dropped.

    A missing or unknown ``show`` reads as ``card``, the state of a field with no choice.
    """
    if not isinstance(raw, list):
        return ()
    pairs: list[tuple[str, str]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            continue
        show = entry.get("show")
        pairs.append((name, show if show in _FIELD_SHOW else "card"))
    return tuple(pairs)


def _presentation_from_item(item: dict) -> EntityTypePresentation | None:
    """Rebuild the projected Presentation Block, or ``None`` when there is none.

    An EMPTY block collapses to ``None`` rather than serializing five nulls:
    the entity page's "no Block → type-name identity" fallback
    keys off ``presentation === null``, so an all-null object would defeat it.

    ``list_columns`` is read defensively — a row written before the field
    existed has no key, and a row written by hand could hold anything. Non-strings and
    empties are dropped rather than passed through, because the surface uses each entry as
    a binding path and a non-string would resolve to nothing while occupying a column.
    """
    raw_columns = item.get("list_columns")
    list_columns = (
        [str(column) for column in raw_columns if isinstance(column, str) and column]
        if isinstance(raw_columns, list)
        else []
    )
    field_display = _field_display(item.get("field_display"))
    summaries = field_summaries_from_row(item.get("fields")) or ()
    field_formats = tuple((s.name, s.type, s.unit, s.value_names) for s in summaries)
    unnamed_keys = "hidden" if item.get("unnamed_keys") == "hidden" else "more"
    presentation = EntityTypePresentation(
        title_field=item.get("title_field") or None,
        subtitle_field=item.get("subtitle_field") or None,
        thumbnail_field=item.get("thumbnail_field") or None,
        color=item.get("color") or None,
        list_columns=tuple(list_columns),
        geo_field=item.get("geo_field") or None,
        field_display=field_display,
        field_formats=field_formats,
        unnamed_keys=unnamed_keys,
    )
    return None if presentation.is_empty() else presentation


def _type_from_item(item: dict) -> EntityType:
    """Map a DynamoDB entity-type projection row onto the domain model.

    ``origin`` is read from the row (the projection worker stamps ``system``
    for rows in the reserved SYSTEM partition, else ``tenant``).
    """
    display_name = item.get("display_name") or item.get("entity_type_id") or ""
    return EntityType(
        id=item.get("entity_type_id") or "",
        display_name=display_name,
        plural_display_name=item.get("plural_display_name") or display_name,
        icon=item.get("icon") or DEFAULT_ENTITY_TYPE_ICON,
        origin=item.get("origin") or ORIGIN_TENANT,
        status=item.get("status") or STATUS_ACTIVE,
        source_schema_id=item.get("source_schema_id"),
        presentation=_presentation_from_item(item),
        ontology_refs=tuple(
            str(ref) for ref in (item.get("ontology_refs") or []) if isinstance(ref, str) and ref
        ),
    )


def entity_type_catalog(tenant_id: str) -> list[EntityType]:
    """The tenant's entity-type catalog: SYSTEM types merged with its own.

    Both come purely from projected rows (no hardcoded defaults): the reserved
    ``SYSTEM`` partition (platform types, e.g. ``person``) plus the tenant's own
    partition. ``merge_entity_types`` dedupes (system wins), drops deprecated
    tenant types, and sorts system-first. Shared with the OMC import, which must
    know which types the tenant publishes before it mints anything.
    """
    rows = _repository.list_entity_types(SYSTEM_TENANT_ID)
    # Avoid double-reading if the caller somehow operates as the SYSTEM tenant.
    if tenant_id != SYSTEM_TENANT_ID:
        rows = rows + _repository.list_entity_types(tenant_id)
    return merge_entity_types(
        [_type_from_item(item) for item in rows if item.get("entity_type_id")]
    )


@app.get("/entities/types")
@tracer.capture_method
def list_entity_types():
    """Return the entity-type catalog: SYSTEM types + the caller's tenant types."""
    ctx = get_current_context()
    catalog = entity_type_catalog(ctx.tenant_id)
    mapped = [EntityTypeResponse.from_domain(t).model_dump(by_alias=True) for t in catalog]
    return paginated_response(mapped, next_cursor=None, page_size=len(mapped), convert_case=False)
