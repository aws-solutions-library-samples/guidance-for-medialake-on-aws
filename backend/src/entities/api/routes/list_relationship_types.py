"""GET /entities/relationship-types — list the relationship-type catalog.

Returns the system relationship types merged with any tenant-authored types
projected from the Schema Service (``scope=relationship``). This is what the
entity-detail "Link" UI uses to populate the relationship-type picker (and to
constrain source/target by the contract), so it is gated by ``entities:read``
(an entity-domain permission), NOT ``schemas:list``.

Registered BEFORE ``GET /entities/<entity_id>`` (see handler.py import order)
so the literal ``/entities/relationship-types`` path is not captured by the
``<entity_id>`` matcher.
"""

from domain.relationship_types import (
    RelationshipType,
    merge_relationship_types,
    relationship_type_from_row,
)
from handler import app, tracer
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository

from models import RelationshipTypeResponse
from shared_utilities import get_current_context, paginated_response

_repository = EntityRepository()


def relationship_type_catalog(tenant_id: str) -> list[RelationshipType]:
    """SYSTEM relationship types plus the tenant's own, merged."""
    rows = _repository.list_relationship_types(SYSTEM_TENANT_ID)
    if tenant_id != SYSTEM_TENANT_ID:
        rows = rows + _repository.list_relationship_types(tenant_id)
    return merge_relationship_types(
        [relationship_type_from_row(item) for item in rows if item.get("relationship_type_id")]
    )


@app.get("/entities/relationship-types")
@tracer.capture_method
def list_relationship_types():
    """Return the relationship-type catalog: SYSTEM types + the caller's tenant types.

    Both come from projected rows (no hardcoded defaults): the reserved
    ``SYSTEM`` partition plus the caller's own tenant partition.
    ``merge_relationship_types`` dedupes (system wins), drops deprecated tenant
    types, and sorts system-first.
    """
    ctx = get_current_context()
    catalog = relationship_type_catalog(ctx.tenant_id)

    mapped = [RelationshipTypeResponse.from_domain(t).model_dump(by_alias=True) for t in catalog]
    return paginated_response(mapped, next_cursor=None, page_size=len(mapped), convert_case=False)
