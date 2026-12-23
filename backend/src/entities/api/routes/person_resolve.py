"""``POST /entities/resolve`` — who is each observed person.

The caller reports what a programme showed: a name, an affiliation, web sources, a voice
handle. This route decides which person each observation is and writes the decision, inside
a lease on every name block the request touches, so two programmes resolving the same new
person at once get one entity: the second waits for the first's lease and then reads the
person the first wrote, with a consistent read of the name index rather than the search
projection.

``GET /entities/{id}/observations`` lists what a person was resolved from.

Rules (``domain.person_resolution`` holds 4 to 7):

1. the observation was resolved before → its person (``rule: observation``);
2. an exclusive evidence pointer has a holder → the holder (``rule: evidence``);
3. candidates: live people of the type under any name form (the name index, and people
   from before the index, found by search and indexed on the way);
4.-7. web identity, any earlier affiliation, the same asset, else create (``review`` when a
   same-name candidate disagrees on affiliation).

"""

from __future__ import annotations

import random
import time
import uuid
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.evidence import EvidencePointerError, canonical_evidence_key, validate_pointer
from domain.person_resolution import (
    Candidate,
    Observation,
    decide,
    encyclopedia_keys,
    knowledge_base_pointer,
    name_forms,
    normalise_name,
)
from handler import app, logger, tracer
from infra.identity_repository import EvidenceConflictError, IdentityRepository
from infra.person_resolution_repository import PersonResolutionRepository
from infra.repositories import EntityRepository
from infra.search_gateway import SearchUnavailableError, search_entities
from routes._provenance import activity_context, verify_run
from routes.create_entity import mint_entity, require_governed_entity_type

from models import CreateEntityRequest, ResolvePeopleRequest
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError, MediaLakeError

_entities = EntityRepository()
_identity = IdentityRepository()
_rows = PersonResolutionRepository()

#: Lease and budget: the face-mint numbers (``face_mint.py``), inside API Gateway's 29 s.
_LEASE_SECONDS = 20.0
_SECTION_BUDGET_SECONDS = 10.0
_LEASE_WAIT_SECONDS = 15.0
_POLL_MIN_SECONDS = 0.05
_POLL_MAX_SECONDS = 0.25
#: Search hits read per observation to find people from before the name index.
_LEGACY_SEARCH_LIMIT = 20

_clock = time.monotonic
_sleep = time.sleep

_LIVE_LIFECYCLE = frozenset({"", "active", "draft"})

#: The policy that authorizes the resolver's evidence bindings (an unattended write).
_POLICY_REF = "person-resolution/1"


class ResolveBusyError(MediaLakeError):
    """503: a name block is held by another caller for longer than the wait."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="RESOLVE_BUSY", status_code=503)


@app.post("/entities/resolve")
@tracer.capture_method
def resolve_people():
    ctx = get_current_context()
    if not ctx.has_permission("entities:create"):
        raise ForbiddenError("resolving people creates them, so it needs entities:create")
    req = parse_request_body(app, ResolvePeopleRequest)
    return json_response(resolve(ctx, req))


def resolve(ctx, req: ResolvePeopleRequest) -> dict[str, Any]:
    """The serialized section, without the HTTP envelope (a test drives it per thread)."""
    run_id, _writer = verify_run(ctx, req.run)
    # The type must be governed before a lease is taken or anything is minted (422 / 503).
    require_governed_entity_type(ctx.tenant_id, req.entity_type_id)

    forms = sorted({f for o in req.observations for f in name_forms(o.name, o.aliases)})
    if not forms:
        raise BadRequestError("no observation has a usable name")
    owner = uuid.uuid4().hex
    held: list[str] = []
    started = _clock()
    try:
        for form in forms:
            if not _acquire(ctx.tenant_id, req.entity_type_id, form, owner, started):
                raise ResolveBusyError(
                    "another resolution holds one of these names; retry shortly "
                    "(nothing was written)"
                )
            held.append(form)
        section = _clock()
        results = []
        for observation in req.observations:
            if _clock() - section > _SECTION_BUDGET_SECONDS:
                results.append({"handle": observation.handle, "status": "notAttempted"})
                continue
            results.append({"status": "applied", **_resolve_one(ctx, req, observation, run_id)})
    finally:
        for form in held:
            _rows.release(ctx.tenant_id, req.entity_type_id, form, owner=owner)
    logger.info(
        "Resolved people",
        extra={
            "asset_id": req.asset_id,
            "observations": len(req.observations),
            "outcomes": [r.get("outcome") or r["status"] for r in results],
        },
    )
    return {"assetId": req.asset_id, "results": results}


def _acquire(tenant_id: str, entity_type_id: str, form: str, owner: str, started: float) -> bool:
    while True:
        if _rows.acquire(tenant_id, entity_type_id, form, owner=owner, seconds=_LEASE_SECONDS):
            return True
        if _clock() - started > _LEASE_WAIT_SECONDS:
            return False
        _sleep(random.uniform(_POLL_MIN_SECONDS, _POLL_MAX_SECONDS))  # noqa: S311


def _live(tenant_id: str, entity_id: str, entity_type_id: str) -> dict[str, Any] | None:
    """The live person *entity_id* resolves to (following merges), or ``None``."""
    survivor = _entities.resolve_survivor(tenant_id, entity_id) or entity_id
    core = _entities.get(tenant_id, survivor, with_metadata=False)
    if not core or core.get("status") not in (None, "active"):
        return None
    if str(core.get("entity_type_id") or "") != entity_type_id:
        return None
    if str(core.get("lifecycle_state") or "") not in _LIVE_LIFECYCLE:
        return None
    return core


def _result(observation, entity_id: str, outcome: str, rule: str, **extra) -> dict[str, Any]:
    return {
        "handle": observation.handle,
        "entityId": entity_id,
        "outcome": outcome,
        "rule": rule,
        "resolved": outcome == "matched",
        **{k: v for k, v in extra.items() if v},
    }


def _resolve_one(ctx, req: ResolvePeopleRequest, observation, run_id: str | None):
    tenant, etype, asset = ctx.tenant_id, req.entity_type_id, req.asset_id
    names = [observation.name, *observation.aliases]
    identity_keys = encyclopedia_keys(observation.web_sources, names)
    obs_row = {
        "asset_id": asset,
        "handle": observation.handle,
        "name": observation.name,
        "aliases": observation.aliases,
        "affiliation": observation.affiliation,
        "role": observation.role,
        "identity_keys": identity_keys,
        "start_time": observation.start_time,
        "end_time": observation.end_time,
        "run_id": run_id or "",
    }

    # Rule 1: resolved before.
    seen = _rows.get_observation(tenant, asset, etype, observation.handle)
    if seen and seen.get("entity_id"):
        person = _live(tenant, str(seen["entity_id"]), etype)
        if person is not None:
            pid = str(person["entity_id"])
            from_id = str(seen["entity_id"]) if pid != seen["entity_id"] else ""
            return _result(observation, pid, "matched", "observation", resolvedFrom=from_id)

    # Rule 2: exclusive evidence.
    for evidence in observation.evidence:
        try:
            pointer = validate_pointer(evidence.modality, evidence.pointer)
        except EvidencePointerError as exc:
            raise BadRequestError(f"observation {observation.handle!r}: {exc}") from exc
        key = canonical_evidence_key(evidence.modality, pointer)
        holder = _identity.get_evidence_holder(tenant, evidence.modality, key)
        person = _live(tenant, str(holder.get("entity_id") or ""), etype) if holder else None
        if person is not None:
            decision = {"outcome": "matched", "rule": "evidence"}
            _rows.record(
                tenant, etype, entity_id=person["entity_id"], observation=obs_row, decision=decision
            )
            return _result(observation, str(person["entity_id"]), "matched", "evidence")

    # Rule 2b: an encyclopedia item another person holds.
    for key in sorted(identity_keys):
        pointer = knowledge_base_pointer(key)
        if pointer is None:
            continue
        holder = _identity.get_evidence_holder(
            tenant, "knowledge_base", canonical_evidence_key("knowledge_base", pointer)
        )
        person = _live(tenant, str(holder.get("entity_id") or ""), etype) if holder else None
        if person is not None:
            pid = str(person["entity_id"])
            decision = {"outcome": "matched", "rule": "knowledge_base"}
            _rows.record(tenant, etype, entity_id=pid, observation=obs_row, decision=decision)
            _attach_knowledge(ctx, pid, identity_keys, asset, run_id)
            return _result(observation, pid, "matched", "knowledge_base")

    # Rule 3: candidates.
    candidates = _candidates(tenant, etype, observation)
    excluded: set[str] = set()
    for c in candidates:
        if asset in c.asset_ids:
            excluded |= _rows.excluded_with(tenant, c.entity_id)
    observed = Observation(
        asset_id=asset,
        handle=observation.handle,
        name=observation.name,
        aliases=tuple(observation.aliases),
        affiliation=observation.affiliation,
        identity_keys=frozenset(identity_keys),
        external_ids=frozenset((k, v) for k, v in observation.external_ids.items() if v),
    )
    decision = decide(observed, candidates, excluded_pairs=excluded)
    record = {
        "outcome": decision.outcome,
        "rule": decision.rule,
        "candidates": list(decision.review_with or decision.duplicates),
    }
    if decision.entity_id:
        _rows.record(
            tenant, etype, entity_id=decision.entity_id, observation=obs_row, decision=record
        )
        if decision.duplicates:
            _rows.add_duplicate_candidates(
                tenant, decision.entity_id, list(decision.duplicates), reason=decision.rule
            )
        _attach_knowledge(ctx, decision.entity_id, identity_keys, asset, run_id)
        return _result(
            observation,
            decision.entity_id,
            "matched",
            decision.rule,
            candidateIds=list(decision.duplicates),
        )

    metadata = {
        **observation.metadata,
        "sortName": observation.metadata.get("sortName") or observation.name,
    }
    if observation.affiliation:
        metadata["affiliation"] = observation.affiliation
    if observation.web_sources:
        metadata.setdefault("webSources", observation.web_sources)
    mint = CreateEntityRequest.model_validate(
        {
            "entityTypeId": etype,
            "name": observation.name,
            "aliases": [a for a in observation.aliases if a and a != observation.name],
            "externalIds": observation.external_ids,
            "metadata": {k: v for k, v in metadata.items() if v not in (None, "", [])},
            "mintKey": f"identity:v2:{etype}:obs:{asset}:{observation.handle}"[:512],
            **({"producedBy": req.run.model_dump(by_alias=True)} if req.run else {}),
        }
    )
    item, _status = mint_entity(ctx, mint)
    entity_id = str(item["entity_id"])
    _rows.record(tenant, etype, entity_id=entity_id, observation=obs_row, decision=record)
    if decision.review_with:
        _rows.add_duplicate_candidates(
            tenant, entity_id, list(decision.review_with), reason="affiliation_conflict"
        )
    _attach_knowledge(ctx, entity_id, identity_keys, asset, run_id)
    return _result(
        observation,
        entity_id,
        decision.outcome,
        decision.rule,
        candidateIds=list(decision.review_with),
    )


def _attach_knowledge(ctx, entity_id: str, keys: set[str], asset_id: str, run_id) -> None:
    """Bind each encyclopedia item to *entity_id*; one already held elsewhere is not moved.

    A key another person holds means two people carry one item: both are recorded as
    duplicate candidates, which is how two earlier duplicates surface for review.
    """
    for key in sorted(keys):
        pointer = knowledge_base_pointer(key)
        if pointer is None:
            continue
        try:
            _identity.attach_evidence(
                ctx.tenant_id,
                entity_id,
                modality="knowledge_base",
                evidence_key=canonical_evidence_key("knowledge_base", pointer),
                pointer=pointer,
                source_asset_id=asset_id,
                attached_by={"principal": ctx.user_id or "", "source_service": "person-resolution"},
                authorized_by={"policy_ref": _POLICY_REF, **({"run_id": run_id} if run_id else {})},
                ctx=activity_context(ctx),
            )
        except EvidenceConflictError as exc:
            _rows.add_duplicate_candidates(
                ctx.tenant_id, entity_id, [exc.holder_entity_id], reason="knowledge_base"
            )


def _candidates(tenant: str, etype: str, observation) -> list[Candidate]:
    forms = name_forms(observation.name, observation.aliases)
    ids: set[str] = set()
    for form in forms:
        ids |= _rows.indexed_people(tenant, etype, form)
    ids |= _legacy(tenant, etype, observation, forms)
    out: dict[str, Candidate] = {}
    for entity_id in sorted(ids):
        person = _live(tenant, entity_id, etype)
        if person is None or person["entity_id"] in out:
            continue
        pid = str(person["entity_id"])
        profile = _rows.profile(tenant, pid)
        out[pid] = Candidate(
            entity_id=pid,
            affiliations=tuple(profile["affiliations"]),
            identity_keys=frozenset(profile["identity_keys"]),
            asset_ids=frozenset(profile["asset_ids"]),
            observation_count=int(profile["observation_count"]),
            created_at=str(person.get("created_at") or ""),
            external_ids=frozenset(
                (str(k), str(v)) for k, v in (person.get("external_ids") or {}).items() if v
            ),
        )
    return list(out.values())


def _legacy(tenant: str, etype: str, observation, forms: list[str]) -> set[str]:
    """People from before the name index: found by search, indexed on the way."""
    ext = {str(v) for v in observation.external_ids.values() if v}
    queries = list(dict.fromkeys([*sorted(ext), observation.name, *observation.aliases]))
    hits: list[dict[str, Any]] = []
    try:
        for query in queries:
            hits += search_entities(
                tenant, query=query, entity_type=etype, limit=_LEGACY_SEARCH_LIMIT
            )
    except SearchUnavailableError:
        logger.warning("Resolve: search unavailable; only the name index is consulted")
    wanted = set(forms)
    found: set[str] = set()
    for hit in hits:
        entity_id = str(hit.get("entity_id") or "")
        names = [str(hit.get("name") or ""), *(hit.get("aliases") or [])]
        hit_forms = {normalise_name(n) for n in names} - {""}
        hit_ext = {str(v) for v in (hit.get("external_ids") or {}).values()}
        if not entity_id or not (hit_forms & wanted or hit_ext & ext):
            continue
        if entity_id in found:
            continue
        if any(_rows.has_name_rows(tenant, etype, entity_id, f) for f in hit_forms & wanted):
            found.add(entity_id)
            continue
        core = _entities.get(tenant, entity_id)
        if core and core.get("entity_type_id") == etype:
            hit_metadata = hit.get("metadata") if isinstance(hit.get("metadata"), dict) else {}
            merged = {**(hit_metadata or {}), **(core.get("metadata") or {})}
            _rows.backfill(
                tenant,
                etype,
                {**core, "metadata": merged},
                linked_assets=_linked_assets(tenant, entity_id),
            )
            found.add(entity_id)
    return found


def _linked_assets(tenant: str, entity_id: str) -> set[str]:
    """Assets holding a link to the person (a mention, a participation)."""
    return {
        str(row.get("source_id"))
        for row in _entities.list_relationships(tenant, entity_id)
        if row.get("source_type") == "asset"
        and row.get("target_id") == entity_id
        and row.get("source_id")
    }


@app.get("/entities/<entity_id>/observations")
@tracer.capture_method
def list_observations(entity_id: str):
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    try:
        limit = max(1, min(int(params.get("pageSize") or 50), 200))
    except ValueError as exc:
        raise BadRequestError("pageSize must be a number") from exc
    start = None
    cursor = params.get("cursor")
    if cursor:
        start = {"PK": f"TENANT#{ctx.tenant_id}#ENTITY#{entity_id}", "SK": cursor}
    items, last = _rows.observations_of(ctx.tenant_id, entity_id, limit=limit, start=start)
    keep = (
        "asset_id",
        "handle",
        "name",
        "affiliation",
        "start_time",
        "end_time",
        "rule",
        "recorded_at",
    )
    return json_response(
        {
            "items": [
                {_camel(k): item.get(k) for k in keep if item.get(k) not in (None, "")}
                for item in items
            ],
            "pagination": {"nextCursor": last["SK"] if last else None},
        }
    )


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(p.title() for p in rest)
