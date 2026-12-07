"""Identify — who is this, by evidence (person-evidence-bindings, face half).

``POST /entities/identify``   rank the identities a probe may be

The reverse of the attach paths: instead of binding evidence to a known identity,
the caller holds evidence and asks who it belongs to. One modality is live:

* **``face``** — ``SearchFacesByImage`` against EVERY active, searchable index the
  tenant owns, resolved to entity ids through the
  ``ExternalImageId`` every attached face carries. This needs no vector
  query path — Rekognition IS the retrieval index for faces — which is why the
  face half ships while the rest stays blocked. Since ``face-suggest`` 1.1.0
  this is also HOW the pipeline searches: the node calls this route instead of
  Rekognition, so no pipeline role holds ``SearchFacesByImage`` on any tenant
  collection and tenant isolation is a property of this service's registry read.
* **``voice``** — refused by name. Voice identification needs both the
  native-diarization branch's embeddings and the platform vector query path, which
  does not exist yet. Refusing is honest; a route that
  answered from pairwise cosine over everything would melt at tenant scale.
* **``celebrity``** — redirected. A celebrity id is already exact; the caller wants
  ``GET /entities/by-evidence``, and running a similarity search to answer an
  exact-key question would be a slower way to be less sure.

**This route identifies; it never names.** Candidates are ranked with their
similarity and it is the caller's policy — a review, an auto-accept threshold,
a human eye — what to do with them. No write happens here, which is also why the
route never provisions: an empty registry answers "nobody is enrolled" rather
than creating a collection as a side effect of a question.

"""

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.face_settings import FACES_PERSISTENT
from handler import app, logger, tracer
from infra.identity_repository import IdentityRepository
from infra.rekognition import (
    NoFaceInCropError,
    RekognitionClient,
    TooManyFacesInCropError,
)
from infra.repositories import EntityRepository
from routes.face_settings import require_face_mode
from routes.faces import CropUnusableError

from models import IdentifyCandidate, IdentifyRequest, IdentifyResponse
from shared_utilities import (
    ENV_FACES_ENABLED,
    feature_enabled,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.entity_redirects import follow_redirects
from shared_utilities.exceptions import UnprocessableEntityError

_entities = EntityRepository()
_identity = IdentityRepository()
_rekognition = RekognitionClient()

_DERIVED_BUCKET_ENV = "DERIVED_BUCKET"


@app.post("/entities/identify")
@tracer.capture_method
def identify_entity():
    """Rank the identities a probe may be. Read-only; the caller decides."""
    if not feature_enabled(ENV_FACES_ENABLED):
        raise NotFoundError(
            "identification is not available in this deployment: faces.enabled is "
            "off, so no face surface exists to search"
        )
    ctx = get_current_context()
    req = parse_request_body(app, IdentifyRequest)

    if req.modality == "voice":
        # Person-faces voices are recognised by the tenant voice registry (decision), not by a probe search here. Who an hour speaker is answers from
        # GET /entities/voices/labels; a pipeline resolves and binds voices through
        # POST /entities/voices/resolve and /bind.
        raise BadRequestError(
            "voice identification is not done by probe: voices are recognised by the "
            "tenant voice registry. Read who a speaker is with GET "
            "/entities/voices/labels?assetId=…, and resolve or bind voices through "
            "POST /entities/voices/resolve and /entities/voices/bind. Nothing was "
            "searched. [IDENTIFY_VOICE_GATED]"
        )
    if req.modality == "celebrity":
        raise BadRequestError(
            "a celebrity id is already exact — resolve it with "
            "GET /entities/by-evidence?modality=celebrity&provider=…&celebrity_id=…; "
            "identification is for probes that need a similarity search"
        )
    if req.modality != "face":
        raise BadRequestError(
            f"unknown identify modality {req.modality!r}; this route accepts 'face'"
        )
    if not req.probe_key:
        raise BadRequestError("'probeKey' is required for face identification")
    # The tenant face switch (person-faces): recognition needs `persistent`. After the
    # deployment-flag and request checks, which keep their 404/400 answers.
    require_face_mode(ctx, FACES_PERSISTENT)

    # Registry read, never provisioning: a question must not create a collection.
    # EVERY active, searchable index the tenant owns — a
    # person is enrolled in exactly one of them and the caller does not know which.
    searchable = [
        row
        for row in _identity.list_collections(ctx.tenant_id)
        if str(row.get("status") or "") == "active" and bool(row.get("searchable", True))
    ]
    if not searchable:
        return json_response(
            IdentifyResponse(modality="face", candidates=[], collection_exists=False)
        )

    bucket = os.environ.get(_DERIVED_BUCKET_ENV) or ""
    if not bucket:
        raise ValueError("DERIVED_BUCKET is not configured")

    if req.single_face_probe:
        # The same DetectFaces check enrollment runs. Without it the search acts on the
        # largest face, and an unattended caller that accepts the answer resolves the
        # cluster to whoever that happened to be.
        try:
            _rekognition.check_crop(bucket=bucket, key=req.probe_key)
        except (NoFaceInCropError, TooManyFacesInCropError) as exc:
            raise CropUnusableError(str(exc)) from exc

    matches = _search_all(
        [str(row["collection_id"]) for row in searchable],
        bucket=bucket,
        key=req.probe_key,
        max_candidates=req.max_candidates,
        min_similarity=req.min_similarity,
    )

    # A vector stays in the collection until the sweeper deletes it; one whose face
    # row was deactivated (its pointer is gone) is not a match.
    live = _identity.registered_faces(
        ctx.tenant_id,
        [(str(m.get("collection_id") or ""), str(m.get("face_id") or "")) for m in matches],
    )
    matches = [
        m
        for m in matches
        if (str(m.get("collection_id") or ""), str(m.get("face_id") or "")) in live
    ]
    candidates = _rank_and_resolve(ctx.tenant_id, matches, limit=req.max_candidates)

    logger.info(
        "Identified candidates for a face probe",
        extra={
            "candidate_count": len(candidates),
            "collections_searched": len(searchable),
            "tenant_id": ctx.tenant_id,
        },
    )
    return json_response(
        IdentifyResponse(
            modality="face",
            candidates=candidates,
            collection_exists=True,
            searched_collections=[str(row["collection_id"]) for row in searchable],
        )
    )


def _search_all(
    collection_ids: list[str],
    *,
    bucket: str,
    key: str,
    max_candidates: int,
    min_similarity: float,
) -> list[dict[str, Any]]:
    """One ``SearchFacesByImage`` per index, concurrently.

    Concurrent because this route runs on the API profile under the gateway's 29 s
    ceiling and a tenant may hold up to eleven indexes; sequential would not fit.
    ``NoFaceInCropError`` is raised from the first search that reports it — it is a
    property of the PROBE, so every index would say the same thing.
    """
    if len(collection_ids) == 1:
        return _one_search(collection_ids[0], bucket, key, max_candidates, min_similarity)
    merged: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(len(collection_ids), 11)) as pool:
        futures = [
            pool.submit(_one_search, cid, bucket, key, max_candidates, min_similarity)
            for cid in collection_ids
        ]
        for future in futures:
            merged.extend(future.result())
    return merged


def _one_search(
    collection_id: str, bucket: str, key: str, max_candidates: int, min_similarity: float
) -> list[dict[str, Any]]:
    try:
        return _rekognition.search_face(
            collection_id,
            bucket=bucket,
            key=key,
            max_candidates=max_candidates,
            min_similarity=min_similarity,
        )
    except NoFaceInCropError as exc:
        raise UnprocessableEntityError(str(exc)) from exc


def _rank_and_resolve(
    tenant_id: str, matches: list[dict[str, Any]], *, limit: int
) -> list[IdentifyCandidate]:
    """Merge by entity keeping the best similarity, resolve merge chains ONCE each.

    Every index in a tenant shares one face model version (enforced at index
    creation), so similarities from different indexes are comparable and one sort
    is honest. Merge chains are resolved per distinct surviving entity, not per raw
    match: with up to 20 matches × 11 indexes the old per-match ``_entities.get``
    loop, not Rekognition, would have been the latency problem.
    """
    best_by_entity: dict[str, dict[str, Any]] = {}
    for match in matches:
        entity_id = str(match.get("entity_id") or "")
        if not entity_id:
            continue
        current = best_by_entity.get(entity_id)
        if current is None or float(match.get("similarity") or 0.0) > float(
            current.get("similarity") or 0.0
        ):
            best_by_entity[entity_id] = match

    ranked = sorted(best_by_entity.values(), key=lambda m: -float(m.get("similarity") or 0.0))

    # Resolve each raw id to its survivor once; two raw ids may collapse onto one
    # survivor, in which case the better similarity wins and the list shrinks.
    resolved_cache: dict[str, tuple[str, dict[str, Any] | None]] = {}
    by_survivor: dict[str, IdentifyCandidate] = {}
    for match in ranked:
        raw_id = str(match["entity_id"])
        if raw_id not in resolved_cache:
            resolved_cache[raw_id] = _resolve_survivor(tenant_id, raw_id)
        survivor_id, item = resolved_cache[raw_id]
        if survivor_id in by_survivor:
            continue  # ranked is sorted, so the first hit is the best
        by_survivor[survivor_id] = IdentifyCandidate(
            entity_id=survivor_id,
            name=str((item or {}).get("name") or ""),
            similarity=float(match.get("similarity") or 0.0),
            face_id=str(match.get("face_id") or ""),
            lifecycle_state=str((item or {}).get("lifecycle_state") or ""),
            collection_id=str(match.get("collection_id") or ""),
            face_model_version=str(match.get("face_model_version") or ""),
        )
        if len(by_survivor) >= limit:
            break
    return list(by_survivor.values())


def _resolve_survivor(tenant_id: str, entity_id: str) -> tuple[str, dict[str, Any] | None]:
    """Follow a merge chain to the SURVIVING identity.

    The canonical-id promise is that any id ever handed out resolves to
    something truthful — and a face indexed under an identity later merged away
    still matches. Returning the merged id would hand the caller an identity
    default browse excludes, so the chain is followed here, the same way
    ``?resolve=true`` does on the read path. The similarity is the FACE's and
    rides along unchanged; the merge does not make the match any more or less
    alike.
    """
    rows: dict[str, dict[str, Any] | None] = {}

    def row(candidate: str) -> dict[str, Any] | None:
        if candidate not in rows:
            rows[candidate] = _entities.get(tenant_id, candidate)
        return rows[candidate]

    def merged_into(candidate: str) -> str:
        item = row(candidate)
        if item is None or str(item.get("lifecycle_state") or "") != "merged":
            return ""
        return str(item.get("merged_into") or "")

    survivor_id = follow_redirects(entity_id, merged_into)
    return survivor_id, row(survivor_id)
