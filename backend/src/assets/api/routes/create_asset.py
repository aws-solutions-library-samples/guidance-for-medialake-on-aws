"""POST /assets — the one registration entrypoint (deterministic decision rule).

Every intake adapter (connector / upload / portal / import) funnels through this
endpoint. The Asset Service resolves identity by the strongly-consistent base-table
LOCPTR pointer + content hash (GSI1 HASH#) + producer object tags and derives
the outcome server-side: new_asset / no_op / new_version / reconcile / derivative. A
new mint is a single all-or-nothing TransactWriteItems that conditionally Puts the
LOCPTR; a concurrent same-uri mint is resolved by a bounded re-read. Grouping is
advisory (a recorded groupKey hint) — it never withholds or auto-merges. The only
request-level discriminator is the connector's ``dedupStrategy`` (applied ONLY on a
content-hash match).
"""

import json
import os
import time
from dataclasses import replace

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.caller_connector import (
    caller_connector_id,
    caller_connector_type,
    is_connector_worker_of,
    is_live_source_node,
    live_source_node_connector,
)
from domain.derivation import (
    DERIVATION_CONFLICT,
    Derivation,
    DerivationInvalid,
    default_title,
    derivation_from,
)
from domain.events import (
    AssetAdopted,
    AssetCreated,
    AssetPermanentlyDeleted,
    AssetRelationshipAdded,
    AssetSourceRenditionsChanged,
    ComponentLocationAdded,
    DuplicateReviewRequired,
    EffectiveStorageClassChanged,
    RepresentationRegistered,
    RepresentationSuperseded,
    RepresentationVersionPruned,
)
from domain.link_service import LinkNotAllowed, LinkRefused, link_as_version
from domain.models import RelationshipType
from domain.provenance_declarations import (
    consume_declaration,
    declared_intent,
    registration_stamp,
)
from domain.purposes import DEFAULT_ATTACHED_PURPOSES
from domain.register_request import RegisterAssetRequest
from domain.registration import (
    Decision,
    location_version_fields,
    registration_decision,
    resolve_dedup_strategy,
    select_canonical,
)
from domain.registration_service import (
    asset_request_to_representation,
    derived_source_rendition_tree,
    parse_derived_from,
    record_imported_history,
    register_new_asset,
)
from domain.relationship_service import new_relationship
from domain.representation_request import location_fields
from domain.representation_service import register_representation
from domain.source_facts import CORE_KEY as SOURCE_FACTS_KEY
from domain.source_facts import REVISION_KEY as SOURCE_FACTS_REV_KEY
from domain.source_facts import merge_registered, registered_source_facts
from domain.source_location import (
    SOURCE_ADOPT,
    SOURCE_TAKEN,
    SOURCE_TRASHED,
    SourceLocationInvalid,
    in_trash,
    is_source_location,
    parse_any_source_uri,
    parse_source_uri,
    source_registration,
)
from domain.source_renditions import declares_rendition, rendition_representation_id
from domain.storage_roots import intake_refusal, resolve_location
from domain.storage_service import recompute_effective_storage
from domain.versions import (
    attach_version_hash,
    orphaned_managed_uris,
    prune_source_versions,
    record_history_version,
    refresh_current_version_content,
    retention_limit,
    stamp_late_hash,
    supersede_representation,
    version_matching_hash,
)
from handler import app, tracer
from infra import connector_roots
from infra.repositories import (
    AssetRepository,
    DerivedClaimHeld,
    HashclaimConflict,
    LocptrConflict,
    SourceFactsRaced,
    SourceLocationAttachRefused,
    UploadAlreadyFinalized,
)
from infra.review_repository import ReviewRepository
from infra.root_directory import RootDirectory
from infra.storage_root_repository import StorageRootRepository

from shared_utilities import (
    error_response,
    get_current_context,
    new_id,
    new_sortable_id,
    parse_request_body,
)
from shared_utilities.events import publish_event
from shared_utilities.exceptions import DependencyUnavailableError, ForbiddenError, MediaLakeError
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)


def _connector_provenance(req, tenant_id: str) -> dict:
    """The stamp for a representation attached to an existing asset by registration:
    the writer's declared stamp for this URI when there is one (consumed here),
    else origin connector with what the object tags carry."""
    stamp, declared = registration_stamp(
        _repository, tenant_id=tenant_id, req=req, written_at=utc_iso()
    )
    if declared:
        consume_declaration(_repository, tenant_id=tenant_id, req=req)
    return stamp


_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_roots = RootDirectory(StorageRootRepository(os.environ.get("ASSETS_TABLE_NAME", "")))
_review_repository = ReviewRepository(os.environ.get("DUPLICATE_REVIEW_TABLE_NAME", ""))


#: Who may register without starting pipelines (see RegisterAssetRequest). An asset
#: capability: the caller is registering an asset, so the route asks nothing of the
#: pipelines domain. Separate from ``assets:create`` because a tenant may rely on a
#: pipeline running on every registration.
SUPPRESS_TRIGGERS_PERMISSION = "assets:suppress_triggers"


def _publish(req: RegisterAssetRequest, event) -> None:
    """Publish one of this registration's events, carrying its trigger opt-out.

    Every event the registration emits goes through here so the opt-out cannot be
    applied to some of them and forgotten on another branch (new version, derivative,
    duplicate review): a pipeline trigger may subscribe to any of them.
    """
    if req.suppress_triggers:
        # An event type without the field would silently START pipelines for a
        # registration that opted out — fail loudly instead (caught by tests).
        if not hasattr(event, "suppress_triggers"):
            raise TypeError(f"{type(event).__name__} cannot carry suppress_triggers")
        event.suppress_triggers = True
    publish_event(event)


def _json(data: dict, *, status: int, request_id: str) -> Response:
    body = {"data": data, "meta": {"requestId": request_id}}
    return Response(
        status_code=status,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(body, default=str),
    )


def _refuse_intake(req: RegisterAssetRequest, root, *, new_location: bool) -> Response | None:
    """The response refusing a connector registration its root does not allow, or None."""
    refusal = intake_refusal(
        root,
        connector_id=req.connector_id or "",
        root_id=req.storage_location.root_id,
        key=req.storage_location.key,
        new_location=new_location,
    )
    if refusal is None:
        return None
    logger.info(
        "register_asset: refused by the connector's storage root",
        extra={"connector_id": req.connector_id, "code": refusal.code},
    )
    response = error_response(refusal.status, refusal.code, refusal.message)
    if refusal.retryable:
        response.headers["Retry-After"] = "30"
    return response


def _attributed_user(ctx, req: RegisterAssetRequest) -> str:
    """The user an intake mint is attributed to (CREATED_BY).

    Connector-targeted uploads land bytes stamped with ``medialake-uploaded-by``
    (the authenticated uploader) and are then registered by the CONNECTOR WORKER
    — whose service principal would otherwise become ``created_by``. The tag,
    carried in ``objectTags``, restores the human attribution. Attribution only:
    authorization already happened (the uploader was Cedar-granted ``upload`` on
    the connector at presign time, and the worker's registration authority is its
    own). Absent/blank tag → the caller principal, exactly as before.
    """
    # Trust gate (CodeRabbit): only a SERVICE principal (IAM strategy — the
    # connector worker / uploads service) may re-attribute a mint via the tag.
    # A human JWT caller supplying objectTags cannot impersonate another user.
    if not getattr(ctx, "is_service", False):
        return ctx.user_id
    tagged = (req.object_tags or {}).get("medialake-uploaded-by", "")
    if isinstance(tagged, str) and tagged.strip():
        return tagged.strip()
    return ctx.user_id


def _registered_source_facts(ctx, req: RegisterAssetRequest) -> dict | None:
    """The source identity the copy tags carry, for a connector Worker's registration.

    Only a connector Worker's tags count: a person or API key supplying the tags could
    otherwise hand an asset to a connector, which would then be allowed to report on it.
    And only for a key under the path the named connector copies into on the registering
    connector (``GET /connectors/{id}/copy-targets``): anyone able to tag an object in
    the bucket could otherwise name a copier. When that cannot be read the registration
    answers 503, so the Worker retries rather than recording the asset without its
    source for good.
    """
    registering = caller_connector_id(ctx)
    if registering is None:
        return None
    registered = registered_source_facts(req.object_tags)
    if registered is None:
        return None
    try:
        copiers = connector_roots.get_copiers(ctx.tenant_id, registering)
    except connector_roots.ConnectorsUnavailable as exc:
        logger.warning(
            "Copy targets unreadable; registration refused for a retry",
            extra={"connector_id": registering, "error": str(exc)},
        )
        raise DependencyUnavailableError("connectors") from exc
    prefix = copiers.get(registered["connector_id"])
    key = req.storage_location.key or ""
    if not prefix or not key.startswith(prefix):
        logger.warning(
            "Copy tags name a connector that does not copy to this key; source not recorded",
            extra={"connector_id": registering, "named": registered["connector_id"]},
        )
        return None
    return registered


def _record_source_version(ctx, req: RegisterAssetRequest, asset_id: str) -> None:
    """A later copy of the same source file moves the recorded source version.

    Only an asset that already records its source is touched, and only for the same
    connector and file (``merge_registered``). Advisory: a failure is logged, never
    fails the registration of the bytes.
    """
    try:
        registered = _registered_source_facts(ctx, req)
    except DependencyUnavailableError:
        return  # Advisory here: the next copy of the file moves the version.
    if not registered:
        return
    try:
        for _ in range(3):
            core = _repository.find_meta_core(ctx.tenant_id, asset_id)
            stored = (core or {}).get(SOURCE_FACTS_KEY)
            if not stored:
                return
            merged = merge_registered(stored, registered)
            if merged == stored:
                return
            revision = core.get(SOURCE_FACTS_REV_KEY)
            try:
                _repository.put_source_facts(
                    ctx.tenant_id,
                    asset_id,
                    merged,
                    expected_revision=None if revision is None else int(revision),
                )
                return
            except SourceFactsRaced:
                continue
    except Exception:  # noqa: BLE001 - the version is advisory; the bytes are registered
        logger.warning("Could not record the source version", extra={"asset_id": asset_id})


def _mint_and_emit(ctx, req: RegisterAssetRequest, *, claim_content: bool = True) -> dict:
    """Mint a new four-axis asset and emit AssetCreated + RepresentationRegistered.

    ``claim_content`` gates the per-connector HASHCLAIM content guard: True for a
    first-of-its-content mint (the plain new_asset path), False for an intentional
    duplicate mint from the dedup path (content already claimed, so never blocked).
    """
    _t = time.perf_counter()
    attributed_user = _attributed_user(ctx, req)
    ids = register_new_asset(
        _repository,
        tenant_id=ctx.tenant_id,
        req=req,
        user_id=attributed_user,
        claim_content=claim_content,
        connector_type=(caller_connector_type(ctx) if req.storage_location.is_source else None),
        source_facts=_registered_source_facts(ctx, req),
    )
    # KEY ingest-latency probe: if this line appears, the DynamoDB writes for the new
    # asset committed, so any remaining latency/timeout on a POST /assets is downstream
    # (event publishing). If a POST /assets times out (504) WITHOUT this line, the stall
    # is in the reads/writes above it. Emitted at INFO so it is visible without raising
    # the log level.
    logger.info(
        "register_asset: new asset persisted to DynamoDB",
        extra={
            "asset_id": ids["asset_id"],
            "representation_id": ids["representation_id"],
            "write_ms": round((time.perf_counter() - _t) * 1000, 1),
        },
    )
    _t = time.perf_counter()
    # Run provenance, in the contract's camelCase nested shape. Carried on BOTH
    # events: AssetCreated is the only carrier for "this run created a NET-NEW
    # asset", which is a different fact from "this run added a representation".
    produced_by = req.produced_by.to_event_dict() if req.produced_by else {}
    _publish(
        req,
        AssetCreated(
            asset_id=ids["asset_id"],
            tenant_id=ctx.tenant_id,
            asset_type=req.classification.media_type,
            title=ids["title"],
            status="active",
            origin=ids["origin"],
            representation_id=ids["representation_id"],
            version_id=ids["version_id"],
            created_by=attributed_user,
            produced_by=produced_by,
            upload_session_id=(req.object_tags or {}).get("medialake-upload-session", ""),
        ),
    )
    logger.debug(
        "register_asset: published AssetCreated",
        extra={"asset_id": ids["asset_id"], "ms": round((time.perf_counter() - _t) * 1000, 1)},
    )
    _t = time.perf_counter()
    _publish(
        req,
        RepresentationRegistered(
            asset_id=ids["asset_id"],
            tenant_id=ctx.tenant_id,
            representation_id=ids["representation_id"],
            purposes=ids["purposes"],
            structure=ids["structure"],
            version_id=ids["version_id"],
            size_bytes=ids["size_bytes"],
            components=ids["components"],
            origin=ids["origin"],
            produced_by=produced_by,
            # Derived from the object tags by the registration service, not from the
            # request: the Models Service already decided what the provenance is, and
            # a second source of truth would be one that disagrees.
            generated_by=ids.get("generated_by"),
            provenance=ids.get("provenance"),
        ),
    )
    logger.debug(
        "register_asset: published RepresentationRegistered",
        extra={"asset_id": ids["asset_id"], "ms": round((time.perf_counter() - _t) * 1000, 1)},
    )
    _t = time.perf_counter()
    _publish(
        req,
        ComponentLocationAdded(
            asset_id=ids["asset_id"],
            tenant_id=ctx.tenant_id,
            representation_id=ids["representation_id"],
            component_id=ids["component_id"],
            location_id=ids["location_id"],
            root_id=req.storage_location.root_id,
            key=req.storage_location.key,
            uri=req.storage_location.uri,
            content_hash=(req.checksum.value if req.checksum else "") or "",
            origin=ids["origin"],
        ),
    )
    logger.debug(
        "register_asset: published ComponentLocationAdded",
        extra={"asset_id": ids["asset_id"], "ms": round((time.perf_counter() - _t) * 1000, 1)},
    )
    logger.info("register_asset: all domain events published", extra={"asset_id": ids["asset_id"]})
    return ids


def _handle_dedup_match(ctx, req: RegisterAssetRequest, hits: list) -> Response:
    """Apply the connector's two-scope dedupConfig on a content-hash match.

    The canonical target and the dedup scope are chosen server-side and deterministically
    (``select_canonical``) — never by GSI read order. The effective strategy is resolved by
    ``resolve_dedup_strategy`` (scope-specific two-scope value > legacy single strategy;
    absent/unknown → ``link_and_review``; cross-connector ``merge`` → downgraded). Any mint
    here is an intentional duplicate, so it is committed with ``claim_content=False``.
    """
    hit, scope = select_canonical(hits, req.connector_id)
    dup_sk = hit.get("SK")
    existing_asset_id = hit["PK"].split("#ASSET#", 1)[1]
    cfg = req.dedup_config
    strategy = resolve_dedup_strategy(
        scope,
        same_connector=cfg.same_connector if cfg else None,
        cross_connector=cfg.cross_connector if cfg else None,
        single=req.dedup_strategy,
    )

    if strategy == "prevent":
        return _json(
            {
                "decision": "duplicate_prevented",
                "assetId": existing_asset_id,
                "duplicateOf": dup_sk,
                "scope": scope,
            },
            status=200,
            request_id=ctx.correlation_id,
        )

    if strategy == "independent_copy":
        # Intentional standalone copy sharing content — no DUPLICATE_OF relationship.
        ids = _mint_and_emit(ctx, req, claim_content=False)
        return _json(
            {
                "decision": "independent",
                "assetId": ids["asset_id"],
                "representationId": ids["representation_id"],
                "componentId": ids["component_id"],
                "locationId": ids["location_id"],
                "duplicateOf": dup_sk,
                "scope": scope,
            },
            status=201,
            request_id=ctx.correlation_id,
        )

    if strategy == "merge":
        # One asset: add this copy as another Location of the matched Component.
        parts = hit["SK"].split("#")  # REP#{rep}#COMP#{comp}
        existing_rep_id, existing_comp_id = parts[1], parts[3]
        loc_id = f"loc-{new_id()[:8]}"
        _repository.put_location(
            ctx.tenant_id,
            existing_asset_id,
            existing_rep_id,
            existing_comp_id,
            {
                "location_id": loc_id,
                "component_id": existing_comp_id,
                **location_fields(req.storage_location),
                "content_hash": req.checksum.value if req.checksum else None,
                "storage_class": "STANDARD",
                "storage_status": "available",
                "connector_id": req.connector_id,
            },
        )
        # Register the identity pointer for the merged URI so a re-ingest of this
        # key resolves no_op against the canonical Component rather than merging again.
        _repository.put_locptr(
            ctx.tenant_id,
            req.storage_location.provider,
            req.storage_location.uri,
            asset_id=existing_asset_id,
            rep_id=existing_rep_id,
            comp_id=existing_comp_id,
            loc_id=loc_id,
            content_hash=req.checksum.value if req.checksum else None,
            checksum_algorithm=req.checksum.algorithm if req.checksum else None,
            connector_id=req.connector_id,
        )
        _publish(
            req,
            ComponentLocationAdded(
                asset_id=existing_asset_id,
                tenant_id=ctx.tenant_id,
                representation_id=existing_rep_id,
                component_id=existing_comp_id,
                location_id=loc_id,
                root_id=req.storage_location.root_id,
                key=req.storage_location.key,
                uri=req.storage_location.uri,
                origin=f"{req.source}_run",
            ),
        )
        return _json(
            {
                "decision": "duplicate_merged",
                "assetId": existing_asset_id,
                "representationId": existing_rep_id,
                "componentId": existing_comp_id,
                "locationId": loc_id,
                "duplicateOf": dup_sk,
                "scope": scope,
            },
            status=200,
            request_id=ctx.correlation_id,
        )

    if strategy == "link_and_review":
        # Quarantine — do NOT mint an Asset or a DUPLICATE_OF. Hold the identity
        # guards and write a candidate to the dedicated review store; the candidate is
        # invisible to every app surface until a human promotion.
        return _quarantine_review_candidate(ctx, req, canonical=hit, scope=scope, dup_sk=dup_sk)

    # link_auto_accept: mint a NEW asset + DUPLICATE_OF relationship.
    # Intentional duplicate — do not re-assert the content claim.
    ids = _mint_and_emit(ctx, req, claim_content=False)
    _repository.put_relationship(
        ctx.tenant_id,
        new_relationship(
            source_asset_id=ids["asset_id"],
            target_asset_id=existing_asset_id,
            edge_type="DUPLICATE_OF",
            user_id=ctx.user_id,
        ),
    )
    return _json(
        {
            "decision": "duplicate_linked",
            "assetId": ids["asset_id"],
            "representationId": ids["representation_id"],
            "linkedTo": existing_asset_id,
            "duplicateOf": dup_sk,
            "scope": scope,
        },
        status=200,
        request_id=ctx.correlation_id,
    )


def _quarantine_review_candidate(
    ctx, req: RegisterAssetRequest, *, canonical: dict, scope: str, dup_sk: str | None
) -> Response:
    """Quarantine a `link_and_review` duplicate — no Asset, no DUPLICATE_OF.

    Holds the identity guards (conditional) first; on a race (a candidate/Asset already holds
    the uri/content) resolves an idempotent no_op instead of a second candidate. Otherwise
    writes a candidate to the dedicated review store (snapshotting the dedup context so a
    later config change cannot alter the pending decision) and emits DuplicateReviewRequired.
    """
    candidate_id = f"drc-{new_id()[:12]}"
    content_hash = req.checksum.value if req.checksum else None
    checksum_algorithm = req.checksum.algorithm if req.checksum else None
    try:
        _repository.quarantine_hold(
            ctx.tenant_id,
            req.storage_location.provider,
            req.storage_location.uri,
            candidate_id=candidate_id,
            connector_id=req.connector_id,
            content_hash=content_hash,
            checksum_algorithm=checksum_algorithm,
        )
    except (LocptrConflict, HashclaimConflict):
        # A pending candidate (or a minted Asset) already holds this uri/content — do not
        # create a second candidate.
        logger.info(
            "register_asset: duplicate-review candidate already holds this uri/content; no_op",
            extra={"connector_id": req.connector_id},
        )
        return _json(
            {"decision": "no_op", "pendingReview": True},
            status=200,
            request_id=ctx.correlation_id,
        )

    cfg = req.dedup_config
    canonical_asset_id = canonical["PK"].split("#ASSET#", 1)[1] if canonical.get("PK") else None
    _review_repository.put_candidate(
        ctx.tenant_id,
        {
            "candidate_id": candidate_id,
            "connector_id": req.connector_id,
            "provider": req.storage_location.provider,
            "candidate_uri": req.storage_location.uri,
            "content_hash": content_hash,
            "checksum_algorithm": checksum_algorithm,
            "scope": scope,
            # Dedup-context snapshot (AC #3) — frozen at creation so a later connector
            # config change cannot retroactively alter this pending decision.
            "canonical_asset_id": canonical_asset_id,
            "canonical_sk": dup_sk,
            "effective_strategy": "link_and_review",
            "dedup_config_snapshot": {
                "same_connector": cfg.same_connector if cfg else None,
                "cross_connector": cfg.cross_connector if cfg else None,
                "single": req.dedup_strategy,
            },
            # Full registration snapshot — frozen so a resolution can reconstruct
            # the object and promote it (confirm-link / keep-independent / within-connector merge).
            "register_request_snapshot": req.model_dump(mode="json"),
            "status": "pending",
            "created_at": utc_iso(),
        },
    )
    _publish(
        req,
        DuplicateReviewRequired(
            asset_id=canonical_asset_id or "",
            tenant_id=ctx.tenant_id,
            duplicate_of=dup_sk or "",
            content_hash=content_hash or "",
            candidate_uri=req.storage_location.uri,
            connector_id=req.connector_id or "",
        ),
    )
    return _json(
        {
            "decision": "duplicate_review",
            "reviewCandidateId": candidate_id,
            "duplicateOf": dup_sk,
            "scope": scope,
        },
        status=200,
        request_id=ctx.correlation_id,
    )


def _mint_attached_locptr(ctx, req: RegisterAssetRequest, res: dict, incoming_hash: str | None):
    """Give an ATTACHED representation's landed object its identity pointer.

    The mint path writes a LOCPTR inside its transaction; the two attach paths did
    not write one at all. Confirmed live: an object attached by
    ``RECONCILE``-additive had no pointer, so re-ingesting that same uri resolved
    NEW_ASSET and would have minted a duplicate of content already on the asset —
    exactly the collision the pointer exists to prevent.

    Best-effort by design. The representation and its component rows are already
    committed and usable; failing the registration to protect a de-duplication
    pointer would trade a working attach for a retry loop.
    """
    location = next(
        (loc for loc in res.get("locations") or [] if loc.get("uri") == req.storage_location.uri),
        None,
    )
    if not location or not location.get("location_id"):
        return
    try:
        _repository.put_locptr(
            ctx.tenant_id,
            location.get("provider") or req.storage_location.provider,
            req.storage_location.uri,
            asset_id=res["asset_id"],
            rep_id=res["representation_id"],
            comp_id=location["component_id"],
            loc_id=location["location_id"],
            content_hash=incoming_hash,
            checksum_algorithm=req.checksum.algorithm if req.checksum else None,
            connector_id=req.connector_id,
        )
    except LocptrConflict:
        # Another registration already claims this uri. Nothing to do: the pointer
        # exists, which is the whole point of writing one.
        logger.info(
            "LOCPTR already claimed for attached representation",
            extra={"uri": req.storage_location.uri, "asset_id": res["asset_id"]},
        )


def _apply_claimed_version(
    ctx, req: RegisterAssetRequest, context: dict, incoming_hash: str | None
):
    """Make a newly landed object the next version of a representation it names.

    The ``medialake-version-of`` path. Distinct from :func:`_apply_new_version`,
    which handles the same ``storage_uri`` re-ingested with changed bytes: there the
    prior Location is known and only its LOCPTR needs repointing. Here the bytes are
    at a NEW uri, so the version bump has to be followed by attaching that Location
    to the representation's component and minting its own LOCPTR — without which the
    object is registered to nothing and a re-ingest would mint a second asset from
    it.

    The prior version is snapshotted write-once by ``supersede_representation``, so
    the original remains retrievable and restorable. That is what "the original is
    never superseded" means in the design: not that no version is created, but that
    creating one never destroys what was there.
    """
    target_asset = context.get("asset_id")
    target_rep = context.get("representation_id")
    if not target_asset or not target_rep:
        # A half-formed claim. Refusing beats guessing: the alternative is
        # superseding whichever representation the parse happened to land on.
        raise NotFoundError("a version link must name both the asset and the representation")
    if _repository.find_meta_core(ctx.tenant_id, target_asset) is None:
        raise NotFoundError(f"version target asset {target_asset} not found")

    rows = _repository.get_representation_subtree(ctx.tenant_id, target_asset, target_rep)
    comps = [r for r in rows if r.get("entity_type") == "component"]
    if not comps:
        raise NotFoundError(f"claimed representation {target_rep} has no component to version")
    comp_id = comps[0]["component_id"]

    produced_by = req.produced_by.model_dump(exclude_none=True) if req.produced_by else {}
    produced_by_event = req.produced_by.to_event_dict() if req.produced_by else {}
    res = supersede_representation(
        _repository,
        tenant_id=ctx.tenant_id,
        asset_id=target_asset,
        rep_id=target_rep,
        new_content_hash=incoming_hash,
        origin=f"{req.source}_run",
        user_id=ctx.user_id,
        new_size=req.size,
        produced_by=produced_by or None,
        object_modified_at=getattr(req, "object_modified_at", None),
        sequencer=getattr(req, "sequencer", None),
    )

    # The component's previous locations hold the version just superseded. They stay
    # (events for those objects must still resolve to this asset) but stop being
    # current, or resolve would pick whichever location id sorts first.
    for row in rows:
        if (
            row.get("entity_type") == "location"
            and row.get("component_id") == comp_id
            and row.get("storage_status") != "superseded"
        ):
            _repository.update_location(
                ctx.tenant_id,
                target_asset,
                target_rep,
                comp_id,
                row["location_id"],
                {"storage_status": "superseded", "updated_at": utc_iso()},
            )

    loc_id = f"loc-{new_id()[:8]}"
    _repository.put_location(
        ctx.tenant_id,
        target_asset,
        target_rep,
        comp_id,
        {
            "location_id": loc_id,
            "component_id": comp_id,
            **location_fields(req.storage_location),
            "content_hash": incoming_hash,
            "storage_class": req.storage_location.storage_class or "STANDARD",
            "storage_status": "available",
            "connector_id": req.connector_id,
            **location_version_fields(
                None,
                object_version_id=req.storage_location.object_version_id,
                sequencer=getattr(req, "sequencer", None),
                **_s3_metadata_fields(req),
            ),
        },
    )
    # The new uri needs its own identity pointer, or a re-ingest of it resolves
    # NEW_ASSET and mints a duplicate of content already versioned onto this
    # representation.
    _repository.put_locptr(
        ctx.tenant_id,
        req.storage_location.provider,
        req.storage_location.uri,
        asset_id=target_asset,
        rep_id=target_rep,
        comp_id=comp_id,
        loc_id=loc_id,
        content_hash=incoming_hash,
        checksum_algorithm=req.checksum.algorithm if req.checksum else None,
        connector_id=req.connector_id,
    )

    _publish(
        req,
        ComponentLocationAdded(
            asset_id=target_asset,
            tenant_id=ctx.tenant_id,
            representation_id=target_rep,
            component_id=comp_id,
            location_id=loc_id,
            root_id=req.storage_location.root_id,
            key=req.storage_location.key,
            uri=req.storage_location.uri,
            origin=f"{req.source}_run",
        ),
    )
    _publish(
        req,
        RepresentationSuperseded(
            asset_id=res["asset_id"],
            tenant_id=ctx.tenant_id,
            representation_id=res["representation_id"],
            version_id=res["to_version_id"],
            previous_version_id=res["from_version_id"],
            content_hash=incoming_hash or "",
            purposes=res["purposes"],
            structure=res["structure"],
            size_bytes=res["size_bytes"],
            origin=f"{req.source}_run",
            created_by=ctx.user_id,
            produced_by=produced_by_event,
        ),
    )
    _enforce_retention(ctx, req, target_asset, target_rep)
    return _json(
        {
            "decision": "version_of",
            "assetId": target_asset,
            "representationId": target_rep,
            "componentId": comp_id,
            "locationId": loc_id,
            "versionId": res["to_version_id"],
            "previousVersionId": res["from_version_id"],
        },
        status=200,
        request_id=ctx.correlation_id,
    )


def _version_link(ctx, req: RegisterAssetRequest) -> dict | None:
    """The explicit version link for this registration.

    The annotation the connector read (``versionOf``), else a writer's declared
    ``version_of`` intent for this uri. Object tags carry no link.
    """
    sent = getattr(req, "version_of", None)
    if sent is not None:
        return {
            "asset_id": sent.asset_id,
            "representation_id": sent.representation_id,
            "carrier": sent.carrier,
        }
    intent = declared_intent(_repository, tenant_id=ctx.tenant_id, req=req)
    if intent and intent.get("intent") == "version_of":
        return {
            "asset_id": intent["assetId"],
            "representation_id": intent.get("representationId"),
            "carrier": "declaration",
        }
    return None


def _require_link_in_root(ctx, req: RegisterAssetRequest, target_asset_id: str | None) -> None:
    """A storage-carried link (the annotation) stays inside the connector root.

    Moving content across connectors through an annotation would be a cross-connector
    merge, which is forbidden. A declared intent is the platform's own write and may
    target any asset of the tenant.
    """
    link = _version_link(ctx, req)
    if not link or link.get("carrier") != "annotation" or not target_asset_id:
        return
    target_rows = _repository.get_asset_tree(ctx.tenant_id, target_asset_id)
    roots = {r.get("root_id") for r in target_rows if r.get("entity_type") == "location"}
    if roots and req.storage_location.root_id not in roots:
        raise MediaLakeError(
            "the version-of annotation names an asset in another connector",
            error_code="LINK_OUTSIDE_ROOT",
            status_code=422,
            details={"assetId": target_asset_id, "rootId": req.storage_location.root_id},
        )


def _apply_link_as_version(ctx, req: RegisterAssetRequest, context: dict):
    """Move the standalone asset at this uri into the asset its version-of link names."""
    source_asset = context["location"]["PK"].split("#ASSET#", 1)[1]
    target_rep = context.get("representation_id")
    if not target_rep:
        raise NotFoundError("a version link must name both the asset and the representation")
    try:
        res = link_as_version(
            _repository,
            tenant_id=ctx.tenant_id,
            source_asset_id=source_asset,
            target_asset_id=context["asset_id"],
            target_rep_id=target_rep,
            user_id=ctx.user_id,
        )
    except LinkNotAllowed as exc:
        raise MediaLakeError(
            str(exc),
            error_code="INVALID_STATE",
            status_code=409,
            details={"assetId": exc.asset_id, "state": exc.state},
        ) from exc
    except LinkRefused as exc:
        raise NotFoundError(str(exc)) from exc
    _publish_link_events(ctx, req, source_asset, context["asset_id"], target_rep, res)
    _enforce_retention(ctx, req, context["asset_id"], target_rep)
    return _json(
        {
            "decision": "link_as_version",
            "assetId": context["asset_id"],
            "representationId": target_rep,
            "versionId": res["to_version_id"],
            "previousVersionId": res["from_version_id"],
            "mergedAssetId": source_asset,
        },
        status=200,
        request_id=ctx.correlation_id,
    )


def _publish_link_events(ctx, req, source_asset: str, target_asset: str, rep_id: str, res: dict):
    _publish(
        req,
        RepresentationSuperseded(
            asset_id=target_asset,
            tenant_id=ctx.tenant_id,
            representation_id=rep_id,
            version_id=res["to_version_id"],
            previous_version_id=res["from_version_id"],
            content_hash=res.get("content_hash") or "",
            changelog=f"Linked from asset {source_asset}",
            purposes=res["purposes"],
            structure=res["structure"],
            size_bytes=res["size_bytes"],
            origin="link_as_version",
            created_by=ctx.user_id,
        ),
    )
    _publish(
        req,
        AssetPermanentlyDeleted(
            asset_id=source_asset,
            tenant_id=ctx.tenant_id,
            purge_type="merged",
            rows_purged=res["rows_purged"],
            merged_into=target_asset,
        ),
    )


def _s3_metadata_fields(req: RegisterAssetRequest) -> dict:
    """The ETag and native checksums a Location write stores for the next comparison.

    Sent only by an adapter that read them (connector 3.6.0+); an empty list from one
    that reads nothing leaves the stored values alone.
    """
    native = [c.model_dump() for c in getattr(req, "native_checksums", None) or []]
    return {
        "e_tag": getattr(req, "e_tag", None),
        "native_checksums": native if native else None,
    }


def _decision_metadata(req: RegisterAssetRequest) -> dict:
    """The registration_decision inputs that compare S3 metadata (hashless versions)."""
    return {
        "incoming_e_tag": getattr(req, "e_tag", None),
        "incoming_native_checksums": [
            c.model_dump() for c in getattr(req, "native_checksums", None) or []
        ],
    }


def _component_size(tenant_id: str, location: dict | None) -> int | None:
    """The registered size of ``location``'s component (``None`` when unknown)."""
    if not location or location.get("pending_review") or not location.get("component_id"):
        return None
    asset_id = location["PK"].split("#ASSET#", 1)[1]
    component = _repository.get_component(
        tenant_id, asset_id, location["representation_id"], location["component_id"]
    )
    size = (component or {}).get("size_bytes")
    return int(size) if size is not None else None


def _registered_size(tenant_id: str, location: dict | None) -> int | None:
    """The registered size of a HASHLESS location's component, else ``None``.

    Read only where rule 4a needs it — a known uri with no stored hash meeting an
    incoming one — because that is the one case where the size is the only evidence of
    whether the bytes changed. Every other registration skips the extra read.
    """
    if not location or location.get("content_hash") or location.get("pending_review"):
        return None
    asset_id = location["PK"].split("#ASSET#", 1)[1]
    component = _repository.get_component(
        tenant_id, asset_id, location["representation_id"], location["component_id"]
    )
    size = (component or {}).get("size_bytes")
    return int(size) if size is not None else None


#: The Derived bucket: pipeline renders, MediaLake's own bytes. Empty
#: disables byte cleanup, so a stack without the variable keeps today's behaviour.
_DERIVED_BUCKET = os.environ.get("DERIVED_BUCKET_NAME", "")

_s3_client = None


def _get_s3():
    global _s3_client  # noqa: PLW0603
    if _s3_client is None:
        import boto3  # noqa: PLC0415

        _s3_client = boto3.client("s3")
    return _s3_client


def _delete_orphaned_derivative_bytes(ctx, asset_id: str, removed_rows: list[dict]) -> None:
    """Delete Derived-bucket objects that only pruned version rows named.

    Best-effort: a failure leaves the bytes (wasted storage, nothing broken) and is
    logged. Never touches a customer bucket: only ``origin: managed`` locations in the
    Derived bucket are candidates.
    """
    try:
        uris = orphaned_managed_uris(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            pruned_rows=removed_rows,
            managed_bucket=_DERIVED_BUCKET,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "register_asset: pruned derivative bytes not resolved",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        return
    prefix = f"s3://{_DERIVED_BUCKET}/"
    for uri in uris:
        try:
            _get_s3().delete_object(Bucket=_DERIVED_BUCKET, Key=uri[len(prefix) :])
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "register_asset: pruned derivative bytes not deleted",
                extra={"asset_id": asset_id, "uri": uri, "error": str(exc)},
            )
    if uris:
        logger.info(
            "register_asset: deleted derivative bytes of pruned versions",
            extra={"asset_id": asset_id, "count": len(uris)},
        )


def _enforce_retention(ctx, req: RegisterAssetRequest, asset_id: str, rep_id: str) -> None:
    """Prune history to the connector's version retention after a version bump.

    Best-effort: a failure is logged and the next version bump prunes again, so a
    registration never fails over its history.
    """
    retention = getattr(req, "version_retention", None)
    max_versions = retention_limit(retention)
    try:
        result = prune_source_versions(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            max_versions=max_versions,
        )
        # Record the policy applied, so the asset can say how many versions it keeps
        # and why without reading its connector.
        _repository.update_representation(
            ctx.tenant_id,
            asset_id,
            rep_id,
            {
                "version_retention": {
                    "max_versions": max_versions,
                    "source": (getattr(retention, "source", "") or "deploy_default"),
                }
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "register_asset: version retention not applied",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        return
    _delete_orphaned_derivative_bytes(ctx, asset_id, result.get("removed_rows") or [])
    if result["pruned"]:
        _publish(
            req,
            RepresentationVersionPruned(
                asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                representation_id=rep_id,
                versions=result["pruned"],
                reason="retention",
            ),
        )
    for derived_rep, versions in result["derived"].items():
        _publish(
            req,
            RepresentationVersionPruned(
                asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                representation_id=derived_rep,
                versions=versions,
                reason="source_pruned",
            ),
        )


def _apply_new_version(
    ctx,
    req: RegisterAssetRequest,
    location: dict,
    incoming_hash: str | None,
    *,
    prior_restorable: bool = True,
):
    """Supersede the Representation on changed bytes and refresh the identity pointer.

    ``prior_restorable`` is ``False`` when the superseded version's bytes are gone (an
    overwrite with no S3 version id).
    """
    versioned_asset_id = location["PK"].split("#ASSET#", 1)[1]
    rep_id = location["representation_id"]
    # Run provenance of the NEW bytes: the snake_case form
    # stamps created_by_run_id on the stored version; the camelCase form is what
    # rides the event (contract-pinned nested keys).
    produced_by = req.produced_by.model_dump(exclude_none=True) if req.produced_by else {}
    produced_by_event = req.produced_by.to_event_dict() if req.produced_by else {}
    # A restore's copy arriving: the same bytes as a version this representation already
    # recorded.
    restored_from = version_matching_hash(
        _repository.list_representation_versions(ctx.tenant_id, versioned_asset_id, rep_id),
        incoming_hash,
    )
    res = supersede_representation(
        _repository,
        tenant_id=ctx.tenant_id,
        asset_id=versioned_asset_id,
        rep_id=rep_id,
        new_content_hash=incoming_hash,
        origin=f"{req.source}_run",
        user_id=ctx.user_id,
        new_size=req.size,
        produced_by=produced_by or None,
        prior_restorable=prior_restorable,
        object_modified_at=getattr(req, "object_modified_at", None),
        sequencer=getattr(req, "sequencer", None),
        restored_from=restored_from,
    )
    version_fields = location_version_fields(
        location,
        object_version_id=req.storage_location.object_version_id,
        sequencer=getattr(req, "sequencer", None),
        **_s3_metadata_fields(req),
    )
    if incoming_hash:
        # The Component and the Location still describe the bytes this version replaced,
        # and the next registration of this uri is compared against them (the Location's
        # hash; for a location registered hashless, the Component's size). Left stale,
        # every later re-ingest of the new bytes was one more new_version.
        _repository.record_new_bytes(
            ctx.tenant_id,
            asset_id=versioned_asset_id,
            rep_id=rep_id,
            comp_id=location.get("component_id"),
            loc_id=location.get("location_id"),
            content_hash=incoming_hash,
            checksum_algorithm=req.checksum.algorithm if req.checksum else None,
            size=req.size,
            version_fields=version_fields,
        )
    else:
        # A hashless new version (a new S3 version, its checksum still to come): the
        # replaced bytes' hash must go, or the deferred checksum is never attached, and
        # the Location moves to its S3 version so the next delivery of it is a no_op.
        _repository.clear_bytes_hash(
            ctx.tenant_id,
            asset_id=versioned_asset_id,
            rep_id=rep_id,
            comp_id=location.get("component_id"),
            loc_id=location.get("location_id"),
            size=req.size,
            version_fields={**version_fields, "updated_at": utc_iso()},
        )
    # Refresh the LOCPTR content_hash to the new bytes so the next unchanged
    # re-ingest of this storage_uri resolves no_op (not a repeat new_version).
    _repository.put_locptr(
        ctx.tenant_id,
        req.storage_location.provider,
        req.storage_location.uri,
        asset_id=versioned_asset_id,
        rep_id=rep_id,
        comp_id=location.get("component_id"),
        loc_id=location.get("location_id"),
        content_hash=incoming_hash,
        checksum_algorithm=req.checksum.algorithm if req.checksum else None,
        connector_id=location.get("connector_id"),
    )
    _record_source_version(ctx, req, versioned_asset_id)
    # The new version's row names its own bytes now that the live rows describe them.
    refresh_current_version_content(
        _repository, tenant_id=ctx.tenant_id, asset_id=versioned_asset_id, rep_id=rep_id
    )
    _publish(
        req,
        RepresentationSuperseded(
            asset_id=res["asset_id"],
            tenant_id=ctx.tenant_id,
            representation_id=res["representation_id"],
            version_id=res["to_version_id"],
            previous_version_id=res["from_version_id"],
            content_hash=incoming_hash or "",
            # Classification of the rep this version belongs to — the supersede
            # service already read the META, so this is free and it is what lets a
            # consumer name "run -> Viewing Proxy v4".
            purposes=res["purposes"],
            structure=res["structure"],
            size_bytes=res["size_bytes"],
            origin=f"{req.source}_run",
            created_by=ctx.user_id,
            produced_by=produced_by_event,
        ),
    )
    _enforce_retention(ctx, req, res["asset_id"], rep_id)
    return _json(
        {
            "decision": "new_version",
            "assetId": res["asset_id"],
            "representationId": rep_id,
            "versionId": res["to_version_id"],
            "previousVersionId": res["from_version_id"],
            **({"restoredFrom": restored_from} if restored_from else {}),
        },
        status=200,
        request_id=ctx.correlation_id,
    )


def _import_history_for_known(ctx, req: RegisterAssetRequest, location: dict | None) -> list[str]:
    """Older object versions a sync found for an asset already in the catalog.

    Inserted in storage order behind the versions newer than them, never current, no
    pipelines; an object version already recorded is skipped. Each gets the non-holding
    checksum compute from the connector, which attaches the hash to its row.
    """
    history = getattr(req, "history", None) or []
    if not history or location is None or not location.get("component_id"):
        return []
    asset_id = location["PK"].split("#ASSET#", 1)[1]
    rep_id = location["representation_id"]
    representation = _repository.get_representation(ctx.tenant_id, asset_id, rep_id) or {}
    component = (
        _repository.get_component(ctx.tenant_id, asset_id, rep_id, location["component_id"]) or {}
    )
    written = record_imported_history(
        _repository,
        tenant_id=ctx.tenant_id,
        asset_id=asset_id,
        representation=representation,
        component={**component, "component_id": location["component_id"]},
        location=location,
        history=history,
    )
    if written:
        known = location_version_fields(
            {
                **location,
                "known_object_version_ids": [
                    *(location.get("known_object_version_ids") or []),
                    *[h.object_version_id for h in history],
                ],
            },
            object_version_id=location.get("object_version_id"),
            sequencer=None,
        ).get("known_object_version_ids")
        _repository.update_location(
            ctx.tenant_id,
            asset_id,
            rep_id,
            location["component_id"],
            location["location_id"],
            {"known_object_version_ids": known, "updated_at": utc_iso()},
        )
        _enforce_retention(ctx, req, asset_id, rep_id)
        logger.info(
            "register_asset: imported older object versions for a known asset",
            extra={"asset_id": asset_id, "representation_id": rep_id, "imported": len(written)},
        )
    return written


def _apply_late_version(ctx, req: RegisterAssetRequest, location: dict, incoming_hash: str | None):
    """An object version that arrived after a newer one was applied.

    Recorded as a version in storage order behind the newer ones, never current, no
    pipelines. The same bytes as a version already recorded (its hash) add nothing.
    A hashless late version is recorded hashless; the checksum compute attaches it
    (``attach_version_hash``). The location's own fields are untouched: it keeps
    describing the newer bytes.
    """
    asset_id = location["PK"].split("#ASSET#", 1)[1]
    rep_id = location["representation_id"]
    versions = _repository.list_representation_versions(ctx.tenant_id, asset_id, rep_id)
    same = version_matching_hash(versions, incoming_hash)
    representation = _repository.get_representation(ctx.tenant_id, asset_id, rep_id) or {}
    component = (
        _repository.get_component(ctx.tenant_id, asset_id, rep_id, location["component_id"]) or {}
    )
    row = None
    if same is None:
        row = record_history_version(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            representation=representation,
            component={**component, "component_id": location["component_id"]},
            location=location,
            object_version_id=str(req.storage_location.object_version_id),
            object_modified_at=getattr(req, "object_modified_at", None),
            sequencer=getattr(req, "sequencer", None),
            size=req.size,
            content_hash=incoming_hash,
            checksum_algorithm=req.checksum.algorithm if req.checksum else None,
            late=True,
        )
    # The late object version is known to the location too, so a redelivery is a no-op.
    _repository.update_location(
        ctx.tenant_id,
        asset_id,
        rep_id,
        location["component_id"],
        location["location_id"],
        {
            "known_object_version_ids": location_version_fields(
                location,
                object_version_id=req.storage_location.object_version_id,
                sequencer=None,
            ).get("known_object_version_ids"),
            "updated_at": utc_iso(),
        },
    )
    if row is not None:
        _enforce_retention(ctx, req, asset_id, rep_id)
    logger.info(
        "register_asset: recorded a late object version as history",
        extra={
            "uri": req.storage_location.uri,
            "object_version_id": req.storage_location.object_version_id,
            "recorded": row is not None,
            "same_as": same,
        },
    )
    return _json(
        {
            "decision": Decision.LATE_VERSION.value,
            "assetId": asset_id,
            "representationId": rep_id,
            "versionId": row["version_id"] if row else same,
            "recorded": row is not None,
        },
        status=200,
        request_id=ctx.correlation_id,
    )


def _finalize_upload(ctx, req: RegisterAssetRequest, location: dict, incoming_hash: str | None):
    """Land a completed multipart upload on the Location its first part registered.

    The part-time registration minted the asset with a ``receiving`` Location and no
    size or hash, because neither exists until the upload completes. This is that
    completion: the Location takes the object's size, hash and storage class and
    becomes ``available``, and the identity pointer takes the hash so the next
    re-ingest of the unchanged object resolves ``no_op``.

    Content dedup is NOT run here. The asset was minted (and may already be in a
    collection, or reviewed) before its hash existed, so a by-checksum hit now is a
    duplicate of an asset that already exists — a review concern, not a reason to
    unmint it. The async checksum compute path behaves the same way.

    ``EffectiveStorageClassChanged`` carries the ``receiving → available`` rollup, which
    is what re-indexes the asset; it is published without ``suppress_triggers`` because
    the completion registration did not opt out. Pipelines start from the connector's
    ``ObjectIngested`` on this decision.
    """
    asset_id = location["PK"].split("#ASSET#", 1)[1]
    rep_id = location["representation_id"]
    comp_id = location["component_id"]
    loc_id = location["location_id"]
    try:
        _repository.finalize_upload_location(
            ctx.tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            comp_id=comp_id,
            loc_id=loc_id,
            size=req.size,
            content_hash=incoming_hash,
            checksum_algorithm=req.checksum.algorithm if req.checksum else None,
            storage_class=req.storage_location.storage_class or "STANDARD",
            upload_id=req.upload_id,
            # The completed object is the first S3 version this Location knows, so the
            # next delivery of the same version resolves no_op instead of a new one.
            version_fields=location_version_fields(
                location,
                object_version_id=req.storage_location.object_version_id,
                sequencer=getattr(req, "sequencer", None),
                **_s3_metadata_fields(req),
            ),
        )
    except UploadAlreadyFinalized:
        logger.info(
            "register_asset: upload already finalized by a concurrent registration; no_op",
            extra={"asset_id": asset_id, "location_id": loc_id},
        )
        return _json(
            {"decision": "no_op", "assetId": asset_id, "locationId": loc_id},
            status=200,
            request_id=ctx.correlation_id,
        )
    if incoming_hash:
        _repository.put_locptr(
            ctx.tenant_id,
            req.storage_location.provider,
            req.storage_location.uri,
            asset_id=asset_id,
            rep_id=rep_id,
            comp_id=comp_id,
            loc_id=loc_id,
            content_hash=incoming_hash,
            checksum_algorithm=req.checksum.algorithm if req.checksum else None,
            connector_id=location.get("connector_id"),
        )
    rollup = recompute_effective_storage(_repository, tenant_id=ctx.tenant_id, asset_id=asset_id)
    _publish(
        req,
        EffectiveStorageClassChanged(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            representation_id=rep_id,
            asset_effective_storage_class=rollup["asset_class"],
            asset_effective_storage_status=rollup["asset_status"],
            representation_effective_storage_class=rollup["rep_effective"].get(rep_id),
            triggering_location_id=loc_id,
        ),
    )
    logger.info(
        "register_asset: multipart upload finalized",
        extra={"asset_id": asset_id, "location_id": loc_id, "size": req.size},
    )
    return _json(
        {
            "decision": Decision.UPLOAD_FINALIZED.value,
            "assetId": asset_id,
            "representationId": rep_id,
            "componentId": comp_id,
            "locationId": loc_id,
        },
        status=200,
        request_id=ctx.correlation_id,
    )


def _resolve_after_conflict(ctx, req: RegisterAssetRequest) -> Response:
    """Bounded single retry: a concurrent mint committed the LOCPTR while we were
    minting. Re-read the now-committed pointer (strongly consistent) and resolve the
    idempotent outcome — no_op (unchanged) or new_version (bytes changed). No sweep, no loop.
    """
    incoming_hash = req.checksum.value if req.checksum else None
    loc_hit = _repository.find_by_location(
        ctx.tenant_id, req.storage_location.provider, req.storage_location.uri
    )
    if loc_hit and loc_hit.get("pending_review"):
        return _json(
            {"decision": "no_op", "pendingReview": True},
            status=200,
            request_id=ctx.correlation_id,
        )
    result = registration_decision(
        location_hit=loc_hit,
        hash_hits=[],
        object_tags=req.object_tags,
        grouping=req.classification.grouping,
        incoming_hash=incoming_hash,
        incoming_object_version_id=req.storage_location.object_version_id,
        incoming_sequencer=getattr(req, "sequencer", None),
        version_of=_version_link(ctx, req),
        checksum_unavailable=req.checksum_unavailable,
        incoming_in_progress=req.upload_status == "in_progress",
    )
    logger.info(
        "register_asset: resolved LOCPTR mint race",
        extra={"resolved_decision": result.decision.value},
    )
    if result.decision == Decision.UPLOAD_FINALIZED and loc_hit is not None:
        # The completion lost the mint race to the part-time registration of the same
        # upload; the bytes it describes are what that Location is waiting for.
        return _finalize_upload(ctx, req, loc_hit, incoming_hash)
    if result.decision == Decision.NEW_VERSION and loc_hit is not None:
        return _apply_new_version(
            ctx,
            req,
            loc_hit,
            incoming_hash,
            prior_restorable=result.context.get("prior_restorable", True),
        )
    if req.storage_location.is_source and loc_hit is not None:
        return _source_no_op(ctx, req, loc_hit)
    return _json(
        {"decision": "no_op", "location": loc_hit},
        status=200,
        request_id=ctx.correlation_id,
    )


def _resolve_after_content_race(ctx, req: RegisterAssetRequest) -> Response:
    """Bounded single retry for the within-connector content race: a concurrent mint
    claimed this content first (HASHCLAIM). Re-read ``by-checksum`` (now a committed hit)
    and resolve through the dedup path — defaulting an absent strategy to ``link_and_review``
     — so the loser produces the intended duplicate/review outcome, never a second
    accidental independent Asset.
    """
    incoming_hash = req.checksum.value if req.checksum else None
    hits = (
        _repository.find_components_by_hash(ctx.tenant_id, req.checksum.algorithm, incoming_hash)
        if incoming_hash
        else []
    )
    logger.info(
        "register_asset: resolved HASHCLAIM content race",
        extra={"hits": len(hits), "connector_id": req.connector_id},
    )
    if not hits:
        # The claim was released (e.g. discarded) between conflict and re-read — safe to
        # mint without re-claiming (a bounded, non-recursive second attempt).
        ids = _mint_and_emit(ctx, req, claim_content=False)
        return _json(
            {
                "decision": "new_asset",
                "assetId": ids["asset_id"],
                "representationId": ids["representation_id"],
                "componentId": ids["component_id"],
                "locationId": ids["location_id"],
            },
            status=201,
            request_id=ctx.correlation_id,
        )
    return _handle_dedup_match(ctx, req, hits)


def _source_no_op(ctx, req: RegisterAssetRequest, loc_hit: dict) -> Response:
    """A source location registered again: the same asset (its ``uri`` is its identity).

    The locator's flow is disposable resolution data, so a re-registration naming a
    different flow (the source's playable flow changed) refreshes the stored locator.
    A source held by ANOTHER live connector is refused: one asset cannot belong to two
    connectors, and answering with the other's asset would hand this connector an asset
    it can never write. A source whose connector was deleted is ADOPTED: the asset moves
    to this connector, so deleting a connector and adding one for the same store brings
    its sources' assets back rather than stranding them. An asset in the trash is
    refused (``SOURCE_ASSET_DELETED``) until it is restored.
    """
    asset_id = loc_hit["PK"].split("#ASSET#", 1)[1]
    holder = loc_hit.get("connector_id")
    outcome = source_registration(
        _repository.find_meta_core(ctx.tenant_id, asset_id),
        holder=holder,
        caller=req.connector_id,
    )
    if outcome == SOURCE_TRASHED:
        raise MediaLakeError(
            "This source's asset is in the trash; restore it to watch the source again",
            error_code="SOURCE_ASSET_DELETED",
            status_code=409,
            details={"assetId": asset_id},
        )
    if outcome == SOURCE_TAKEN:
        raise MediaLakeError(
            "This source is already registered by another connector",
            error_code="SOURCE_LOCATION_CONFLICT",
            status_code=409,
            details={"assetId": asset_id},
        )
    location_updates: dict = {}
    if loc_hit.get("locator") != req.storage_location.locator:
        location_updates["locator"] = req.storage_location.locator
    if outcome == SOURCE_ADOPT:
        now = utc_iso()
        adopted = {"connector_id": req.connector_id, "updated_at": now, "updated_by": ctx.user_id}
        if caller_connector_type(ctx):
            adopted["connector_type"] = caller_connector_type(ctx)
        _repository.update_meta_core(ctx.tenant_id, asset_id, adopted)
        location_updates["connector_id"] = req.connector_id
        logger.info(
            "register_asset: source adopted from a deleted connector",
            extra={"asset_id": asset_id, "from": holder, "to": req.connector_id},
        )
        _publish(
            req,
            AssetAdopted(
                asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                connector_id=str(req.connector_id or ""),
                former_connector_id=str(holder or ""),
            ),
        )
    if location_updates:
        _repository.update_location(
            ctx.tenant_id,
            asset_id,
            loc_hit["representation_id"],
            loc_hit["component_id"],
            loc_hit["location_id"],
            {**location_updates, "updated_at": utc_iso()},
        )
    return _json(
        {
            "decision": Decision.NO_OP.value,
            "assetId": asset_id,
            "representationId": loc_hit.get("representation_id"),
            "componentId": loc_hit.get("component_id"),
            "locationId": loc_hit.get("location_id"),
        },
        status=200,
        request_id=ctx.correlation_id,
    )


# --- derived assets ----------------------------------------------------------------------


def _register_derived(ctx, req: RegisterAssetRequest) -> Response:
    """Register a range of another asset's timeline as an asset (``domain.derivation``).

    Idempotent on ``(source, ruleId, range.start)``: the same derivation answers
    ``no_op`` with the asset it already made; the same identity over a different range
    is ``409 DERIVATION_CONFLICT``. The asset, its claim and its ``DERIVED_FROM`` edge are
    one transaction, so a retry never finds an asset without its edge. It has no object,
    so its registration starts no pipelines (the events carry the opt-out).

    Who may: the Worker of the connector the source belongs to, or a platform service
    (a pipeline node cutting what it found). A person registers no derived asset here.
    """
    spec = req.derived_from
    assert spec is not None  # noqa: S101 — guaranteed by the request validator
    source = _repository.find_meta_core(ctx.tenant_id, spec.asset_id)
    if in_trash(source):
        raise MediaLakeError(
            f"Source asset {spec.asset_id} not found", error_code="NOT_FOUND", status_code=404
        )
    caller = caller_connector_id(ctx)
    allowed = (
        caller == source.get("connector_id")
        if caller is not None
        else getattr(ctx, "is_service", False) is True
    )
    if not allowed:
        raise ForbiddenError(
            "A derived asset is registered by its source's connector Worker or a platform service"
        )
    if req.storage_location is not None:
        _check_own_source_location(ctx, req, source)
    try:
        derivation = derivation_from(spec.asset_id, spec.model_dump(exclude={"asset_id"}))
    except DerivationInvalid as exc:
        raise MediaLakeError(str(exc), error_code="VALIDATION_ERROR", status_code=400) from exc
    if derivation.origin_rendition:
        derivation = replace(
            derivation,
            origin_rendition=_origin_rendition(
                ctx.tenant_id, spec.asset_id, derivation.origin_rendition["external_id"]
            ),
        )
    if req.classification and req.classification.media_type != source["asset_type"]:
        raise MediaLakeError(
            f"a derived asset is a {source['asset_type']} like its source",
            error_code="VALIDATION_ERROR",
            status_code=400,
        )
    req.suppress_triggers = True

    try:
        return _mint_derived(ctx, req, source, derivation)
    except DerivedClaimHeld:
        pass
    claim = _repository.find_derived_claim(
        ctx.tenant_id, spec.asset_id, rule_id=derivation.rule_id, start=derivation.start
    )
    if claim is None:
        raise MediaLakeError(
            "The derivation was claimed and released under this write; retry",
            error_code="CONFLICT",
            status_code=409,
        )
    if str(claim.get("end")) != derivation.end:
        raise MediaLakeError(
            f"{spec.asset_id} is already cut by rule {derivation.rule_id!r} at "
            f"{derivation.start} as {claim['derived_asset_id']} over "
            f"{claim['start']}-{claim['end']}",
            error_code=DERIVATION_CONFLICT,
            status_code=409,
            details={"assetId": claim["derived_asset_id"]},
        )
    return _derived_answer(
        ctx,
        req,
        {"decision": Decision.NO_OP.value, "assetId": claim["derived_asset_id"]},
        status=200,
    )


def _origin_rendition(tenant_id: str, source_asset_id: str, external_id: str) -> dict:
    """The edge's ``origin_rendition``: the source's rendition of that external id.

    Its representation id is computed (``rep-rend-`` + hash), so it names the rendition
    a later snapshot creates even when the source has none yet; its label is read from
    that rendition when it exists (one ``GetItem``). Recorded once, at mint.
    """
    rep_id = rendition_representation_id(tenant_id, source_asset_id, external_id)
    origin = {"external_id": external_id, "representation_id": rep_id}
    rendition = _repository.get_representation(tenant_id, source_asset_id, rep_id) or {}
    label = (rendition.get("source_rendition") or {}).get("label")
    if isinstance(label, str) and label:
        origin["label"] = label
    return origin


def _derived_answer(ctx, req: RegisterAssetRequest, data: dict, *, status: int) -> Response:
    """The derivation's answer, after attaching the cut's own source location when the
    request carries one (``sourceLocationAttached``: whether this request wrote it)."""
    if req.storage_location is not None:
        data = {
            **data,
            "sourceLocationAttached": _attach_source_location(ctx, req, data["assetId"]),
        }
    return _json(data, status=status, request_id=ctx.correlation_id)


def _check_own_source_location(ctx, req: RegisterAssetRequest, source: dict) -> None:
    """Refuse, before anything is written, a derived asset's own source location that
    could not be attached: another caller, or another store.

    Attached by the source's connector Worker, or by a live-source node acting for
    that connector (``assets.live-sources:write`` with the request's ``connectorId``
    the source's connector)."""
    caller = caller_connector_id(ctx)
    worker = (
        caller is not None and caller == source.get("connector_id") and req.connector_id == caller
    )
    if not worker and live_source_node_connector(ctx, source, req.connector_id) is None:
        raise ForbiddenError(
            "A derived asset's own source is attached only by its connector's Worker "
            "or a live-source node acting for that connector"
        )
    store, _ = parse_source_uri(req.storage_location.uri)
    origin_stores = set()
    for location in _repository.list_locations(ctx.tenant_id, source["asset_id"]):
        if is_source_location(location):
            # Either form names the store: the identity location, or (once the source's
            # renditions are written) a rendition location.
            try:
                origin_stores.add(parse_any_source_uri(str(location.get("uri") or ""))[0])
            except SourceLocationInvalid:
                continue
    if store not in origin_stores:
        raise MediaLakeError(
            "A derived asset's own source must be in its source asset's store",
            error_code="VALIDATION_ERROR",
            status_code=400,
        )
    held = _repository.find_locptr(
        ctx.tenant_id, req.storage_location.provider, req.storage_location.uri
    )
    if held and held.get("asset_id") == source["asset_id"]:
        # The source asset's own Source can never be one of its cuts' (checked before
        # the mint, so a refused request leaves no cut behind).
        raise _source_location_conflict(
            source["asset_id"], "This source is already registered as another asset"
        )


def _source_location_conflict(asset_id: str, message: str) -> MediaLakeError:
    return MediaLakeError(
        message,
        error_code="SOURCE_LOCATION_CONFLICT",
        status_code=409,
        details={"assetId": asset_id},
    )


def _trashed(asset_id: str) -> MediaLakeError:
    return MediaLakeError(
        "This derived asset is in the trash; restore it to give it its own source",
        error_code="SOURCE_ASSET_DELETED",
        status_code=409,
        details={"assetId": asset_id},
    )


def _is_trashed(core: dict | None) -> bool:
    return in_trash(core)


def _attach_source_location(ctx, req: RegisterAssetRequest, asset_id: str) -> bool:
    """Give the derived asset ``asset_id`` its own store Source (``req.storage_location``).

    ``True`` when this request attached it, ``False`` when the asset already holds the
    same uri. The attach writes the derived asset's one rendition directly (``source/original`` + ``proxy/viewing``, ``produced_by.kind: derived_source``, its
    external id the locator's ``flowId``), its identity location and ``LOCPTR``, and
    the core's ``source_renditions`` summary, in one transaction. Afterwards the
    asset's ``source_ref`` names its own Source, so resolve and the per-asset media
    surface play it from there, while its derivation keeps the ``origin`` and range
    (``domain.source_playback``). It publishes only ``AssetSourceRenditionsChanged``, so
    no representation trigger, attribution or knowledge-base sync reacts.

    A different source already on the asset, or the uri held by another asset, is
    ``SOURCE_LOCATION_CONFLICT``; an asset in the trash is ``SOURCE_ASSET_DELETED``.
    """
    loc = req.storage_location
    assert loc is not None  # noqa: S101 — only called with a location
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if _is_trashed(core):
        raise _trashed(asset_id)
    worker = caller_connector_id(ctx)
    if worker is not None:
        if worker != core.get("connector_id"):
            raise ForbiddenError(
                "A derived asset's own source is attached only by its connector's Worker"
            )
        connector_id = worker
    else:
        connector_id = live_source_node_connector(ctx, core, req.connector_id)
        if connector_id is None or not core.get("source_asset_id"):
            raise ForbiddenError(
                "A derived asset's own source is attached only by its connector's Worker "
                "or a live-source node acting for that connector"
            )
    for existing in _repository.list_locations(ctx.tenant_id, asset_id):
        if not is_source_location(existing) or existing.get("rendition_external_id"):
            continue
        try:
            # Only the identity form is a source: a rendition location (its renditions,
            # after a snapshot) shares a component with the identity location.
            parse_source_uri(str(existing.get("uri") or ""))
        except SourceLocationInvalid:
            continue
        if existing.get("uri") == loc.uri:
            return False
        raise _source_location_conflict(asset_id, "This derived asset already has another source")
    held = _repository.find_locptr(ctx.tenant_id, loc.provider, loc.uri)
    if held and held.get("asset_id") != asset_id:
        raise _source_location_conflict(
            str(held.get("asset_id")), "This source is already registered as another asset"
        )
    _, source_ref = parse_source_uri(loc.uri)
    now = utc_iso()
    try:
        representation, component, location, summary = derived_source_rendition_tree(
            req,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            asset_type=core["asset_type"],
            derived_range=core.get("derivation"),
            connector_id=connector_id,
            now_iso=now,
        )
    except ValueError as exc:
        raise MediaLakeError(str(exc), error_code="VALIDATION_ERROR", status_code=400) from exc
    try:
        _repository.attach_source_location_atomic(
            ctx.tenant_id,
            asset_id,
            representation=representation,
            component=component,
            location=location,
            source_ref=source_ref,
            updated_by=ctx.user_id,
            source_renditions=summary,
        )
    except LocptrConflict as exc:
        raise _source_location_conflict(
            asset_id, "This source was registered as another asset meanwhile"
        ) from exc
    except SourceLocationAttachRefused as exc:
        if _is_trashed(_repository.find_meta_core(ctx.tenant_id, asset_id)):
            raise _trashed(asset_id) from exc
        raise _source_location_conflict(
            asset_id, "This derived asset was given a source meanwhile"
        ) from exc
    logger.info(
        "register_asset: derived asset given its own source",
        extra={"asset_id": asset_id, "uri": loc.uri, "connector_id": connector_id},
    )
    rep_id = representation["representation_id"]
    _publish(
        req,
        AssetSourceRenditionsChanged(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            connector_id=connector_id,
            source_ref=source_ref,
            provider="",
            observed_at=now,
            revision=int(summary["revision"]),
            representation_count=1,
            added=[rep_id],
            playing_external_id=summary["playing_external_id"],
            identity_representation_id=rep_id,
        ),
    )
    return True


def _mint_derived(ctx, req: RegisterAssetRequest, source: dict, derivation: Derivation) -> Response:
    asset_id = new_sortable_id()
    now = utc_iso()
    user_id = ctx.user_id
    record = derivation.record()
    core = {
        "asset_id": asset_id,
        "tenant_id": ctx.tenant_id,
        "asset_type": source["asset_type"],
        "title": req.title or default_title(source.get("title"), derivation),
        "status": "active",
        "tags": req.tags,
        "connector_id": source.get("connector_id"),
        "connector_type": source.get("connector_type"),
        "projects": req.projects,
        "source_tags": {},
        "compliance_status": "unvalidated",
        "validation_errors": [],
        # No location yet: its media is its source's until one is added — so it plays
        # from the source it was cut from (``source_ref`` + ``connector_id`` are what the
        # media Lambda hands the connector's read route), over its own timeline.
        "effective_storage_status": "available",
        "source_ref": source.get("source_ref"),
        "source_asset_id": derivation.source_asset_id,
        "derivation": record,
        "created_at": now,
        "created_by": user_id,
        "updated_at": now,
        "updated_by": user_id,
    }
    rel = new_relationship(
        source_asset_id=asset_id,
        target_asset_id=derivation.source_asset_id,
        edge_type=RelationshipType.DERIVED_FROM.value,
        metadata=record,
        user_id=user_id,
    )
    _repository.mint_derived_asset_atomic(
        ctx.tenant_id,
        source_asset_id=derivation.source_asset_id,
        rule_id=derivation.rule_id,
        start=derivation.start,
        end=derivation.end,
        core=core,
        relationship=rel,
    )
    logger.info(
        "register_asset: derived asset minted",
        extra={
            "asset_id": asset_id,
            "source_asset_id": derivation.source_asset_id,
            "rule_id": derivation.rule_id,
            "start": derivation.start,
        },
    )
    _publish(
        req,
        AssetCreated(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            asset_type=source["asset_type"],
            title=core["title"],
            status="active",
            origin="derived",
            created_by=user_id,
        ),
    )
    _publish(
        req,
        AssetRelationshipAdded(
            source_asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            target_asset_id=derivation.source_asset_id,
            type=RelationshipType.DERIVED_FROM.value,
            relationship_id=rel["relationship_id"],
            metadata=record,
            created_by=user_id,
        ),
    )
    return _derived_answer(
        ctx,
        req,
        {
            "decision": Decision.NEW_ASSET.value,
            "assetId": asset_id,
            "relationshipId": rel["relationship_id"],
            "derivation": {**record, "sourceAssetId": derivation.source_asset_id},
        },
        status=201,
    )


@app.post("/assets")
@tracer.capture_method
def register_asset():
    """Run the registration decision rule and act on the derived outcome."""
    ctx = get_current_context()
    req = parse_request_body(app, RegisterAssetRequest)
    if req.suppress_triggers and not ctx.has_permission(SUPPRESS_TRIGGERS_PERMISSION):
        # Checked before anything is written: a refused opt-out must not leave a
        # registered asset whose pipelines then run anyway.
        raise ForbiddenError(
            f"Registering without pipeline triggers requires {SUPPRESS_TRIGGERS_PERMISSION}"
        )
    if declares_rendition(None, req.produced_by.kind if req.produced_by else None):
        # A rendition is written only by the renditions route.
        raise MediaLakeError(
            "A source rendition is registered only by its source's connector "
            "(PUT /assets/{id}/source-renditions)",
            error_code="VALIDATION_ERROR",
            status_code=400,
        )
    if req.derived_from is not None:
        return _register_derived(ctx, req)
    assert req.storage_location is not None  # noqa: S101 — the request validator guarantees it
    if req.storage_location.is_source:
        # A source location belongs to the connector that watches the source: only that
        # connector's Worker may register one, or a caller could bind any connector's
        # read route to an asset of its choosing. A live-source node's narrow
        # alternative covers a DERIVED asset's own store Source only (``derivedFrom``
        # with a location, handled above), never a source asset.
        if is_live_source_node(ctx) and not is_connector_worker_of(ctx, req.connector_id):
            raise ForbiddenError(
                "A live-source node registers a source location only on a derived asset"
            )
        if not is_connector_worker_of(ctx, req.connector_id):
            raise ForbiddenError("A source location is registered only by its connector's Worker")
        # It has no object, so no pipeline can read it: its registration starts none
        # (the events still publish, carrying the opt-out). Decided here, not asked of
        # the caller, so the pipelines:update gate above is not needed for it.
        req.suppress_triggers = True
    incoming_in_progress = req.upload_status == "in_progress"
    if incoming_in_progress:
        # Not the caller's opt-out (so not gated on pipelines:update): the platform's
        # own decision. The object does not exist until the upload completes, so a
        # pipeline started now could only fail reading it. The completion
        # registration publishes normally and the connector's ObjectIngested follows.
        req.suppress_triggers = True
    logger.info(
        "register_asset: received registration request",
        extra={
            "source": req.source,
            "root_id": req.storage_location.root_id,
            "key": req.storage_location.key,
            "connector_id": req.connector_id,
            "has_checksum": req.checksum is not None,
            "dedup_strategy": req.dedup_strategy,
            "suppress_triggers": req.suppress_triggers,
            "upload_status": req.upload_status,
        },
    )

    location = req.storage_location
    # A source location has no storage root: the request validator bound it to its
    # connector, whose Worker alone may register it (checked above).
    root = None if location.is_source else _roots.get(ctx.tenant_id, location.root_id)
    if req.connector_id and not location.is_source:
        # Intake through a connector goes through its storage root: only that root's
        # objects, in its prefix (checked here in any state) …
        refused = _refuse_intake(req, root, new_location=False)
        if refused is not None:
            return refused
    # … and every object registration names a root the tenant has, with a key inside it.
    if not location.is_source:
        location.bind(
            resolve_location(
                root,
                root_id=location.root_id,
                key=location.key,
                object_version_id=location.object_version_id,
            )
        )

    _t = time.perf_counter()
    loc_hit = _repository.find_by_location(ctx.tenant_id, location.provider, location.uri)
    logger.debug(
        "register_asset: find_by_location complete",
        extra={"found": loc_hit is not None, "ms": round((time.perf_counter() - _t) * 1000, 1)},
    )
    if req.connector_id and loc_hit is None and not location.is_source:
        # A new Location also needs the root to accept intake.
        refused = _refuse_intake(req, root, new_location=True)
        if refused is not None:
            return refused
    if loc_hit and loc_hit.get("pending_review"):
        # A quarantined duplicate-review candidate holds this uri — idempotent no_op
        # (re-ingest during the pending window never creates a second candidate).
        logger.info("register_asset: uri held by a pending duplicate-review candidate; no_op")
        return _json(
            {"decision": "no_op", "pendingReview": True},
            status=200,
            request_id=ctx.correlation_id,
        )
    incoming_hash = req.checksum.value if req.checksum else None

    hits: list = []
    if incoming_hash:
        _t = time.perf_counter()
        hits = _repository.find_components_by_hash(
            ctx.tenant_id, req.checksum.algorithm, incoming_hash
        )
        logger.debug(
            "register_asset: find_components_by_hash complete",
            extra={"hits": len(hits), "ms": round((time.perf_counter() - _t) * 1000, 1)},
        )

    result = registration_decision(
        location_hit=loc_hit,
        hash_hits=[],
        object_tags=req.object_tags,
        grouping=req.classification.grouping,
        incoming_hash=incoming_hash,
        incoming_size=req.size,
        # A hashless registration of a known uri is decided by size first, so it needs
        # the size of the bytes it would replace (hashed location or not).
        prior_size=(
            _registered_size(ctx.tenant_id, loc_hit)
            if incoming_hash
            else _component_size(ctx.tenant_id, loc_hit)
        ),
        incoming_object_version_id=req.storage_location.object_version_id,
        incoming_sequencer=getattr(req, "sequencer", None),
        version_of=_version_link(ctx, req),
        checksum_unavailable=req.checksum_unavailable,
        incoming_in_progress=incoming_in_progress,
        **_decision_metadata(req),
    )
    logger.info("register_asset: decision resolved", extra={"decision": result.decision.value})

    if result.decision == Decision.UPLOAD_FINALIZED:
        return _finalize_upload(ctx, req, result.context["location"], incoming_hash)

    if result.decision == Decision.HASH_PENDING and loc_hit is not None:
        # Nothing written and nothing published: the adapter computes the CRC64NVME and
        # registers this event again with it (hashless versions).
        logger.info(
            "register_asset: hashless version deferred until its checksum is computed",
            extra={
                "uri": req.storage_location.uri,
                "object_version_id": req.storage_location.object_version_id,
                "prior_hashed": result.context.get("prior_hashed"),
            },
        )
        return _json(
            {
                "decision": Decision.HASH_PENDING.value,
                "assetId": loc_hit["PK"].split("#ASSET#", 1)[1],
                "priorObjectVersionId": result.context.get("prior_object_version_id"),
                "priorHashed": bool(result.context.get("prior_hashed")),
            },
            status=200,
            request_id=ctx.correlation_id,
        )

    if result.decision == Decision.NEW_ASSET:
        try:
            if hits:
                # Any content-hash hit on a new_asset resolves via the two-scope dedup
                # rule: scope-appropriate strategy, absent config → link_and_review.
                return _handle_dedup_match(ctx, req, hits)

            # First-of-its-content mint — claim the content (the HASHCLAIM guard).
            ids = _mint_and_emit(ctx, req)
            return _json(
                {
                    "decision": "new_asset",
                    "assetId": ids["asset_id"],
                    "representationId": ids["representation_id"],
                    "componentId": ids["component_id"],
                    "locationId": ids["location_id"],
                    # The version the intake adapter pins the pipelines it starts to
                    #: 1, or k + 1 after k imported older S3 versions.
                    "versionId": ids["version_id"],
                    "historyVersions": ids.get("history_versions", 0),
                },
                status=201,
                request_id=ctx.correlation_id,
            )
        except LocptrConflict:
            # A concurrent registration committed the LOCPTR (same key) between read and mint.
            return _resolve_after_conflict(ctx, req)
        except HashclaimConflict:
            # A concurrent registration claimed this content (same connector) first.
            return _resolve_after_content_race(ctx, req)

    if result.decision == Decision.NEW_VERSION:
        return _apply_new_version(
            ctx,
            req,
            result.context["location"],
            incoming_hash,
            prior_restorable=result.context.get("prior_restorable", True),
        )

    if result.decision == Decision.VERSION_OF:
        _require_link_in_root(ctx, req, result.context.get("asset_id"))
        return _apply_claimed_version(ctx, req, result.context, incoming_hash)

    if result.decision == Decision.LINK_AS_VERSION:
        _require_link_in_root(ctx, req, result.context.get("asset_id"))
        return _apply_link_as_version(ctx, req, result.context)

    if result.decision == Decision.DERIVATIVE:
        target = result.context.get("asset_id")
        if not target or _repository.find_meta_core(ctx.tenant_id, target) is None:
            raise NotFoundError(f"derivative target asset {target} not found")
        # ``"derived"`` was a bare type, which is not a registered
        # ``type/subtype`` and does not parse — every derivative attach without an
        # explicit purpose tag 400'd on it.
        purposes = (
            [result.context["purpose"]]
            if result.context.get("purpose")
            else list(DEFAULT_ATTACHED_PURPOSES)
        )
        rep_req = asset_request_to_representation(
            req, purposes=purposes, derived_from=parse_derived_from(result.context["derived_from"])
        )
        attach_provenance = _connector_provenance(req, ctx.tenant_id)
        res = register_representation(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=target,
            req=rep_req,
            user_id=ctx.user_id,
            provenance=attach_provenance,
        )
        _mint_attached_locptr(ctx, req, res, incoming_hash)
        _publish(
            req,
            RepresentationRegistered(
                asset_id=target,
                tenant_id=ctx.tenant_id,
                representation_id=res["representation_id"],
                purposes=purposes,
                structure=rep_req.structure,
                version_id=res["version_id"],
                size_bytes=rep_req.size_bytes,
                derived_from=rep_req.derived_from.stored() if rep_req.derived_from else None,
                components=res["components"],
                origin=f"{req.source}_run",
                produced_by=(req.produced_by.to_event_dict() if req.produced_by else {}),
                provenance=attach_provenance,
            ),
        )
        return _json(
            {
                "decision": "derived_representation",
                "assetId": target,
                "representationId": res["representation_id"],
            },
            status=201,
            request_id=ctx.correlation_id,
        )

    if result.decision == Decision.RECONCILE:
        target = result.context.get("asset_id")
        if not target or _repository.find_meta_core(ctx.tenant_id, target) is None:
            raise NotFoundError(f"reconcile target asset {target} not found")
        rep_id_claim = result.context.get("representation_id")
        if rep_id_claim:
            rows = _repository.get_representation_subtree(ctx.tenant_id, target, rep_id_claim)
            comps = [r for r in rows if r.get("entity_type") == "component"]
            if not comps:
                raise NotFoundError(
                    f"claimed representation {rep_id_claim} has no component to reconcile"
                )
            comp_id = comps[0]["component_id"]
            loc_id = f"loc-{new_id()[:8]}"
            _repository.put_location(
                ctx.tenant_id,
                target,
                rep_id_claim,
                comp_id,
                {
                    "location_id": loc_id,
                    "component_id": comp_id,
                    **location_fields(req.storage_location),
                    "content_hash": incoming_hash,
                    "storage_class": req.storage_location.storage_class or "STANDARD",
                    "storage_status": "available",
                    "connector_id": req.connector_id,
                },
            )
            _publish(
                req,
                ComponentLocationAdded(
                    asset_id=target,
                    tenant_id=ctx.tenant_id,
                    representation_id=rep_id_claim,
                    component_id=comp_id,
                    location_id=loc_id,
                    root_id=req.storage_location.root_id,
                    key=req.storage_location.key,
                    uri=req.storage_location.uri,
                    origin=f"{req.source}_run",
                ),
            )
            return _json(
                {
                    "decision": "reconciled",
                    "assetId": target,
                    "representationId": rep_id_claim,
                    "componentId": comp_id,
                    "locationId": loc_id,
                },
                status=200,
                request_id=ctx.correlation_id,
            )
        # additive: add a new Representation to the claimed asset
        # ``"source"`` was a bare type and did not parse either. Nor would
        # ``source/original`` be right: that means the bytes exactly as this asset
        # was ingested, and the asset already has them — this is another copy.
        purposes = (
            [result.context["purpose"]]
            if result.context.get("purpose")
            else list(DEFAULT_ATTACHED_PURPOSES)
        )
        rep_req = asset_request_to_representation(req, purposes=purposes)
        attach_provenance = _connector_provenance(req, ctx.tenant_id)
        res = register_representation(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=target,
            req=rep_req,
            user_id=ctx.user_id,
            provenance=attach_provenance,
        )
        _mint_attached_locptr(ctx, req, res, incoming_hash)
        _publish(
            req,
            RepresentationRegistered(
                asset_id=target,
                tenant_id=ctx.tenant_id,
                representation_id=res["representation_id"],
                purposes=purposes,
                structure=rep_req.structure,
                version_id=res["version_id"],
                size_bytes=rep_req.size_bytes,
                components=res["components"],
                origin=f"{req.source}_run",
                produced_by=(req.produced_by.to_event_dict() if req.produced_by else {}),
                provenance=attach_provenance,
            ),
        )
        return _json(
            {
                "decision": "reconciled",
                "assetId": target,
                "representationId": res["representation_id"],
            },
            status=201,
            request_id=ctx.correlation_id,
        )

    if result.decision == Decision.TOUCHED and loc_hit is not None and loc_hit.get("location_id"):
        # Same bytes seen again: point the Location at the newest S3 version and
        # move the last-seen fields. No version, no event. Then carry on as a no_op
        # (a hash the location lacked is still attached, storage class reconciled).
        _repository.record_touch(
            ctx.tenant_id,
            asset_id=loc_hit["PK"].split("#ASSET#", 1)[1],
            rep_id=loc_hit["representation_id"],
            comp_id=loc_hit["component_id"],
            loc_id=loc_hit["location_id"],
            version_fields=location_version_fields(
                loc_hit,
                object_version_id=req.storage_location.object_version_id,
                sequencer=getattr(req, "sequencer", None),
                **_s3_metadata_fields(req),
            ),
            seen_at=utc_iso(),
        )
    if result.decision == Decision.LATE_VERSION and loc_hit is not None:
        return _apply_late_version(ctx, req, loc_hit, incoming_hash)

    # NO_OP — known storage_uri with unchanged bytes (idempotent re-ingest).
    if req.storage_location.is_source and loc_hit is not None:
        return _source_no_op(ctx, req, loc_hit)
    #
    # A location registered without a hash gets the incoming one here (rule 4a), so the
    # next re-ingest has something to compare against — before this every overwrite of
    # such an object was a no_op and the catalog kept the old bytes.
    imported_history = _import_history_for_known(ctx, req, loc_hit)
    hash_attached: dict = {}
    if result.context.pop("attach_history_hash", False) and loc_hit is not None and req.checksum:
        attached_to = attach_version_hash(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=loc_hit["PK"].split("#ASSET#", 1)[1],
            rep_id=loc_hit["representation_id"],
            object_version_id=str(req.storage_location.object_version_id),
            content_hash=req.checksum.value,
            checksum_algorithm=req.checksum.algorithm,
        )
        restored_from = (
            stamp_late_hash(
                _repository,
                tenant_id=ctx.tenant_id,
                asset_id=loc_hit["PK"].split("#ASSET#", 1)[1],
                rep_id=loc_hit["representation_id"],
                version_id=attached_to,
            )
            if attached_to
            else None
        )
        hash_attached = {
            "hashAttached": attached_to is not None,
            "versionId": attached_to,
            **({"restoredFrom": restored_from} if restored_from else {}),
        }
    if result.context.pop("attach_hash", False) and loc_hit is not None and req.checksum:
        attached = _repository.attach_content_hash(
            ctx.tenant_id,
            asset_id=loc_hit["PK"].split("#ASSET#", 1)[1],
            rep_id=loc_hit["representation_id"],
            comp_id=loc_hit["component_id"],
            loc_id=loc_hit["location_id"],
            provider=req.storage_location.provider,
            uri=req.storage_location.uri,
            content_hash=req.checksum.value,
            checksum_algorithm=req.checksum.algorithm,
        )
        # The current version row records the hash too, and a restore's hashless copy
        # is matched to the version it brought back.
        restored_from = None
        if attached:
            restored_from = stamp_late_hash(
                _repository,
                tenant_id=ctx.tenant_id,
                asset_id=loc_hit["PK"].split("#ASSET#", 1)[1],
                rep_id=loc_hit["representation_id"],
            )
        # Present only when an attach was attempted, so every other no_op answers
        # exactly as before.
        hash_attached = {
            "hashAttached": attached,
            **({"restoredFrom": restored_from} if restored_from else {}),
        }
        logger.info(
            "register_asset: content hash attached to a hashless location",
            extra={"attached": attached, "uri": req.storage_location.uri},
        )
    if imported_history:
        hash_attached = {**hash_attached, "historyVersions": len(imported_history)}
    # Reconcile storage-class drift: an immediate `copy-object --storage-class` change emits
    # 'Object Created' (reason CopyObject), NOT 'Object Storage Class Changed' (only S3
    # Lifecycle transitions emit that). So the sole signal that the object's class changed is
    # the storageClass the intake adapter HeadObject'd. If it differs from the Location's
    # current class, patch it and roll up effective_storage_class.
    incoming_class = req.storage_location.storage_class or "STANDARD"
    prior_class = (loc_hit or {}).get("storage_class") or "STANDARD"
    # An in-progress upload describes bytes that have not landed, so its storage class
    # says nothing about the object at this uri today.
    if loc_hit is not None and incoming_class != prior_class and not incoming_in_progress:
        reconciled_asset_id = loc_hit["PK"].split("#ASSET#", 1)[1]
        rep_id = loc_hit["representation_id"]
        _repository.update_location(
            ctx.tenant_id,
            reconciled_asset_id,
            rep_id,
            loc_hit["component_id"],
            loc_hit["location_id"],
            {"storage_class": incoming_class, "updated_at": utc_iso()},
        )
        rollup = recompute_effective_storage(
            _repository, tenant_id=ctx.tenant_id, asset_id=reconciled_asset_id
        )
        _publish(
            req,
            EffectiveStorageClassChanged(
                asset_id=reconciled_asset_id,
                tenant_id=ctx.tenant_id,
                representation_id=rep_id,
                asset_effective_storage_class=rollup["asset_class"],
                asset_effective_storage_status=rollup["asset_status"],
                representation_effective_storage_class=rollup["rep_effective"].get(rep_id),
                triggering_location_id=loc_hit["location_id"],
            ),
        )
        return _json(
            {
                "decision": "storage_class_reconciled",
                "assetId": reconciled_asset_id,
                "locationId": loc_hit["location_id"],
                "priorStorageClass": prior_class,
                "storageClass": incoming_class,
                "assetEffectiveStorageClass": rollup["asset_class"],
                **hash_attached,
            },
            status=200,
            request_id=ctx.correlation_id,
        )
    return _json(
        {"decision": result.decision.value, **result.context, **hash_attached},
        status=200,
        request_id=ctx.correlation_id,
    )
