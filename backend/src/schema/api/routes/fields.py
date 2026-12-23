"""The field registry routes (first resource family).

Four operations from the frozen contract: ``GET``/``POST /v1/schemas/fields`` and
``GET``/``PATCH /v1/schemas/fields/{fieldId}``.

**These routes validate no instances.** They manage records; nothing here reads or writes
the compiled-artifact path. The field registry is what every other record references, so
it is the family the rest are built on.

The edge authorizer covers the family with ``("GET", "schemas/*")`` and
``("POST", "schemas/*")`` for the collection and ``schemas/*/*`` for the item.

**Three rules this family exists to enforce, all of them server-side:**

* **Supplied-or-minted ids**. Omit ``fieldId`` and one is minted; supply it
  and it is used verbatim *after* the opacity check. A readable slug is ``SCHEMA-040``,
  because an id derivable from a block and a field name **will** be derived, and then F.0's
  prohibition is advisory rather than structural.
* **Origin fencing.** Supplying an id in the system partition additionally requires platform
  authority, or a tenant could mint an id that impersonates a system field.
* **Semantic immutability**. ``PATCH`` accepts presentation only. Once a published
  ``BlockVersion`` references a field, its type, constraints, unit and capability floor are
  frozen — a semantic change is expressed as a **new field id**, which is what keeps a
  published major reproducible and its content hash stable.

Uniqueness is a **conditional put**, never check-then-write: two concurrent creates
supplying one id would both pass a read-based check and both succeed.

Validates: the frozen contract.
"""

from __future__ import annotations

import os
from typing import Any

from app import app
from aws_lambda_powertools import Logger
from domain.errors import (
    FieldSemanticsImmutableError,
    NotDeletableError,
    OpaqueIdRequiredError,
    SchemaNotFoundError,
    SchemaValidationError,
)
from domain.field_types import (
    ALLOWED_FIELD_TYPES,
    assert_display_names,
    assert_item_label,
    assert_unit_fits_type,
    assert_value_names,
)
from domain.identifiers import FIELD_PREFIX, resolve_supplied_id
from domain.origin_fence import assert_tenant_may_mutate, owning_tenant_for
from domain.records import Capability, Field
from domain.vocabulary import Origin
from infra.constants import SYSTEM_TENANT_ID, TABLE_NAME_ENV_VAR
from infra.record_repository import RecordRepository
from paging import (
    decode_offset,
    multi_value_param,
    offset_page,
    page_size_param,
    query_values,
    sort_items,
    sort_param,
)
from preconditions import assert_if_match, compute_etag
from pydantic import ConfigDict

from permissions import has_platform_schema_authority
from shared_utilities import get_current_context
from shared_utilities.api_helpers import (
    json_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_repository = RecordRepository(os.environ.get(TABLE_NAME_ENV_VAR, ""))

#: The attributes ``PATCH`` may change. Everything else on a ``Field`` is either semantic
#: (frozen once pinned) or derived (``immutable``,
#: ``referencedByPublishedMajors`` — both are *evidence*, not settings, and a writable
#: ``immutable`` flag would let a caller unfreeze a pinned field by asserting it is not
#: frozen).
_PRESENTATION_ATTRIBUTES = frozenset(
    {"displayName", "displayNames", "valueNames", "itemLabel", "description"}
)

#: Semantic attributes, named so a rejection can say WHICH one was submitted. Listed rather
#: than derived as "everything not presentation": a new attribute should default to being
#: refused on PATCH, and deriving the set the other way would default it to accepted.
_SEMANTIC_ATTRIBUTES = frozenset(
    {"type", "constraints", "unit", "capabilityFloor", "origin", "ownerTenantId", "fieldId"}
)

_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 200


class CreateFieldRequest(BaseRequest):
    """``POST /v1/schemas/fields`` body, per the frozen contract.

    ``extra="forbid"`` mirrors the contract's ``additionalProperties: false``. That is not
    pedantry: a caller misspelling ``capabilityFloor`` would otherwise get a field created
    with a **default** capability floor and no indication its intent was dropped — and the
    floor is what decides whether the field is ever searchable.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    field_id: str | None = None
    type: str
    display_name: str = ""
    display_names: dict[str, str] = {}
    value_names: dict[str, dict[str, str]] = {}
    item_label: list[str] = []
    description: str = ""
    unit: str | None = None
    constraints: dict[str, Any] = {}
    capability_floor: dict[str, Any] | None = None


class UpdateFieldPresentationRequest(BaseRequest):
    """``PATCH`` body — presentation only.

    Every field is optional, and ``extra="forbid"`` is what makes the rejection of a
    semantic attribute a *contract* rather than a convention. Without it, a caller
    submitting ``{"type": "integer"}`` would get a 200 and no change, which reads as
    success.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    display_name: str | None = None
    display_names: dict[str, str] | None = None
    value_names: dict[str, dict[str, str]] | None = None
    item_label: list[str] | None = None
    description: str | None = None


def _serialize(field: Field) -> dict[str, Any]:
    """A ``Field`` in the contract's wire shape.

    Emitted key-by-key rather than by a blanket ``model_dump`` so the response cannot grow a
    field the contract does not declare — the API contract test compares both directions,
    and an accidental leak of an internal attribute would be a contract break nobody
    authored. ``ownerTenantId`` is explicitly ``None`` for a system field rather than
    omitted, because the contract types it ``[string, 'null']`` and an absent key makes a
    client's "is this mine" check depend on ``.get()`` semantics.
    """
    return {
        "fieldId": field.field_id,
        "type": field.type,
        "origin": str(field.origin),
        "ownerTenantId": field.owner_tenant_id,
        "displayName": field.display_name,
        "displayNames": dict(field.display_names or {}),
        "valueNames": {k: dict(v) for k, v in (field.value_names or {}).items()},
        "itemLabel": list(field.item_label or []),
        "description": field.description,
        "unit": field.unit,
        "constraints": dict(field.constraints or {}),
        "capabilityFloor": {
            "editable": field.capability_floor.editable,
            "searchable": field.capability_floor.searchable,
            "filterable": field.capability_floor.filterable,
            "sortable": field.capability_floor.sortable,
            "matchStrategies": list(field.capability_floor.match_strategies or []),
        },
        "immutable": field.immutable,
        "referencedByPublishedMajors": list(field.referenced_by_published_majors or []),
    }


def _page_size() -> int:
    """The requested page size, clamped above and refused below.

    Clamped to 200 rather than rejected: a caller asking for 10 000 fields is not making an
    error, it is making an assumption, and a 400 teaches it nothing a capped page does not.
    The cap exists because the response is built in memory. ``0``, a negative number or a
    non-integer is a 422 (``paging.page_size_param``).
    """
    return page_size_param(
        app.current_event.get_query_string_value("pageSize"),
        default=_DEFAULT_PAGE_SIZE,
        maximum=_MAX_PAGE_SIZE,
    )


#: ``GET /schemas/fields?sort=`` keys. ``fieldId`` is also the tie-break.
_FIELD_SORT_KEYS = {
    "displayName": lambda f: f.display_name or "",
    "fieldId": lambda f: f.field_id,
    "type": lambda f: f.type,
}


def _field_etag(field: Field) -> str:
    """The ETag ``GET`` returns and an optional ``If-Match`` on ``PATCH`` is checked against.

    Over the serialized record, so it moves exactly when something the caller was shown moves.
    """
    return compute_etag(_serialize(field))


@app.get("/schemas/fields")
def list_fields():
    """List the field registry for the caller's tenant.

    Auth: ``schemas:read``.

    Filters ``origin`` and ``search`` are applied **after** the repository read, which is a
    deliberate limitation rather than an oversight: the registry is bounded (a tenant's own
    fields plus the platform catalog) and a GSI per filter combination would be storage
    spent on a query a page of results already answers. It is recorded here so a future
    unbounded registry is a known change of assumption rather than a surprise.
    """
    context = get_current_context()
    page_size = _page_size()
    event = app.current_event
    # Parameters are validated BEFORE the read, so a typo costs no DynamoDB call.
    sort = sort_param(event.get_query_string_value("sort"), _FIELD_SORT_KEYS)
    origins = multi_value_param("origin", query_values(event, "origin"), [str(o) for o in Origin])
    types = multi_value_param("type", query_values(event, "type"), ALLOWED_FIELD_TYPES)

    # The WHOLE registry, paged to the end by the repository (it raises SCHEMA-066 rather
    # than returning a prefix), then filtered, sorted and sliced here.
    fields = _repository.list_fields(context.tenant_id)

    if origins:
        fields = [f for f in fields if str(f.origin) in origins]
    if types:
        fields = [f for f in fields if f.type in types]

    search = (app.current_event.get_query_string_value("search") or "").strip().lower()
    if search:
        # Matched against the DISPLAY name and the id, not the description: a description
        # match would return fields whose name has nothing to do with the query, which
        # reads as a broken search rather than a broad one.
        fields = [
            f
            for f in fields
            if search in (f.display_name or "").lower() or search in f.field_id.lower()
        ]

    # Absent `sort` keeps the repository order (tenant fields, then unshadowed system ones).
    fields = sort_items(fields, sort, _FIELD_SORT_KEYS, tiebreak=lambda f: f.field_id)

    page, next_cursor, has_more = offset_page(
        fields,
        offset=decode_offset(app.current_event.get_query_string_value("cursor")),
        page_size=page_size,
    )
    return paginated_response(
        [_serialize(f) for f in page],
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=page_size,
        app=app,
        convert_case=False,
    )


def _write_tenant(record: object, caller_tenant_id: str) -> str:
    """The partition an edit of ``record`` must land in.

    A platform admin editing the seeded catalog writes to the SYSTEM partition, not to its own
    tenant. Writing to its own creates a shadow only that tenant sees, so one tenant silently
    gets a different definition of a shared record. See
    :func:`domain.origin_fence.owning_tenant_for`.
    """
    return owning_tenant_for(
        record, caller_tenant_id=caller_tenant_id, system_tenant_id=SYSTEM_TENANT_ID
    )


@app.post("/schemas/fields")
def create_field():
    """Create a field. ``201``.

    Auth: ``schemas:create``, plus ``platform.schemas:admin`` to supply an id in the system
    partition.

    Order of operations matters and is not arbitrary:

    1. **Type first.** A field whose type is outside ``ALLOWED_FIELD_TYPES`` cannot be
       mapped, so validating it before minting an id avoids burning one on a record that
       cannot exist.
    2. **Authority before id resolution.** ``resolve_supplied_id`` takes
       ``has_platform_authority`` as an argument, so the check has to have happened first;
       passing ``True`` optimistically and checking afterwards would validate the id under
       the wrong rule.
    3. **Conditional put last.** ``expect_new=True`` makes uniqueness a storage-level
       guarantee. A read-then-write would let two concurrent creates supplying one id both
       pass and both succeed.
    """
    context = get_current_context()
    body = parse_request_body(app, CreateFieldRequest)

    if body.type not in ALLOWED_FIELD_TYPES:
        raise SchemaValidationError(
            f"Field type {body.type!r} is not one of {sorted(ALLOWED_FIELD_TYPES)}.",
            field="type",
        )

    # Origin is DERIVED from the caller, never accepted from the body: a client-supplied
    # origin is a client-supplied authority claim.
    origin = Origin.TENANT
    owner_tenant_id: str | None = context.tenant_id
    # Only a supplied id can land in the system partition, and only with authority.
    # `has_platform_schema_authority` already refuses a tenant-wide `*:*`. Without authority
    # the id is still permitted, but only as a TENANT field; `resolve_supplied_id` re-raises
    # if the id itself is not opaque.
    if body.field_id and has_platform_schema_authority(context):
        origin = Origin.SYSTEM
        owner_tenant_id = None

    field_id = resolve_supplied_id(
        body.field_id,
        expected_prefix=FIELD_PREFIX,
        origin=origin,
        has_platform_authority=origin is Origin.SYSTEM,
    )

    # The closed unit set, and only on a number or integer field (SCHEMA-084).
    assert_unit_fits_type(body.type, body.unit)
    assert_display_names(body.display_names)
    assert_value_names(body.value_names, body.type, (body.constraints or {}).get("enum"))
    assert_item_label(body.item_label, body.type, (body.constraints or {}).get("items"))

    floor = body.capability_floor or {}
    now = utc_iso()
    field = Field(
        field_id=field_id,
        type=body.type,
        origin=origin,
        owner_tenant_id=owner_tenant_id,
        display_name=body.display_name,
        display_names=dict(body.display_names),
        value_names={k: dict(v) for k, v in body.value_names.items()},
        item_label=list(body.item_label),
        description=body.description,
        unit=body.unit,
        constraints=dict(body.constraints or {}),
        capability_floor=Capability(
            editable=bool(floor.get("editable", False)),
            searchable=bool(floor.get("searchable", False)),
            filterable=bool(floor.get("filterable", False)),
            sortable=bool(floor.get("sortable", False)),
            match_strategies=list(floor.get("matchStrategies", []) or []),
        ),
        # A brand-new field is pinned by nothing, so it is mutable. Set explicitly because
        # `immutable` and `referencedByPublishedMajors` are one fact stated twice and the
        # record validator holds them in agreement.
        immutable=False,
        referenced_by_published_majors=[],
        created_at=now,
        created_by=context.user_id or "",
        updated_at=now,
    )

    stored = _repository.put_field(_write_tenant(field, context.tenant_id), field, expect_new=True)
    # `json_response` supplies the `{data, meta}` envelope itself — passing a dict already
    # keyed on "data" nests it twice and the client reads `data.data.fieldId`.
    return json_response(_serialize(stored), status_code=201, convert_case=False, app=app)


@app.get("/schemas/fields/<field_id>")
def get_field(field_id: str):
    """Get one field. ``200`` / ``404``.

    Auth: ``schemas:read``.
    """
    context = get_current_context()
    field = _repository.get_field(context.tenant_id, field_id)
    if field is None:
        raise SchemaNotFoundError(f"No field {field_id!r} in this tenant.")
    response = json_response(_serialize(field), convert_case=False, app=app)
    response.headers["ETag"] = _field_etag(field)
    return response


@app.patch("/schemas/fields/<field_id>")
def update_field_presentation(field_id: str):
    """Update presentation attributes only. ``200`` / ``404`` / ``412`` / ``422`` / ``428``.

    Auth: ``schemas:update``. ``If-Match`` is required.

    **There is no rename here**, and that is a structural point rather than a missing
    feature: the wire NAME lives on the block's field reference, because it is the
    JSON property, the mapping path and the query key — all per-block facts. Changing it is
    a new block major, not a field edit.

    A semantic attribute is refused with ``SCHEMA-041`` and the rejection **names the
    published majors that pin the field**, because "this is immutable" without saying what
    made it immutable leaves the caller unable to act. Refused for a *mutable* field too:
    a semantic change is a new field id whether or not anything pins it yet, so accepting
    the edit while unpinned would make the rule depend on timing — a caller would learn it
    the first time a publish happened to land in between.
    """
    context = get_current_context()
    field = _repository.get_field(context.tenant_id, field_id)
    if field is None:
        raise SchemaNotFoundError(f"No field {field_id!r} in this tenant.")
    # The 59 catalog fields are system-owned and visible to every tenant through the
    # repository merge. Editing one here would write a tenant-partition row shadowing the
    # platform record, so the fence refuses it — a tenant wanting different presentation
    # authors its own field. Platform authority passes through: the platform edits its own
    # catalog on these same routes.
    assert_tenant_may_mutate(
        field,
        record_kind="field",
        record_id=field_id,
        has_platform_authority=has_platform_schema_authority(context),
    )

    raw = app.current_event.json_body or {}
    submitted_semantic = sorted(_SEMANTIC_ATTRIBUTES & set(raw))
    if submitted_semantic:
        pinned = ", ".join(field.referenced_by_published_majors or []) or "nothing yet"
        raise FieldSemanticsImmutableError(
            f"Cannot change {submitted_semantic} on {field_id!r}: semantic attributes are "
            f"frozen and a semantic change is expressed as a NEW field id, so that every "
            f"published major stays reproducible and its contentHash stable. "
            f"Pinned by: {pinned}. Presentation attributes "
            f"({sorted(_PRESENTATION_ATTRIBUTES)}) are editable here (SCHEMA-041)."
        )

    # If-Match is REQUIRED (428 when absent, 412 when stale), as on the block and config
    # routes. It is compared against what was read, and the write below is conditioned on the
    # revision read, so a concurrent edit between the two is a 412 rather than an overwrite.
    assert_if_match(app.current_event.headers, _field_etag(field))
    expected_revision = field.revision

    body = parse_request_body(app, UpdateFieldPresentationRequest)
    if body.display_names is not None:
        assert_display_names(body.display_names, name=field_id)
    if body.value_names is not None:
        # Against the field's own enum, which is frozen: names follow the values it has.
        assert_value_names(
            body.value_names,
            str(field.type),
            (field.constraints or {}).get("enum"),
            name=field_id,
        )
    if body.item_label is not None:
        assert_item_label(
            body.item_label,
            str(field.type),
            (field.constraints or {}).get("items"),
            name=field_id,
        )
    updated = field.model_copy(
        update={
            "item_label": (
                list(body.item_label)
                if body.item_label is not None
                else list(field.item_label or [])
            ),
            "value_names": (
                {k: dict(v) for k, v in body.value_names.items()}
                if body.value_names is not None
                else {k: dict(v) for k, v in (field.value_names or {}).items()}
            ),
            "display_names": (
                dict(body.display_names)
                if body.display_names is not None
                else dict(field.display_names or {})
            ),
            "display_name": (
                body.display_name if body.display_name is not None else field.display_name
            ),
            "description": (
                body.description if body.description is not None else field.description
            ),
            "updated_at": utc_iso(),
        }
    )

    # `expect_new=False`: this is an update of a record that must already exist. Passing
    # True would make every presentation edit a 409.
    write_tenant = _write_tenant(updated, context.tenant_id)
    stored = _repository.put_field(
        write_tenant, updated, expect_new=False, expected_revision=expected_revision
    )
    response = json_response(_serialize(stored), convert_case=False, app=app)
    response.headers["ETag"] = _field_etag(stored)
    return response


@app.delete("/schemas/fields/<field_id>")
def delete_field(field_id: str):
    """Delete a field no published version uses. ``200`` / ``403`` / ``404`` / ``409``.

    Auth: ``schemas:delete`` (admins only). A field a published version references is
    immutable and stays: the version snapshots it, and deleting it would make that version
    unexplainable. Retire a field by leaving it out of the next version. A system field is
    platform-owned, so a tenant is refused (``SCHEMA-007``); the platform is refused too
    (``SCHEMA-075``), because a tenant's published version may use it and that cannot be
    checked from here.
    """
    context = get_current_context()
    field = _repository.get_field(context.tenant_id, field_id)
    if field is None:
        raise SchemaNotFoundError(f"No field {field_id!r} in this tenant.")
    assert_tenant_may_mutate(
        field,
        record_kind="field",
        record_id=field_id,
        has_platform_authority=has_platform_schema_authority(context),
    )
    if field.origin is Origin.SYSTEM:
        # Every tenant may use a system field in its own blocks, and this service reads one
        # partition at a time, so "no published version uses it" cannot be established for a
        # shared field. A system field leaves through a catalog change, never through here.
        raise NotDeletableError(
            f"Field {field_id!r} is a system field that any tenant's block may use, so it "
            "cannot be deleted. Remove it from the platform catalog instead (SCHEMA-075)."
        )
    write_tenant = _write_tenant(field, context.tenant_id)
    using = _repository.published_versions_using_field(write_tenant, field_id)
    if using or field.referenced_by_published_majors or field.immutable:
        pinned = ", ".join(using or field.referenced_by_published_majors or []) or (
            "a published version"
        )
        raise NotDeletableError(
            f"Field {field_id!r} is used by {pinned} and cannot be deleted. Leave it out of "
            "the next version instead (SCHEMA-075)."
        )
    _repository.delete_field(write_tenant, field_id)
    return json_response({"fieldId": field_id, "deleted": True}, convert_case=False, app=app)


__all__ = [
    "CreateFieldRequest",
    "UpdateFieldPresentationRequest",
    "create_field",
    "delete_field",
    "get_field",
    "list_fields",
    "update_field_presentation",
]

# Referenced so a linter does not report the import as unused; the exception type is part
# of this module's declared contract even where it is raised from the domain.
_ = OpaqueIdRequiredError
