"""Identity lifecycle transitions — the ONLY writers of the identity fields.

``POST /entities/{id}/promote``   set or change ``identityKind``
``POST /entities/{id}/verify``    set ``verificationState``
``POST /entities/{id}/merge``     mark this entity merged into another

Why routes rather than ``PATCH``: ``identityKind``,
``lifecycleState`` and ``verificationState`` are ``systemDefined`` on the seeded
``person`` schema, so SCHEMA-007 forces ``editable=False`` and no generic write
path can reach them. That is deliberate — a user hand-setting
``verificationState`` to ``human_confirmed`` is exactly the audit hole the field
exists to close. Each route therefore validates the transition against an explicit
state machine and records **who** acted and **what authorized them**: a
``reviewId`` for a human decision, a ``policyRef`` plus run id for an unattended
one. Exactly one, never neither.

One invariant holds regardless of caller, capability or deployment mode:
``human_confirmed`` is reachable only from a human decision. A ``policyRef`` can
set ``machine_named`` and no more. It is enforced in the domain
(``validate_verification_transition``), not here, so every future caller inherits
it.

``merge`` shares the ``entities:transition`` capability but is withheld from
pipeline principals at the route: a pipeline may classify an identity it minted,
never collapse two identities a human curated. It is also the **sole** emitter of
``EntityMerged`` — the async ``identity_resolution`` worker proposes merges and
does not perform them, so every consumer downstream reacts to a
completed, attributed write instead of to a worker's opinion.

``promote`` additionally re-validates the entity's EXISTING relationships against
their contracts' kind constraints before it lands. A contract may require,
say, a ``human_person`` source, so re-kinding an endpoint would leave an edge no
contract permits — and nothing would notice, because endpoint enforcement runs at
link time. The transition is refused with the offending relationship ids
(``ENT_KIND_CONSTRAINT_VIOLATION``). No seeded contract narrows by kind since
``portrays`` was retired; the check guards tenant-authored ones.

All three routes refuse a NARRATIVE entity — a ``character`` or a
``narrative-location`` — by type (``ENT_NOT_AN_IDENTITY``), at either end of a merge. A role has no face to identify and no identity
history to curate; the person who plays it does, linked by ``depicts``.

All three routes are additionally gated by ``faces.unattended_identities``:
with the flag off, a ``policyRef`` is not acceptable evidence and the transition is
refused (403). The capability catalog cannot express this — a pipeline principal
legitimately holds ``entities:transition`` in every deployment, because it still
classifies identities a review authorized. What the flag changes is whether an
unattended *decision* is acceptable, which is a property of the deployment.
"""

from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.events import EntityMerged, entity_updated
from domain.identity import (
    ARCHIVED,
    MERGED,
    IdentityTransitionError,
    require_identity_bearing,
    validate_identity_kind,
    validate_lifecycle_transition,
    validate_verification_transition,
)
from domain.relationships import (
    KindConstraintViolationError,
    kind_transition_violations,
)
from handler import app, logger, tracer
from infra import identity_merge
from infra.identity_repository import IdentityRepository
from infra.person_resolution_repository import PersonResolutionRepository
from infra.repositories import EntityRepository
from routes._provenance import activity_context
from routes.relationship_linker import relationship_type_catalog

from models import (
    ArchiveEntityRequest,
    EntityDetailResponse,
    IdentityAuthorization,
    MergeEntityRequest,
    PromoteEntityRequest,
    VerifyEntityRequest,
)
from shared_utilities import (
    ENV_FACES_UNATTENDED_IDENTITIES,
    feature_enabled,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.exceptions import (
    ForbiddenError,
    MediaLakeError,
    UnprocessableEntityError,
    ValidationError,
)

_resolution_rows = PersonResolutionRepository()

#: The authorizer-verified service id of the Review Service (X-Source-Service, bound
#: to its role). The only service principal that may merge: it applies a reviewer's
#: ``merge_into`` decision when no pipeline is waiting for it.
_REVIEW_SERVICE = "reviews-service"
_repository = EntityRepository()
_identity = IdentityRepository()


def _unattended_identities_permitted() -> bool:
    """Whether this deployment permits an unattended identity transition.

    Read per call rather than cached at import. The value cannot change without a
    redeploy, so caching would be correct — but it costs one dict lookup to skip
    and it makes the flag impossible to exercise in a test without controlling
    import order, which is a bad trade for a gate this consequential.

    ABSENT reads as FALSE (see ``shared_utilities.identity_features``). A Lambda
    that missed the wiring withholds unattended naming instead of granting it, so
    the failure mode of a config mistake is "a human has to decide", never "a
    machine decided and nobody was asked".
    """
    return feature_enabled(ENV_FACES_UNATTENDED_IDENTITIES)


def _require_unattended_permitted(authorization: IdentityAuthorization, action: str) -> None:
    """Refuse a ``policyRef`` transition when the deployment is review-gated.

    ``faces.unattended_identities: false`` means pipelines cannot mint or name
    identities without a review. The capability catalog cannot express this — a
    pipeline principal legitimately holds ``entities:transition`` in EVERY
    deployment, because it still needs to classify identities that a review
    authorized. What changes with the flag is whether a ``policyRef`` is
    acceptable *evidence*, which is a property of the deployment, not of the
    caller.

    Enforced here rather than in the domain because the domain's job is the state
    machine (which transitions are legal from which states) and that is invariant.
    This is a deployment posture, and mixing the two would make
    ``validate_verification_transition`` un-unit-testable without an environment.

    Raises:
        MediaLakeError: 403 ``UNATTENDED_IDENTITIES_OFF`` when the transition is authorized by a policy and the
            deployment does not permit unattended identities.
    """
    if authorization.by_human or _unattended_identities_permitted():
        return
    # Own code, so a pipeline node can tell this refusal from any other 403.
    raise MediaLakeError(
        f"{action} authorized by policyRef '{authorization.policy_ref}' is refused: this "
        "deployment sets faces.unattended_identities=false, so an identity transition "
        "requires a reviewId (a human decision). Route the proposal through a review.",
        error_code="UNATTENDED_IDENTITIES_OFF",
        status_code=403,
    )


def _load(tenant_id: str, entity_id: str) -> dict[str, Any]:
    """The live entity a transition addresses — refused if it is not an identity.

    Every caller is a transition route, so the narrative-type refusal lives here
    rather than at three call sites that could drift: a ``character`` or a story
    place is refused before anything else about it is read or written.
    """
    item = _repository.get(tenant_id, entity_id)
    if item is None or item.get("status") == "deleted":
        raise NotFoundError(f"Entity '{entity_id}' not found")
    require_identity_bearing(item)
    return item


def _audit_entry(
    kind: str, authorization: IdentityAuthorization, ctx: Any, **detail: Any
) -> dict[str, Any]:
    """The record of a transition and the evidence behind it.

    Stored as the transition's Activity ``details`` in the entity's own partition,
    because the question an auditor asks — "who decided this person was who we say
    they are?" — has to be answerable from the entity, without replaying a bus.
    """
    entry: dict[str, Any] = {
        "kind": kind,
        "at": datetime.now(UTC).isoformat(),
        "performed_by": ctx.user_id or getattr(ctx, "principal_id", ""),
        "performed_by_type": getattr(ctx, "principal_type", "user"),
        "by_human": authorization.by_human,
    }
    if authorization.review_id:
        entry["review_id"] = authorization.review_id
    else:
        entry["policy_ref"] = authorization.policy_ref
        entry["run_id"] = authorization.run_id
    entry.update({key: value for key, value in detail.items() if value is not None})
    return entry


def _apply(
    ctx: Any,
    entity_id: str,
    updates: dict[str, Any],
    entry: dict[str, Any],
    *,
    survivor_id: str | None = None,
) -> dict[str, Any]:
    """Persist the field changes with the transition recorded as Activity, committing
    ``EntityUpdated`` (and ``EntityMerged`` for a merge) with them.

    The transition's audit entry (who, under which review or policy, from what to
    what) is the Activity row's ``details``; it is no longer appended to a list on
    the entity row.

    ``EntityUpdated`` matters more than it looks: the projector reindexes on it, and
    without it a promoted identity would keep its old ``lifecycleState`` in
    OpenSearch and stay hidden from (or visible to) the wrong queries.
    """
    write_ctx = activity_context(ctx)
    if survivor_id is not None:
        updated = _repository.merge_into(
            ctx.tenant_id,
            entity_id,
            survivor_id,
            updates,
            ctx=write_ctx,
            details=entry,
            event_for=lambda after: [
                entity_updated(ctx.tenant_id, after, ctx.user_id),
                EntityMerged(
                    canonical_entity_id=survivor_id,
                    merged_entity_id=entity_id,
                    confidence_score=1.0,
                    tenant_id=ctx.tenant_id,
                    performed_by=ctx.user_id or getattr(ctx, "principal_id", ""),
                ),
            ],
        )
    else:
        updated = _repository.update(
            ctx.tenant_id,
            entity_id,
            updates,
            ctx=write_ctx,
            details=entry,
            event_for=lambda after: entity_updated(ctx.tenant_id, after, ctx.user_id),
        )
    if updated is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    return updated


def _assert_kind_transition_leaves_no_invalid_edges(
    tenant_id: str, entity_id: str, item: dict[str, Any], updates: dict[str, Any]
) -> None:
    """Refuse a kind transition that would invalidate this entity's existing edges.

    A relationship type may narrow an endpoint by identity kind — a tenant contract
    may require, say, a ``human_person`` source. Changing an
    entity's kind after such a link exists would leave an edge the contract no longer
    permits, and nothing would ever notice: link-time enforcement runs at link time.

    So the promotion is refused, with the ids of the offending relationships, and
    the caller unlinks first. It refuses rather than cascading a delete because an
    edge somebody curated is not this route's to discard, and the two remedies
    (fix the kind, or drop the link) are a human's choice.

    Skipped entirely when the kind is unchanged — a verify or a lifecycle-only
    move cannot break a kind constraint, and the relationship scan is not free.
    """
    new_kind = updates.get("identity_kind")
    if not new_kind or new_kind == item.get("identity_kind"):
        return

    rows = _repository.list_relationships(tenant_id, entity_id)
    if not rows:
        return

    proposed = {**item, **updates}
    contracts = {rel_type.id: rel_type for rel_type in relationship_type_catalog(tenant_id)}
    violations = kind_transition_violations(entity_id, proposed, rows, contracts)
    if not violations:
        return

    offending = sorted({str(v["relationship_id"]) for v in violations})
    detail = ", ".join(
        f"{v['relationship_id']} ({v['relationship_type']} as {v['role']}: "
        f"{v['field']} must be one of {v['allowed']})"
        for v in violations
    )
    logger.info(
        "Refused identity-kind transition that would invalidate existing relationships",
        extra={
            "entity_id": entity_id,
            "to_identity_kind": new_kind,
            "relationship_ids": offending,
        },
    )
    raise KindConstraintViolationError(
        f"identityKind '{new_kind}' is incompatible with {len(offending)} existing "
        f"relationship(s): {detail}. Unlink them first, or promote to a kind those "
        "relationships permit.",
        relationship_ids=offending,
    )


def _refuse_review_service(ctx) -> None:
    """The Review Service holds ``entities:transition`` only to apply merges."""
    if getattr(ctx, "principal_id", "") == _REVIEW_SERVICE:
        raise ForbiddenError("the review service may merge identities, not classify them")


@app.post("/entities/<entity_id>/promote")
@tracer.capture_method
def promote_entity(entity_id: str):
    """Set or change ``identityKind``, optionally moving ``lifecycleState`` with it.

    Naming a draft is what makes it ``active``, and promotion is where that
    normally happens, so both can move in one audited step rather than two.
    """
    ctx = get_current_context()
    _refuse_review_service(ctx)
    req = parse_request_body(app, PromoteEntityRequest)
    _require_unattended_permitted(req.authorization, "promote")
    item = _load(ctx.tenant_id, entity_id)

    if item.get("lifecycle_state") == MERGED:
        raise UnprocessableEntityError(
            f"Entity '{entity_id}' is merged into "
            f"'{item.get('merged_into')}' — transition the surviving identity instead"
        )

    try:
        kind = validate_identity_kind(req.identity_kind)
        updates: dict[str, Any] = {"identity_kind": kind}
        if req.lifecycle_state is not None:
            updates["lifecycle_state"] = validate_lifecycle_transition(
                item.get("lifecycle_state"), req.lifecycle_state
            )
    except IdentityTransitionError as exc:
        raise UnprocessableEntityError(str(exc)) from exc

    entry = _audit_entry(
        "promote",
        req.authorization,
        ctx,
        identity_kind=kind,
        from_identity_kind=item.get("identity_kind"),
        lifecycle_state=updates.get("lifecycle_state"),
    )
    _assert_kind_transition_leaves_no_invalid_edges(ctx.tenant_id, entity_id, item, updates)
    updated = _apply(ctx, entity_id, updates, entry)
    return json_response(EntityDetailResponse.from_item(updated))


@app.post("/entities/<entity_id>/verify")
@tracer.capture_method
def verify_entity(entity_id: str):
    """Set ``verificationState``.

    ``human_confirmed`` requires a ``reviewId``. A ``policyRef`` — an unattended
    pipeline naming somebody it recognised — tops out at ``machine_named``, and the
    domain refuses the rest regardless of what the caller is permitted to do.
    """
    ctx = get_current_context()
    _refuse_review_service(ctx)
    req = parse_request_body(app, VerifyEntityRequest)
    _require_unattended_permitted(req.authorization, "verify")
    item = _load(ctx.tenant_id, entity_id)

    if item.get("lifecycle_state") == MERGED:
        raise UnprocessableEntityError(
            f"Entity '{entity_id}' is merged into '{item.get('merged_into')}' — "
            "verify the surviving identity instead"
        )

    try:
        state = validate_verification_transition(
            item.get("verification_state"),
            req.verification_state,
            by_human=req.authorization.by_human,
        )
    except IdentityTransitionError as exc:
        raise UnprocessableEntityError(str(exc)) from exc

    entry = _audit_entry(
        "verify",
        req.authorization,
        ctx,
        verification_state=state,
        from_verification_state=item.get("verification_state"),
    )
    updated = _apply(ctx, entity_id, {"verification_state": state}, entry)
    return json_response(EntityDetailResponse.from_item(updated))


@app.post("/entities/<entity_id>/archive")
@tracer.capture_method
def archive_entity(entity_id: str):
    """Move ``lifecycleState`` to ``archived``: hidden from default browse, still resolvable.

    The only writer of ``archived`` (``PATCH /entities/{id}`` refuses identity
    fields). A pipeline may call it, because archiving is classifying an identity
    it minted (a live interview that a later window retracted); it collapses nothing, unlike ``merge``. Re-archiving converges.
    """
    ctx = get_current_context()
    req = parse_request_body(app, ArchiveEntityRequest)
    _require_unattended_permitted(req.authorization, "archive")
    item = _load(ctx.tenant_id, entity_id)

    if item.get("lifecycle_state") == MERGED:
        raise UnprocessableEntityError(
            f"Entity '{entity_id}' is merged into '{item.get('merged_into')}' — "
            "archive the surviving identity instead"
        )
    if item.get("lifecycle_state") == ARCHIVED:
        return json_response(EntityDetailResponse.from_item(item))

    try:
        lifecycle = validate_lifecycle_transition(item.get("lifecycle_state"), ARCHIVED)
    except IdentityTransitionError as exc:
        raise UnprocessableEntityError(str(exc)) from exc

    entry = _audit_entry(
        "archive",
        req.authorization,
        ctx,
        lifecycle_state=lifecycle,
        from_lifecycle_state=item.get("lifecycle_state"),
        reason=req.reason,
    )
    updated = _apply(ctx, entity_id, {"lifecycle_state": lifecycle}, entry)
    return json_response(EntityDetailResponse.from_item(updated))


def _require_same_home_index(tenant_id: str, loser_id: str, survivor_id: str) -> None:
    """Both identities must be enrolled in the same face index, or in none (see
    ``infra.identity_merge.require_same_home_index``)."""
    identity_merge.require_same_home_index(_identity, tenant_id, loser_id, survivor_id)


@app.post("/entities/<entity_id>/merge")
@tracer.capture_method
def merge_entity(entity_id: str):
    """Mark the path entity as merged into another, and emit ``EntityMerged``.

    The loser keeps its row — that is the whole design. It gains
    ``lifecycleState: merged`` plus ``mergedInto``, drops out of default browse and
    search, and stays resolvable so every id ever handed out still points
    somewhere (``GET /entities/{id}?resolve=true`` follows the chain).

    Refused for service principals: collapsing two curated identities is not a
    machine decision, and the capability alone does not distinguish them.
    """
    ctx = get_current_context()
    review_service = getattr(ctx, "principal_id", "") == _REVIEW_SERVICE
    if getattr(ctx, "is_service", False) and not review_service:
        raise ForbiddenError(
            "merge requires a user or review-service principal — a pipeline may "
            "classify an identity it minted, not collapse two identities"
        )

    req = parse_request_body(app, MergeEntityRequest)
    if review_service and not req.authorization.review_id:
        # The Review Service applies a reviewer's decision; it
        # has no authority of its own to merge, so the decision must be named.
        raise ForbiddenError("a review-service merge must carry the reviewId it applies")
    _require_unattended_permitted(req.authorization, "merge")
    if req.merged_into == entity_id:
        raise ValidationError("an entity cannot be merged into itself")

    # One implementation with the identity_review_apply worker (person-faces): the
    # survivor and lifecycle checks, the same-home-index rule, the committed
    # EntityUpdated + EntityMerged, and the art and voice follow-ups.
    updated = identity_merge.merge_entities(
        ctx,
        entity_id,
        req.merged_into,
        authorization=req.authorization,
        activity=activity_context(ctx),
        entities=_repository,
        identity=_identity,
    )
    # The loser's observations, profile and name index follow the survivor
    # Unlike the art, a failure here FAILS the request: the
    # resolver would keep offering the loser's names to nobody. The merge itself is
    # committed and converges (an applied merge returns the loser's row again), so the
    # caller's retry re-runs only this move.
    _move_resolution_rows(ctx.tenant_id, updated, req.merged_into)
    return json_response(EntityDetailResponse.from_item(updated))


def _move_resolution_rows(tenant_id: str, loser: dict, survivor_id: str) -> None:
    moved = _resolution_rows.move_to_survivor(
        tenant_id,
        str(loser.get("entity_type_id") or ""),
        loser=str(loser.get("entity_id") or ""),
        survivor=survivor_id,
    )
    if moved:
        logger.info(
            "Merged person's resolution rows moved to the survivor",
            extra={"loser": loser.get("entity_id"), "survivor": survivor_id, "rows": moved},
        )
