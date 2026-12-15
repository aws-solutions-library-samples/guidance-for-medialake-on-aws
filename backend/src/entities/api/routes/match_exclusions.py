"""``/entities/match-exclusions`` — keep-distinct decisions.

A match exclusion means "keep these identities separate" for automated matching. A
reviewer who says "these two are different people" writes one
(``MATCH-EXCLUSION#{other}`` in each entity's partition).
This route is how the pipeline honours it: ``face-resolve`` consults constraints
before it reuses an identity a collection match proposed, so a human decision
is never overridden by a later run's automation. A node cannot read the table,
so it asks.

**Queried by entity id, plural.** The caller has a handful of candidate entity ids from
``face-suggest``'s ``collection_matches`` and needs to know which pairings are
suppressed. Constraints are stored in both directions precisely so this read is
one query per entity rather than a scan, and so the caller does not have to reconstruct
a canonical pair ordering correctly.

**Expired constraints are absent, not marked.** Filtering happens at read time in the
repository rather than by a reaper: a suppression that has lapsed must stop applying
immediately, and waiting for a sweeper would keep suppressing a correct match for
however long the schedule takes. So a caller can treat everything returned as live.

Removal (``DELETE /entities/match-exclusions/{a}/{b}``) lets matching consider the
pair together again. It is restricted to the Review Service and administrators
(``entities.match-exclusions:remove``); it is not relationship deletion.

Registered before ``get_entity`` in ``handler.py`` — both are two-segment GET routes
and Powertools matches on first registration, so ``/entities/<entity_id>`` would
otherwise look up an entity named "match-exclusions".

"""

from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.identity import require_identity_bearing
from handler import app, logger, tracer
from infra.identity_repository import IdentityRepository
from infra.person_resolution_repository import PersonResolutionRepository
from infra.repositories import EntityRepository
from routes._provenance import activity_context

from models import (
    CreateMatchExclusionRequest,
    MatchExclusionListResponse,
    MatchExclusionResponse,
)
from shared_utilities import get_current_context, json_response, no_content_response
from shared_utilities.exceptions import ValidationError

_identity = IdentityRepository()
_resolution_rows = PersonResolutionRepository()
_entities = EntityRepository()

#: Cap on ids per request. A broadcast hour yields 15–40 clusters and each
#: carries a small ranked match list, so this is generous for the real caller while
#: keeping one request from turning into an unbounded fan of queries.
MAX_ENTITY_IDS = 100

#: How widely a keep-distinct decision applies. Mirrored from the Review Service's
#: vocabulary because an Entity Service Lambda cannot import reviews code — but the
#: DEFAULTS below live here and only here, because this service owns the row. A caller
#: omitting them gets the policy rather than inventing one.
CONSTRAINT_SCOPES = ("asset", "production", "tenant")
DEFAULT_CONSTRAINT_SCOPE = "tenant"

#: Tenant-wide because "these are different people" is a fact about the people, not
#: about the asset somebody happened to be looking at — but paired with an expiry for
#: exactly that reason: an appearance changes, and a permanent suppression would keep
#: blocking the correct match forever.
DEFAULT_CONSTRAINT_TTL_DAYS = 180


@app.get("/entities/match-exclusions")
@tracer.capture_method
def list_match_exclusions():
    """Live constraints involving any of the given entity ids.

    Query: ``?entityIds=entity-a,entity-b``. Required — an unfiltered listing would
    be a tenant-wide scan whose only real caller does not want it, and returning
    everything by default is how an expensive query becomes the default.
    """
    ctx = get_current_context()
    raw = (app.current_event.get_query_string_value("entityIds", "") or "").strip()
    if not raw:
        raise ValidationError(
            "entityIds is required: pass the candidate entity ids as a comma-separated "
            "list (e.g. ?entityIds=entity-a,entity-b)"
        )

    entity_ids = [part.strip() for part in raw.split(",") if part.strip()]
    if not entity_ids:
        raise ValidationError("entityIds contained no usable ids")
    if len(entity_ids) > MAX_ENTITY_IDS:
        raise ValidationError(
            f"entityIds carries {len(entity_ids)} ids, over the {MAX_ENTITY_IDS} cap; "
            "split the request"
        )

    rows = _identity.list_match_exclusions(ctx.tenant_id, entity_ids)
    return json_response(
        MatchExclusionListResponse(items=[MatchExclusionResponse.from_item(row) for row in rows])
    )


@app.post("/entities/match-exclusions")
@tracer.capture_method
def create_match_exclusion():
    """Record a keep-distinct decision between two identities.

    The **only** writer is a review outcome — the Review Service calls this when a
    reviewer decides two identities are different people. It is not exposed to
    pipeline principals: automation may *consult* a constraint and must never plant one,
    because the whole purpose of the row is to stop automation re-proposing a pairing a
    human already rejected.

    Both directions are written (in the repository), so the read side is one query per
    entity and no caller has to reconstruct a canonical pair ordering.

    Idempotent: re-recording the same pair overwrites the two rows with the same values,
    which is what makes a retried decision safe.
    """
    ctx = get_current_context()
    body = CreateMatchExclusionRequest.model_validate(app.current_event.json_body or {})

    scope = (body.scope or DEFAULT_CONSTRAINT_SCOPE).strip().lower()
    if scope not in CONSTRAINT_SCOPES:
        raise ValidationError(f"scope must be one of {', '.join(CONSTRAINT_SCOPES)}; got {scope!r}")

    now = datetime.now(UTC)
    expires_at = (body.expires_at or "").strip() or _default_expiry(now)
    decided_by = _decided_by(ctx, body.authorization)

    _assert_both_exist(ctx.tenant_id, body.entity_a, body.entity_b)

    _identity.put_match_exclusion(
        ctx.tenant_id,
        entity_a=body.entity_a,
        entity_b=body.entity_b,
        scope=scope,
        expires_at=expires_at,
        decided_by=decided_by,
        review_id=body.authorization.review_id,
        ctx=activity_context(ctx),
    )
    # The pair stops being a review question.
    _resolution_rows.clear_duplicate_pair(ctx.tenant_id, body.entity_a, body.entity_b)

    logger.info(
        "entities: recorded a keep-distinct constraint",
        extra={
            "entity_a": body.entity_a,
            "entity_b": body.entity_b,
            "scope": scope,
            "expires_at": expires_at,
            "review_id": body.authorization.review_id or "",
            "tenant_id": ctx.tenant_id,
        },
    )

    return json_response(
        MatchExclusionResponse.from_item(
            {
                "entity_id": body.entity_a,
                "other_entity_id": body.entity_b,
                "scope": scope,
                "expires_at": expires_at,
                "review_id": body.authorization.review_id or "",
                "decided_by": decided_by,
                "created_at": now.isoformat(),
            }
        ),
        status_code=201,
    )


@app.delete("/entities/match-exclusions/<entity_a>/<entity_b>")
@tracer.capture_method
def remove_match_exclusion(entity_a: str, entity_b: str):
    """Remove a keep-distinct decision (both directions, one transaction). 204.

    Either order of the pair names the same exclusion. Removing one that does not
    exist is 404, so a caller that thought it removed something learns it did not.
    """
    ctx = get_current_context()
    removed = _identity.remove_match_exclusion(
        ctx.tenant_id, entity_a, entity_b, ctx=activity_context(ctx)
    )
    if not removed:
        raise NotFoundError(f"no match exclusion between {entity_a} and {entity_b}")
    logger.info(
        "entities: removed a keep-distinct constraint",
        extra={"entity_a": entity_a, "entity_b": entity_b, "tenant_id": ctx.tenant_id},
    )
    return no_content_response()


def _default_expiry(now: datetime) -> str:
    """The policy expiry, computed here because this service owns the row."""
    return (now + timedelta(days=DEFAULT_CONSTRAINT_TTL_DAYS)).isoformat()


def _decided_by(ctx: Any, authorization: Any) -> dict[str, str]:
    """Who decided, in the same shape the transition routes record.

    A ``reviewId`` means a person decided; a ``policyRef`` means a configured policy
    did. Recording which is what makes the row auditable afterwards — and a constraint
    whose origin is unknown is one nobody will dare remove.
    """
    if authorization.review_id:
        return {
            "kind": "review",
            "reference": authorization.review_id,
            "actor": ctx.user_id or "",
        }
    return {
        "kind": "policy",
        "reference": authorization.policy_ref or "",
        "run_id": authorization.run_id or "",
    }


def _assert_both_exist(tenant_id: str, entity_a: str, entity_b: str) -> None:
    """Refuse a constraint naming an identity this tenant does not have.

    Without this a typo'd id writes a permanent suppression against nothing, which is
    invisible: the read side filters by entity id, so the bogus row never appears next to
    the identity somebody meant. Two reads on the write path of a rare call is a cheap
    price for a row nobody can debug later.
    """
    rows = [(entity_id, _entities.get(tenant_id, entity_id)) for entity_id in (entity_a, entity_b)]
    missing = [entity_id for entity_id, row in rows if row is None]
    if missing:
        raise NotFoundError(
            "cannot record a keep-distinct constraint naming "
            f"{', '.join(missing)}: no such identity in this tenant"
        )
    # "These are different people" is a fact about two real identities; a character or
    # story place is refused at either end.
    for _entity_id, row in rows:
        require_identity_bearing(row)
