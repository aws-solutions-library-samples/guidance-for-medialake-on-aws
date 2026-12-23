"""``POST /entities/faces/resolve`` — search, else mint and enroll, as one serialized step.

**The race this closes.** ``face-suggest`` searches every index for a cluster's face
near the START of a person-identity run; ``face-resolve`` mints the unmatched ones
minutes later. Two runs over two different assets that both contain someone the tenant
has never seen therefore both search, both miss — neither has enrolled them yet — and
both mint: one person, two identities. Nothing downstream catches it, because the name
based duplicate check sees two unique "Unknown person (…)" placeholders.

So the unattended mint path comes here instead of ``POST /entities`` +
``POST /entities/{id}/faces``. Under the tenant's face-mint lease this route:

0. checks the crop (``DetectFaces``: exactly one face, or no ambiguous second one) and
   answers 422 ``FACE_CROP_UNUSABLE`` with nothing written when it is not — the caller
   tries its next crop. Minting here with an unusable crop would leave an identity no
   later search can find, which is the duplicate this route exists to prevent;
1. searches EVERY active, searchable index for the crop (the same fan-out
   ``POST /entities/identify`` does), at the caller's acceptance similarity;
2. on a match that is a live identity with no match exclusion → answers
   ``reused`` and writes nothing;
3. otherwise mints (``mintKey`` — a retry converges) and enrolls the crop, through the
   same code ``POST /entities`` and ``POST /entities/{id}/faces`` run.

The second run to arrive waits for the first to release, and its search then finds the
face the first just enrolled. The lease is per TENANT, not per index, because the
search is tenant-wide: two pipelines enrolling into different indexes can race too.

**What the lease costs.** Only mints take it — a cluster ``face-suggest`` already
matched never comes here — and one critical section is a search plus, on a miss, one
put and one ``IndexFaces`` (~1-2 s). A caller that cannot get the lease within
:data:`_LEASE_WAIT_SECONDS` gets 503 ``[FACE_MINT_BUSY]`` and retries; nothing was
written.

Service principals only: this is the unattended pipeline path. A person naming an
identity goes through a review and the ordinary routes.

"""

from __future__ import annotations

import os
import random
import time
import uuid
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.face_settings import FACES_PERSISTENT
from handler import app, logger, tracer
from infra.rekognition import NoFaceInCropError, TooManyFacesInCropError
from routes import faces as face_routes
from routes import identify as identify_routes
from routes.create_entity import mint_entity
from routes.face_settings import require_face_mode

from models import ResolveFaceRequest, ResolveFaceResponse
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
)


class FaceMintBusyError(MediaLakeError):
    """503: the tenant's face-mint lease could not be taken (or held) in time.

    Nothing was written, so the caller simply retries. Its own error code rather than a
    generic 409/429, so a caller can retry THIS and nothing else.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="FACE_MINT_BUSY", status_code=503)


#: How long a holder may keep the lease before anyone may take it over. Well above one
#: critical section (a search, a put, an ``IndexFaces``), well below the API Lambda's
#: 35 s timeout — and :data:`_SECTION_BUDGET_SECONDS` stops a slow holder from minting
#: after its lease could already have been taken.
_LEASE_SECONDS = 20.0

#: A holder that has spent this long before the mint step releases and answers 503
#: instead of minting: past it, the lease may expire mid-mint and a second caller could
#: enter the section — exactly the double mint the lease exists to prevent.
_SECTION_BUDGET_SECONDS = 10.0

#: How long a caller waits for the lease before answering 503. With the section budget
#: this keeps the request inside API Gateway's 29 s integration ceiling.
_LEASE_WAIT_SECONDS = 15.0

#: Poll spacing while waiting, jittered so waiters do not retry in lockstep.
_POLL_MIN_SECONDS = 0.1
_POLL_MAX_SECONDS = 0.4

#: Candidates asked of each index. The best live, unconstrained one is used, so a few
#: are needed in case the top match is merged away or under a match exclusion.
_MAX_CANDIDATES = 5

#: Module attributes so a test can drive time without sleeping.
_clock = time.monotonic
_wall = time.time
_sleep = time.sleep


@app.post("/entities/faces/resolve")
@tracer.capture_method
def resolve_face():
    """Reuse the identity this face already belongs to, or mint and enroll a new one."""
    face_routes._require_enrollment_enabled()
    ctx = get_current_context()
    req = parse_request_body(app, ResolveFaceRequest)
    _require_unattended_caller(ctx, req)
    # The tenant face switch (person-faces): a 409 the face nodes read as a skip.
    require_face_mode(ctx, FACES_PERSISTENT)
    return json_response(resolve(ctx, req))


def resolve(ctx: Any, req: ResolveFaceRequest) -> ResolveFaceResponse:
    """The serialized search-else-mint itself, free of the HTTP adapter.

    Separate so the concurrency it exists for can be exercised directly: the route
    resolver keeps per-request state on a module-level ``app``, which a Lambda never
    shares between two requests but a threaded test would.
    """
    owner = uuid.uuid4().hex
    started = _acquire_lease(ctx.tenant_id, owner)
    try:
        # The crop first. An unusable crop is useless as a probe (the search acts on the
        # largest face, which may be the bystander) AND as the enrollment, so answering
        # 422 before the mint keeps "search, mint and enroll" all-or-nothing: minting an
        # identity with no vector here is how the next run's search misses this person
        # and a duplicate follows. The caller retries with its next crop.
        _check_crop(req.crop_key)
        match = _live_match(ctx.tenant_id, req)
        if match is not None:
            logger.info(
                "Face resolved to an existing identity under the mint lease",
                extra={
                    "entity_id": match["entity_id"],
                    "similarity": match["similarity"],
                    "tenant_id": ctx.tenant_id,
                },
            )
            return ResolveFaceResponse(
                entity_id=match["entity_id"],
                action="reused",
                similarity=match["similarity"],
                matched_face_id=match["face_id"],
                collection_id=match["collection_id"],
            )

        if _clock() - started > _SECTION_BUDGET_SECONDS:
            # Too slow to mint safely: the lease may expire before this finishes.
            raise FaceMintBusyError(
                "the face search took too long to mint safely under the lease; nothing "
                "was written — retry [FACE_MINT_BUSY]"
            )

        # follow_merges=False keeps face enrollment on the minted id, as before the
        # survivor redirect existed; moving it to the survivor is a separate decision.
        item, _status = mint_entity(ctx, req.mint, follow_merges=False, require_governed_type=True)
        entity_id = str(item["entity_id"])
        face_id = ""
        attach_error = ""
        attach_error_code = ""
        try:
            row = face_routes.index_and_record(ctx, entity_id, item, req)
            face_id = str(row.get("rekognition_face_id") or "")
        except UnprocessableEntityError as exc:
            # The crop passed the check above, so this is the post-index backstop, an
            # unusable index target, or a home-index mismatch. The mint itself is sound
            # and is reported, with the reason's CODE so the caller can tell "try another
            # crop" from "no crop will help".
            attach_error = str(exc)
            attach_error_code = str(getattr(exc, "error_code", "") or "")
            logger.warning(
                "Minted an identity whose crop could not be enrolled",
                extra={
                    "entity_id": entity_id,
                    "reason": attach_error,
                    "error_code": attach_error_code,
                },
            )

        logger.info(
            "Minted an identity under the face-mint lease",
            extra={
                "entity_id": entity_id,
                "face_id": face_id,
                "converged": _status == 200,
                "tenant_id": ctx.tenant_id,
            },
        )
        return ResolveFaceResponse(
            entity_id=entity_id,
            action="minted",
            face_id=face_id,
            face_attached=bool(face_id),
            attach_error=attach_error,
            attach_error_code=attach_error_code,
        )
    finally:
        face_routes._identity.release_face_mint_lease(ctx.tenant_id, owner=owner)


def _check_crop(crop_key: str) -> None:
    """Refuse an unusable crop — no face, or two — with nothing written."""
    try:
        face_routes._rekognition.check_crop(bucket=face_routes._derived_bucket(), key=crop_key)
    except (NoFaceInCropError, TooManyFacesInCropError) as exc:
        raise face_routes.CropUnusableError(str(exc)) from exc


def _require_unattended_caller(ctx: Any, req: ResolveFaceRequest) -> None:
    """The unattended pipeline path, and only that.

    * a SERVICE principal — a person names identities through a review;
    * a ``policyRef`` authorization, in a deployment that permits unattended
      identities — the same posture ``promote``/``verify`` enforce;
    * ``entities:create`` as well as the edge's ``entities.faces:attach``, because this
      route mints — defense in depth behind a single-capability edge mapping;
    * a ``mintKey`` — without one a retried chunk would mint a second identity.
    """
    if getattr(ctx, "principal_type", "user") != "service":
        raise ForbiddenError(
            "face resolution is the unattended pipeline path and accepts service "
            "principals only; name a person through a review instead"
        )
    if not req.authorization.policy_ref:
        raise ForbiddenError("face resolution requires a policyRef + runId authorization")
    if not feature_enabled(ENV_FACES_UNATTENDED_IDENTITIES):
        raise ForbiddenError(
            f"a mint authorized by policyRef '{req.authorization.policy_ref}' is refused: "
            "this deployment sets faces.unattended_identities=false"
        )
    if not ctx.has_permission("entities:create"):
        raise ForbiddenError("entities:create is required to mint an identity")
    if not req.mint.mint_key:
        raise BadRequestError(
            "mint.mintKey is required: a retried resolve must converge on the identity "
            "its first attempt minted"
        )


def _acquire_lease(tenant_id: str, owner: str) -> float:
    """Wait for the tenant's face-mint lease; returns the monotonic time it was taken."""
    deadline = _clock() + _LEASE_WAIT_SECONDS
    while True:
        if face_routes._identity.acquire_face_mint_lease(
            tenant_id, owner=owner, now_epoch=_wall(), lease_seconds=_LEASE_SECONDS
        ):
            return _clock()
        if _clock() >= deadline:
            raise FaceMintBusyError(
                "another mint for this tenant is in progress; nothing was written — "
                "retry [FACE_MINT_BUSY]"
            )
        _sleep(random.uniform(_POLL_MIN_SECONDS, _POLL_MAX_SECONDS))  # noqa: S311 - jitter


def _live_match(tenant_id: str, req: ResolveFaceRequest) -> dict[str, Any] | None:
    """The best identity this crop already IS, or ``None``.

    Tenant-wide, like ``identify``: a person is enrolled in exactly one index and the
    caller does not know which. A candidate counts only if it resolves to a live
    identity (merge chains followed), its vector is still registered to an active face
    row (D-5), and no live match exclusion pairs it with an identity another cluster of
    this run resolved to (``coResolvedEntityIds``, D-4) — the same pairwise rule
    ``face-suggest`` 1.2.0 applies, so a human's "keep these distinct" is honoured
    without hiding a person from every run.
    """
    searchable = [
        row
        for row in face_routes._identity.list_collections(tenant_id)
        if str(row.get("status") or "") == "active" and bool(row.get("searchable", True))
    ]
    if not searchable:
        return None
    bucket = os.environ.get(identify_routes._DERIVED_BUCKET_ENV) or ""
    if not bucket:
        raise ValueError("DERIVED_BUCKET is not configured")

    matches = _search_probe(
        [str(row["collection_id"]) for row in searchable],
        bucket=bucket,
        key=req.crop_key,
        min_similarity=req.accept_similarity,
    )
    # D-5: a vector stays in the collection until the sweeper deletes it, so one whose
    # face row was removed (its pointer is gone) is not a match. The same filter
    # ``identify`` applies; without it a removed face could be reused here.
    registered = face_routes._identity.registered_faces(
        tenant_id,
        [(str(m.get("collection_id") or ""), str(m.get("face_id") or "")) for m in matches],
    )
    matches = [
        m
        for m in matches
        if (str(m.get("collection_id") or ""), str(m.get("face_id") or "")) in registered
    ]

    # Best match per raw entity, then each resolved ONCE to its merge survivor — the
    # same shape as identify's ranking, but keeping the survivor's ITEM so a deleted
    # or merged-away identity is refused here rather than handed back.
    best: dict[str, dict[str, Any]] = {}
    for match in matches:
        raw_id = str(match.get("entity_id") or "")
        if raw_id and float(match.get("similarity") or 0.0) > float(
            (best.get(raw_id) or {}).get("similarity") or -1.0
        ):
            best[raw_id] = match
    live: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for match in sorted(best.values(), key=lambda m: -float(m.get("similarity") or 0.0)):
        survivor_id, item = identify_routes._resolve_survivor(tenant_id, str(match["entity_id"]))
        if survivor_id in seen or not _is_live(item):
            continue
        seen.add(survivor_id)
        live.append((survivor_id, match))
    if not live:
        return None

    # D-4: a candidate is constrained only when a live exclusion pairs it with an
    # identity another cluster of THIS run resolved to. Up to now every candidate with
    # any exclusion was skipped, so anyone with a keep-distinct decision against anyone
    # was never reused and the run minted a duplicate of them.
    co_resolved = {str(i) for i in req.co_resolved_entity_ids if i}
    constrained: set[str] = set()
    if co_resolved:
        for row in face_routes._identity.list_match_exclusions(
            tenant_id, [entity_id for entity_id, _ in live]
        ):
            a = str(row.get("entity_id") or "")
            b = str(row.get("other_entity_id") or "")
            if b in co_resolved:
                constrained.add(a)
            if a in co_resolved:
                constrained.add(b)
    for entity_id, match in live:
        if entity_id not in constrained:
            return {
                "entity_id": entity_id,
                "similarity": float(match.get("similarity") or 0.0),
                "face_id": str(match.get("face_id") or ""),
                "collection_id": str(match.get("collection_id") or ""),
            }
    return None


def _search_probe(
    collection_ids: list[str], *, bucket: str, key: str, min_similarity: float
) -> list[dict[str, Any]]:
    """The identify fan-out; its "no face in the probe" 422 is the crop's fault."""
    try:
        return identify_routes._search_all(
            collection_ids,
            bucket=bucket,
            key=key,
            max_candidates=_MAX_CANDIDATES,
            min_similarity=min_similarity,
        )
    except UnprocessableEntityError as exc:
        raise face_routes.CropUnusableError(str(exc)) from exc


def _is_live(item: dict[str, Any] | None) -> bool:
    """An identity a face may resolve to: present, not deleted, not merged away."""
    if item is None or str(item.get("status") or "") == "deleted":
        return False
    return str(item.get("lifecycle_state") or "") != "merged"
