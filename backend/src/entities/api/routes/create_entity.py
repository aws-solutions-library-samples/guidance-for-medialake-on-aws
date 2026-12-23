"""POST /entities — create a canonical entity.

Writes the entity to DynamoDB (the authoritative source) and emits an
``EntityCreated`` event so the GraphSyncWorker projects the vertex, the
IdentityResolutionWorker runs dedup, and the EmbeddingWorker generates the
vector. The entity's type must be governed by a schema block with a usable major (422
otherwise, 503 when the Schema service cannot answer on a projection miss); ``metadata`` is a
flat map of entity fields and its values are not yet validated against the block.

An optional ``relationships[]`` block creates the entity **and** its typed
links in one call. All inline links are **validated up-front** (resolve type,
load target, enforce endpoints/cardinality/self-link) before the entity is
written, so a bad link fails the whole request without leaving a dangling
entity. The new entity is the **source** of each link.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from domain.entity_types import STATUS_DEPRECATED
from domain.events import EntityCreated
from domain.identity import (
    UNVERIFIED,
    IdentityTransitionError,
    initial_lifecycle_state,
    require_identity_bearing,
    validate_identity_kind,
)
from domain.schema_events import namespace_for_type_slug
from handler import app, logger, tracer
from infra.namespace_config_resolver import NamespaceConfigWriteModeResolver
from infra.repositories import EntityRepository
from routes._provenance import activity_context, stamp_for_create
from routes.relationship_linker import persist_link, validate_link

from models import CreateEntityRequest, EntityDetailResponse
from shared_utilities import get_current_context, json_response, new_id, parse_request_body
from shared_utilities.exceptions import ValidationError

_repository = EntityRepository()
_write_mode_resolver = NamespaceConfigWriteModeResolver()

#: How the caller's principal maps onto an entity's ``origin``.
#:
#: This replaced a hardcoded ``"manual"``, which meant a pipeline-minted identity
#: claimed a human had entered it — and ``origin`` is exactly the field an auditor
#: reads to ask "did a person do this?". The request cannot set it.
_ORIGIN_BY_PRINCIPAL: dict[str, str] = {
    "user": "manual",
    "service": "system",
    "api_key": "import",
}


def _origin_for(ctx) -> str:
    return _ORIGIN_BY_PRINCIPAL.get(getattr(ctx, "principal_type", "user"), "manual")


#: The ``origin`` of an entity a bulk import created from someone else's records. A
#: person may have started the import, but nobody entered these values by hand — which
#: is the question ``origin`` exists to answer.
ORIGIN_IMPORT = "import"


def entity_id_for(tenant_id: str, mint_key: str | None) -> str:
    """Derive the entity id — deterministic when a mint key is supplied.

    An unattended mint must converge on retry: a
    ``face-resolve`` chunk that dies after minting 12 of 20 identities WILL be
    retried, and a random id would mint 12 duplicates — the exact defect a stable
    canonical id exists to prevent.

    The id is derived from the key rather than looked up by it because the
    entities table has no GSI by design, so there is nothing to query. Deriving it
    means the conditional write below is self-sufficient: the second attempt
    collides on the same key and reads back the winner. Same technique, and same
    reason, as ``deterministic_segment_id`` on the segment plane.

    Public because a caller holding a mint key can ask whether its entity already
    exists without minting: the OMC import resolves every identifier in a payload
    against the tenant in one batched read before it writes anything.
    """
    if not mint_key:
        return f"entity-{new_id()}"
    return f"entity-{uuid5(NAMESPACE_URL, f'{tenant_id}:{mint_key}')}"


@app.post("/entities")
@tracer.capture_method
def create_entity():
    """Create an entity, persist it, emit EntityCreated, and create inline links. Returns 201."""
    ctx = get_current_context()
    req = parse_request_body(app, CreateEntityRequest)
    item, status_code = mint_entity(ctx, req, require_governed_type=True)
    return json_response(EntityDetailResponse.from_item(item), status_code=status_code)


def require_governed_entity_type(tenant_id: str, entity_type_id: str) -> None:
    """The namespace rule for a create: the entity's TYPE must be governed by a block.

    ``metadata`` on a create is a flat map of entity fields (``sortName``, ``clusterId``,
    the keys a pipeline node reads off its source path), not a map of namespaces, so the rule
    cannot ask about its keys. It asks about the type, whose block namespace is
    ``entity.<type id>`` (:func:`domain.schema_events.namespace_for_type_slug`).

    The entities domain's own ``ENTITYTYPE#`` projection answers first: a live row means a
    major is published. On a projection miss only, the Schema service is asked for the
    namespace's config: a 404 is 422 ``METADATA_NAMESPACE_NOT_GOVERNED``, a block with no
    usable major (draft only, retired) is 422 ``METADATA_NAMESPACE_NO_USABLE_MAJOR``, and an
    answer that cannot be read is 503 ``SCHEMA_UNAVAILABLE``. Nothing is written on any of them.
    """
    row = _repository.get_entity_type_by_slug(tenant_id, entity_type_id)
    if row and row.get("status") != STATUS_DEPRECATED:
        return
    _write_mode_resolver.resolve([], namespace_for_type_slug(entity_type_id, "entity"))


def mint_entity(
    ctx: Any,
    req: CreateEntityRequest,
    *,
    follow_merges: bool = True,
    origin: str | None = None,
    require_governed_type: bool = False,
) -> tuple[dict[str, Any], int]:
    """Create one entity from a validated request: ``(item, 201)``, or ``(existing, 200)``.

    The whole of ``POST /entities`` minus the HTTP envelope, so a route that mints as
    one step of a larger operation (``POST /entities/faces/resolve``) goes through the
    SAME id derivation, conditional write, convergence and ``EntityCreated`` event
    rather than a second copy of them. 200 means a keyed mint converged on an entity
    that already existed; nothing was written and no event was published.

    A keyed mint that converges on a MERGED entity returns its survivor, with
    ``resolved_from`` naming the merged id, unless *follow_merges* is false. Pipelines
    mint with identity keys (``identity:v1:...``), and the key of a merged entity keeps
    deriving the merged id forever: without this every later run would link new
    evidence to an entity a human already merged away.

    ``origin`` overrides the principal-derived value for a caller that knows better —
    a bulk import is ``import`` even when a person started it. Never request-settable.

    ``require_governed_type`` applies the namespace rule (:func:`require_governed_entity_type`)
    after the request-shape checks and before anything is written. The routes that take the
    type from request input pass it; a caller that mints a type it has already confirmed
    (the import, which checks the published catalog; a split, which copies its source's type)
    does not.
    """
    if req.identity_kind is not None:
        try:
            validate_identity_kind(req.identity_kind)
        except IdentityTransitionError as exc:
            raise ValidationError(str(exc)) from exc

    if require_governed_type:
        require_governed_entity_type(ctx.tenant_id, req.entity_type_id)

    entity_id = entity_id_for(ctx.tenant_id, req.mint_key)

    if req.identity_kind is not None:
        # An identityKind is what starts an identity history (the lifecycle and
        # verification states below), and a character or a story place cannot have
        # one — the fourth way a role could otherwise become an identity, beside the
        # three transition routes that refuse it. No
        # entity id: the one minted above names nothing the caller can look up.
        require_identity_bearing({"entity_type_id": req.entity_type_id})

    # Validate all inline links up-front (no writes) so a bad link fails the
    # request before the entity is created. Track in-batch counts so cardinality
    # holds across multiple new links of the same type from this new source.
    #
    # The source entity does not exist yet, so a contract with endpoint
    # constraints is checked against a PROJECTION of the entity about to be
    # written — the same fields, from the request. Letting the linker fall back to
    # a read would find nothing and 404 on a link to an entity the caller is
    # creating in this very call.
    prospective_source = {
        "entity_id": entity_id,
        "entity_type_id": req.entity_type_id,
        "name": req.name,
        "metadata": req.metadata,
    }
    if req.identity_kind is not None:
        prospective_source["identity_kind"] = req.identity_kind
    source_added: dict[str, int] = {}
    target_added: dict[tuple[str, str], int] = {}
    validated: list[tuple] = []
    for link in req.relationships:
        rel_type, target_type = validate_link(
            ctx.tenant_id,
            source_id=entity_id,
            source_type=req.entity_type_id,
            link=link,
            extra_source=source_added.get(link.relationship_type, 0),
            extra_target=target_added.get((link.target_entity_id, link.relationship_type), 0),
            source_item=prospective_source,
        )
        source_added[rel_type.id] = source_added.get(rel_type.id, 0) + 1
        key = (link.target_entity_id, rel_type.id)
        target_added[key] = target_added.get(key, 0) + 1
        validated.append((link, rel_type, target_type))

    now = datetime.now(UTC).isoformat()
    provenance = stamp_for_create(ctx, req.produced_by)
    item = {
        "tenant_id": ctx.tenant_id,
        "entity_id": entity_id,
        "entity_type_id": req.entity_type_id,
        "name": req.name,
        "aliases": req.aliases,
        "external_ids": req.external_ids,
        "metadata": req.metadata,
        "status": "active",
        "origin": origin or _origin_for(ctx),
        "created_at": now,
        "created_by": ctx.user_id,
        "updated_at": now,
        "updated_by": ctx.user_id,
        # The ONE provenance stamp (contract `provenance`): who caused the creation,
        # the verified writer run, and the model calls whose output named this entity.
        "provenance": provenance,
    }
    if req.identity_kind is not None:
        item["identity_kind"] = req.identity_kind
        # Both service-derived, never accepted from the body: they are assertions
        # about process, and only the service can make them honestly. An entity
        # created WITH a name is active; an unnamed machine mint stays draft and is
        # hidden from default browse until somebody names it.
        item["lifecycle_state"] = initial_lifecycle_state(
            identity_kind=req.identity_kind, named=bool(req.name.strip())
        )
        item["verification_state"] = UNVERIFIED
    if req.mint_key:
        # Provenance, and the reason this id is what it is. Not an index — nothing
        # looks an entity up by it; the id already encodes it.
        item["mint_key"] = req.mint_key

    # Conditional on every create, so no path can silently OVERWRITE an existing
    # entity — that would take its audit trail out of step with reality. Only a
    # keyed mint treats the collision as convergence; an
    # unkeyed create uses a fresh uuid4, so a collision there is not idempotency,
    # it is a bug worth surfacing.
    created = _repository.create(
        item,
        ctx=activity_context(ctx, req.produced_by, stamp=provenance),
        if_absent=True,
        # Committed with the entity and published by the Activity relay.
        event_for=lambda _core: EntityCreated(
            entity_id=entity_id,
            tenant_id=ctx.tenant_id,
            name=req.name,
            entity_type=req.entity_type_id,
            aliases=list(req.aliases),
            external_ids=[f"{key}:{value}" for key, value in req.external_ids.items()],
            created_by=ctx.user_id,
            provenance=provenance,
        ),
    )
    if created is None:
        if not req.mint_key:
            raise ValidationError(
                f"entity id {entity_id} already exists — refusing to overwrite it. "
                "This should be unreachable for an unkeyed create; supply mintKey "
                "if an idempotent mint was intended"
            )
        existing = _repository.get(ctx.tenant_id, entity_id)
        if existing is None:  # pragma: no cover - lost the race then lost the row
            raise ValidationError(f"entity {entity_id} already exists but could not be read back")
        logger.info(
            "Idempotent mint converged on the existing entity",
            extra={"entity_id": entity_id, "mint_key": req.mint_key},
        )
        if follow_merges and existing.get("lifecycle_state") == "merged":
            survivor_id = _repository.resolve_survivor(ctx.tenant_id, entity_id)
            survivor = _repository.get(ctx.tenant_id, survivor_id) if survivor_id else None
            if survivor is not None and survivor_id != entity_id:
                logger.info(
                    "Idempotent mint converged on a merged entity; returning its survivor",
                    extra={"entity_id": entity_id, "survivor_id": survivor_id},
                )
                return {**survivor, "resolved_from": entity_id}, 200
        return existing, 200

    # Persist the pre-validated links now that the source entity exists.
    for link, rel_type, target_type in validated:
        persist_link(
            ctx.tenant_id,
            ctx.user_id,
            source_id=entity_id,
            source_type=req.entity_type_id,
            link=link,
            rel_type=rel_type,
            target_type=target_type,
        )

    # The repository's return carries what was committed (core_version 1); the
    # request-built item does not.
    return {**item, **created}, 201
