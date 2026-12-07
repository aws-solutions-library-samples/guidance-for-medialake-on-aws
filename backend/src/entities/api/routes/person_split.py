"""Split and affiliations for resolved people.

``POST /entities/{id}/observations/move`` moves observations from a person to another or a
new person: membership, observation rows, both profiles and name rows (rebuilt from the
observations left on each side), the asset's links and its interviews' ``has-participant``
links for the moved speaker, and a keep-distinct decision between the two. It is how a wrong
merge, or a wrong automatic link, is undone.

``GET /entities/{id}/affiliations`` lists the profile's affiliations, most recently seen first.

Users only: separating two identities is a human decision, and the link writes go through
the ordinary relationship code under the caller's own permissions.

"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from handler import app, logger, tracer
from infra.identity_repository import IdentityRepository
from infra.person_resolution_repository import PersonResolutionRepository
from infra.repositories import EntityRepository
from pydantic import Field, model_validator
from routes._provenance import activity_context
from routes.asset_relationships import apply_create_asset_relationship
from routes.create_entity import mint_entity
from routes.match_exclusions import DEFAULT_CONSTRAINT_SCOPE, _default_expiry
from routes.relationships import apply_create_relationship, apply_delete_relationship

from models import CreateEntityRequest, CreateRelationshipRequest
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError, ValidationError
from shared_utilities.models import BaseRequest

_entities = EntityRepository()
_identity = IdentityRepository()
_rows = PersonResolutionRepository()

#: Observations per move request.
MAX_MOVE = 50

_CONTAINS = "contains-interview"
_PARTICIPANT = "has-participant"


class MoveObservationRef(BaseRequest):
    asset_id: str = Field(min_length=1, max_length=200)
    handle: str = Field(min_length=1, max_length=200)


class MoveTarget(BaseRequest):
    entity_id: str | None = Field(default=None, max_length=200)
    name: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _one(self) -> MoveTarget:
        if bool(self.entity_id) == bool(self.name):
            raise ValueError("target needs exactly one of entityId (existing) or name (new)")
        return self


class MoveAuthorization(BaseRequest):
    review_id: str | None = Field(default=None, max_length=200)


class MoveObservationsRequest(BaseRequest):
    observations: list[MoveObservationRef] = Field(min_length=1, max_length=MAX_MOVE)
    target: MoveTarget
    authorization: MoveAuthorization = Field(default_factory=MoveAuthorization)


@app.post("/entities/<entity_id>/observations/move")
@tracer.capture_method
def move_observations(entity_id: str):
    ctx = get_current_context()
    if getattr(ctx, "is_service", False):
        raise ForbiddenError("separating two identities is a human decision")
    req = parse_request_body(app, MoveObservationsRequest)
    return json_response(move(ctx, entity_id, req))


def move(ctx, source_id: str, req: MoveObservationsRequest) -> dict[str, Any]:
    tenant = ctx.tenant_id
    source = _entities.get(tenant, source_id, with_metadata=False)
    if source is None or source.get("status") not in (None, "active"):
        raise NotFoundError(f"Entity '{source_id}' not found")
    etype = str(source.get("entity_type_id") or "")
    if source.get("lifecycle_state") == "merged":
        raise ValidationError(f"Entity '{source_id}' is merged; move from its survivor")

    members = []
    for ref in req.observations:
        row = _rows.membership(tenant, source_id, ref.asset_id, ref.handle)
        if row is None:
            raise BadRequestError(
                f"observation {ref.asset_id}:{ref.handle} does not belong to '{source_id}'"
            )
        members.append(row)

    target_id = _target(ctx, source_id, etype, req, members)
    # Links first: a failure here leaves every observation where it was, so the caller's
    # retry starts from the same state (a link already moved no longer names the source).
    links = 0
    for asset_id in sorted({str(m["asset_id"]) for m in members}):
        handles = {str(m["handle"]) for m in members if str(m["asset_id"]) == asset_id}
        speakers = {_speaker(h) for h in handles} - {""}
        links += _move_links(ctx, asset_id, source_id, target_id, speakers, handles)
    moved: list[dict[str, str]] = []
    for row in members:
        _rows.move_observation(
            tenant,
            etype,
            asset_id=str(row["asset_id"]),
            handle=str(row["handle"]),
            source=source_id,
            target=target_id,
        )
        moved.append({"assetId": str(row["asset_id"]), "handle": str(row["handle"])})
    _rows.rebuild(tenant, etype, source_id)
    _rows.rebuild(tenant, etype, target_id)

    now = datetime.now(UTC)
    _identity.put_match_exclusion(
        tenant,
        entity_a=source_id,
        entity_b=target_id,
        scope=DEFAULT_CONSTRAINT_SCOPE,
        expires_at=_default_expiry(now),
        decided_by={
            "kind": "review" if req.authorization.review_id else "user",
            "reference": req.authorization.review_id or "observations/move",
            "actor": ctx.user_id or "",
        },
        review_id=req.authorization.review_id,
        ctx=activity_context(ctx),
    )
    _rows.clear_duplicate_pair(tenant, source_id, target_id)
    logger.info(
        "Moved observations",
        extra={"source": source_id, "target": target_id, "moved": len(moved), "links": links},
    )
    return {"sourceId": source_id, "targetId": target_id, "moved": moved, "linksMoved": links}


def _target(ctx, source_id: str, etype: str, req: MoveObservationsRequest, members) -> str:
    if req.target.entity_id:
        if req.target.entity_id == source_id:
            raise ValidationError("the target must be another person")
        survivor = _entities.resolve_survivor(ctx.tenant_id, req.target.entity_id)
        core = _entities.get(ctx.tenant_id, survivor or req.target.entity_id, with_metadata=False)
        if core is None or core.get("status") not in (None, "active"):
            raise NotFoundError(f"Target '{req.target.entity_id}' not found")
        if core.get("entity_type_id") != etype:
            raise ValidationError("the target must be a person of the same type")
        return str(core["entity_id"])
    first = members[0]
    metadata = {"sortName": req.target.name}
    if first.get("affiliation"):
        metadata["affiliation"] = str(first["affiliation"])
    item, _ = mint_entity(
        ctx,
        CreateEntityRequest.model_validate(
            {
                "entityTypeId": etype,
                "name": req.target.name,
                "metadata": metadata,
                "mintKey": f"identity:v2:{etype}:split:{source_id}:{first['asset_id']}:"
                f"{first['handle']}"[:512],
            }
        ),
    )
    return str(item["entity_id"])


def _speaker(handle: str) -> str:
    """The diarization speaker of a voice handle (``{asset}:{speaker}``); "" for a name."""
    if handle.startswith("name:") or ":" not in handle:
        return ""
    return handle.rsplit(":", 1)[1]


def _move_links(
    ctx, asset_id: str, source: str, target: str, speakers: set[str], handles: set[str]
) -> int:
    """Re-point this asset's links from *source* to *target*.

    A merge keeps the loser's links in place and redirects them on read, so a link to an
    entity merged INTO *source* is *source*'s link too; it is re-pointed the same way.
    """
    tenant = ctx.tenant_id
    moved = 0
    owners = {source, *_entities.merged_losers(tenant, source)}
    asset_links = _entities.list_asset_relationships(tenant, asset_id)
    # Leaving the asset: the source keeps no observation here, so every link this asset
    # (or one of its interviews) holds to the source was about the moved observations.
    leaving = not _rows.other_membership_in_asset(tenant, source, asset_id, exclude=handles)
    if leaving:
        for row in asset_links:
            if row.get("target_id") in owners:
                _repoint(ctx, row, asset_id=asset_id, target=target)
                moved += 1
    interviews = {
        str(r.get("target_id"))
        for r in asset_links
        if r.get("relationship_type") == _CONTAINS and r.get("target_id")
    }
    for interview in sorted(interviews):
        for row in _entities.list_outgoing_relationships(tenant, interview):
            if row.get("target_id") not in owners:
                continue
            if row.get("relationship_type") == _PARTICIPANT:
                # A participation names its speaker: it moves with that speaker's voice.
                speaker = str((row.get("metadata") or {}).get("speakerId") or "")
                take = speaker in speakers if speaker else leaving
            else:
                # A mention (from text) names no speaker; it moves when the source leaves
                # the asset. Before, it stayed on the source after a split.
                take = leaving
            if take:
                _repoint(ctx, row, entity_id=interview, target=target)
                moved += 1
    return moved


def _repoint(ctx, row: dict[str, Any], *, target: str, asset_id: str = "", entity_id: str = ""):
    rid = str(row["relationship_id"])
    # Addressed from the person's side, which may be a merged loser (see _move_links).
    apply_delete_relationship(ctx, str(row["target_id"]), rid, allow_merged=True)
    req = CreateRelationshipRequest.model_validate(
        {
            "relationshipType": row["relationship_type"],
            "targetEntityId": target,
            "metadata": dict(row.get("metadata") or {}),
        }
    )
    if asset_id:
        apply_create_asset_relationship(ctx, asset_id, req)
    else:
        apply_create_relationship(ctx, entity_id, req)


@app.get("/entities/<entity_id>/affiliations")
@tracer.capture_method
def list_affiliations(entity_id: str):
    ctx = get_current_context()
    items = _rows.affiliations(ctx.tenant_id, entity_id)
    return json_response(
        {
            "items": [
                {
                    "name": a["name"],
                    "firstSeen": a["first_seen"],
                    "lastSeen": a["last_seen"],
                    "count": a["count"],
                }
                for a in items
            ]
        }
    )
