"""Evidence conflicts and the reviewers' decisions the assign nodes read (person-faces).

``POST /entities/identity/conflicts``        raise an ``evidence.conflict`` item (pipeline)
``GET  /entities/identity/human-decisions``  the decisions under the caller's assignment ids

A conflict is two or more persons for one subject (an hour or asset speaker ``S{n}``, or a
face ``F{n}``) under one assignment id, from evidence of different kinds (a card says P,
the face says Q). Nothing is rewritten: the row is an ``EVIDENCEPROPOSAL#`` with its
review item (the outbox), and a reviewer's ``choose`` is recorded as
``HUMANDECISION#{scope}#{assignmentId}#{subject}``, which the decision point reads.

The read answers only rows under the listed assignment ids, so a decision taken on an
older numbering of the scope never applies to a renumbered subject.
"""

from __future__ import annotations

import re
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from boto3.dynamodb.conditions import Key
from handler import app, tracer
from infra import identity_keys as keys
from infra.identity_proposals_repository import IdentityProposalsRepository, _control
from infra.repositories import EntityRepository

from models import (
    HumanDecisionListResponse,
    HumanDecisionResponse,
    IdentityConflictRequest,
)
from shared_utilities import entity_keys as ek
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError

_proposals = IdentityProposalsRepository()
_entities = EntityRepository()

_ASSET = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_ASSIGNMENT = re.compile(r"^[a-z0-9]{16,32}$")
#: Assignment ids one read may name (a scope has a faces and a speakers numbering).
_MAX_ASSIGNMENTS = 10


@app.post("/entities/identity/conflicts")
@tracer.capture_method
def raise_identity_conflict():
    """Record that evidence names different persons for one subject; nothing is rewritten."""
    ctx = get_current_context()
    req = parse_request_body(app, IdentityConflictRequest)
    if getattr(ctx, "principal_type", "user") != "service":
        raise ForbiddenError("evidence conflicts are raised by pipeline services only")
    if not (req.authorization.policy_ref and req.authorization.run_id):
        raise ForbiddenError("an evidence conflict requires a policyRef + runId authorization")
    if not (
        ctx.has_permission("entities.faces:resolve")
        or ctx.has_permission("entities.voices:resolve")
    ):
        raise ForbiddenError("entities.faces:resolve or entities.voices:resolve is required")
    refs: list[dict[str, Any]] = [
        {k: v for k, v in e.items() if k in ("asset_id", "time_ms", "crop_key", "text")}
        for e in req.evidence
        if isinstance(e, dict)
    ]
    if req.basis:
        refs.append({"text": "; ".join(f"{p}: {b}" for p, b in sorted(req.basis.items()))[:500]})
    if req.kind == "name.variant":
        return json_response(_name_variant(ctx.tenant_id, req))
    pid = _proposals.put_evidence_proposal(
        ctx.tenant_id,
        scope=req.scope_asset_id,
        assignment_id=req.assignment_id,
        subject=req.subject,
        person_ids=req.person_ids,
        score=req.score,
        evidence_refs=refs[:24],
    )
    return json_response({"proposalId": pid, "created": bool(pid)})


def _name_variant(tenant_id: str, req: IdentityConflictRequest) -> dict[str, Any]:
    """A spoken-name person and a face-named person as one person: a ``name.variant``
    proposal with the face as evidence. Never a merge; a reviewer decides."""
    a, b = req.person_ids[0], req.person_ids[1]
    rows = _entities.batch_get(tenant_id, [a, b])
    missing = [p for p in (a, b) if p not in rows]
    if missing:
        raise BadRequestError(f"personIds: unknown persons {missing}")

    def facts(person: str) -> tuple[str, list[str]]:
        row = rows[person]
        return str(row.get("name") or ""), [str(x) for x in row.get("aliases") or []][:20]

    a_name, a_aliases = facts(a)
    b_name, b_aliases = facts(b)
    pair = _proposals.put_name_proposal(
        tenant_id,
        a=a,
        b=b,
        name_similarity=float(req.score or 0.0) / 100.0,
        structural_score=None,
        a_name=a_name,
        b_name=b_name,
        a_aliases=a_aliases,
        b_aliases=b_aliases,
        a_asset_count=None,
        b_asset_count=None,
        source=f"face_evidence:{req.scope_asset_id}:{req.assignment_id}:{req.subject}",
    )
    return {"proposalId": pair, "created": bool(pair)}


@app.get("/entities/identity/human-decisions")
@tracer.capture_method
def list_human_decisions():
    """Reviewers' choices for one scope, under the listed assignment ids only."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    scope = str(params.get("scopeAssetId") or "").strip()
    if not _ASSET.match(scope):
        raise BadRequestError("scopeAssetId is required")
    assignments = [
        a.strip() for a in str(params.get("assignmentIds") or "").split(",") if a.strip()
    ]
    if not assignments or len(assignments) > _MAX_ASSIGNMENTS:
        raise BadRequestError(f"assignmentIds names 1 to {_MAX_ASSIGNMENTS} assignment ids")
    if any(not _ASSIGNMENT.match(a) for a in assignments):
        raise BadRequestError("assignmentIds holds assignment ids")
    return json_response(
        HumanDecisionListResponse(items=decisions(ctx.tenant_id, scope, assignments))
    )


def decisions(tenant_id: str, scope: str, assignments: list[str]) -> list[HumanDecisionResponse]:
    out: list[HumanDecisionResponse] = []
    for assignment in dict.fromkeys(assignments):
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ek.tenant_pk(tenant_id))
            & Key("SK").begins_with(keys.human_decision_prefix(scope, assignment)),
        }
        while True:
            response = _control().query(**kwargs)
            for row in response.get("Items", []):
                out.append(
                    HumanDecisionResponse(
                        scope_asset_id=scope,
                        assignment_id=assignment,
                        subject=str(row.get("subject") or ""),
                        person_id=str(row.get("person_id") or ""),
                        decided_at=str(row.get("decided_at") or "") or None,
                        review_id=str(row.get("review_id") or "") or None,
                    )
                )
            last = response.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
    return out
