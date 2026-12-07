"""PATCH/GET /assets/<asset_id>/metadata — schema-scoped metadata.

ONE write route, two body forms (namespace ALWAYS in the body — never the path):

* **User patch** (schema-scoped): top-level keys are applied schema/namespace
  ids. Validation runs in-process; on success the merged metadata + recomputed
  ``complianceStatus``/``validationErrors`` are stored (200), on failure the
  change is rejected with 422 ``ASSET_VALIDATION_FAILED``.
* **System write envelope** (the sanctioned pipeline-node path via
  ``MetadataWriteClient``): ``{"namespace": str, "value": dict,
  "createdByRunId"?, "generatedBy"?, "confidence"?, "complianceStatus"?,
  "writeModeOverride"?}``. Routed to ``record_system_namespace_write``
  (REPLACE semantics, run provenance stamped, gate applied). The producing
  run's TRUE test/draft mode is verified server-side from the run record
  (the pipeline trust boundary) — unverified/test/draft
  runs are forced ``candidate``.

The two forms are structurally disjoint: a user patch maps namespace ids to
value *objects*, while the envelope's ``namespace`` key holds a *string*.

Reads: GET returns the mirror values plus per-namespace version
metadata (``namespaces`` list) assembled by ``resolve_metadata_read``;
GET ``…/metadata/<ns>/versions`` pages a namespace's MetaVersion history
newest-first. User metadata keys/values ride behind ``preserve_keys`` so they
round-trip byte-faithfully (never camelCased).
"""

import json
import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,
    NotFoundError,
)
from domain.base_metadata import BaseMetadataInvalid
from domain.events import KEEP_NULL, make_metadata_event
from domain.metadata_enforcement import (
    MAX_CORE_ITEM_BYTES,
    MetadataGrantDenied,
    MetadataTooLarge,
    assert_write_grant,
    has_pipeline_authority,
    serialized_size,
)
from domain.metadata_events import contract_compliance, user_write_events
from domain.metadata_service import (
    DistinctPromoterRequired,
    NonVersionedDryRunRejected,
    UnresolvedNamespaceReference,
    WriteModeOverrideDenied,
    apply_metadata_patch,
    assert_namespace_resolved,
    derive_typed_actor,
    diff_namespace_versions,
    project_version_record,
    record_system_namespace_write,
    repoint_production,
    resolve_metadata_read,
)
from domain.models import ComplianceStatus
from domain.pipeline_write_targets import (
    UndeclaredWriteTargetError,
    assert_envelope_target_declared,
)
from handler import app, tracer
from infra.execution_verifier import PipelineExecutionVerifier
from infra.namespace_config_resolver import NamespaceConfigWriteModeResolver
from infra.repositories import AssetRepository, WriteConflict
from infra.schema_validator_adapter import CompiledSchemaValidator

from shared_utilities import (
    decode_cursor,
    encode_cursor,
    get_current_context,
    json_response,
    paginated_response,
)
from shared_utilities import provenance as provenance_contract
from shared_utilities.agent_runs import verified_agent_run_for
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ConflictError, PayloadTooLargeError
from shared_utilities.metadata_grants_resolution import resolve_effective_grants
from shared_utilities.pagination import parse_page_size
from shared_utilities.time_utils import utc_iso

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_execution_verifier = PipelineExecutionVerifier()
# The real compiled-schema validator replaces the permissive default on
# the user-patch path. It reads each pinned block major's artifact from the Schema
# Service. Module-level so its lazily built HTTP client survives warm invocations.
_validator = CompiledSchemaValidator()
# The namespace-config resolver replaces the SchemaBindingWriteModeResolver
# default — the write-mode gate config now comes from the Schema Service NAMESPACE
# record (short-TTL cached, fail-closed taxonomy). Module-level so the ≤60s TTL
# cache survives across warm invocations.
logger = Logger(child=True)
_write_mode_resolver = NamespaceConfigWriteModeResolver()

_MAX_PAGE_SIZE = 100
_DEFAULT_PAGE_SIZE = 20
#: A metadata write body larger than this is refused before parsing.
MAX_BODY_BYTES = 1024 * 1024
#: Budget for one versions page. A version can hold up to 256 KiB, so 100 of
#: them would pass Lambda's 6 MB response limit; a page stops short of this and
#: the cursor resumes after the last row returned.
_VERSIONS_PAGE_BYTES = 4 * 1024 * 1024

# Metadata grants that let a caller READ version VALUES via the diff:
# reviewers see what they promote, so write/promote/rollback each qualify.
_DIFF_VALUE_ACTIONS = ("write", "promote", "rollback")


def _caller_grants(ctx):
    """Resolve the caller's effective metadata grants (with truncation fallback).

    Uses the authorizer-injected ``metadata_grants`` verbatim when present; falls
    back to a direct permissions-store read when the field was budget-truncated
    to empty (the context-budget escape hatch).
    """
    return resolve_effective_grants(ctx)


def _capabilities_by_namespace(applied_schemas: list, patch: dict) -> dict:
    """Per-namespace capability blocks for the patched namespaces.

    Reads the ``x-medialake-capabilities`` block off each pinned namespace's
    resolved artifact via the validator — no extra Schema call — so the
    editability floor is enforced without a second resolve.
    """
    caps: dict[str, dict] = {}
    for namespace in patch:
        block = _validator.capabilities_for(applied_schemas, namespace)
        if block:
            caps[namespace] = block
    return caps


def _is_system_envelope(body: dict) -> bool:
    """True when the body is the sanctioned system-write envelope."""
    return isinstance(body.get("namespace"), str) and isinstance(body.get("value"), dict)


def _validation_error_response(validation_errors: list) -> Response:
    """422 ASSET_VALIDATION_FAILED — the shared reject shape (nothing persists)."""
    error = {
        "code": "ASSET_VALIDATION_FAILED",
        "message": "Metadata failed in-process schema validation",
        "complianceStatus": ComplianceStatus.NON_COMPLIANT.value,
        "validationErrors": validation_errors,
    }
    return Response(
        status_code=422,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"error": error}, default=str),
    )


def _forbidden_response(message: str) -> Response:
    """403 FORBIDDEN — grant/confused-deputy denial (nothing persists)."""
    return Response(
        status_code=403,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"error": {"code": "FORBIDDEN", "message": message}}, default=str),
    )


def _system_write(asset_id: str, body: dict, core: dict):
    """The node/system write branch — E1 engine, pipeline trust boundary.

    Enforcement, before any persistence:

    * **declared write targets** — the envelope may only target a namespace the
      pipeline actually declared (``declaredWriteTargets``); an undeclared target
      is rejected 403 (confused-deputy guard). A ``None`` declared set (manual /
      legacy system write) is not enforced here — the run-provenance trust
      boundary + the manual-write grant gate below govern it.
    * **grant gate** — the CALLER's ``write`` grant for the namespace
      is required (403 otherwise) unless the call has pipeline authority: a
      service principal writing for a run the Pipelines service verified
      (:func:`has_pipeline_authority`). ``declaredWriteTargets`` narrows a
      pipeline write but never stands in for the grant.
    * **value validation** — the envelope's ``value`` is schema-validated exactly
      like a user patch; a violating payload is rejected 422, never recorded.
    """
    ctx = get_current_context()

    namespace = body["namespace"]
    value = body["value"]
    created_by_run_id = body.get("createdByRunId") or None
    # Writer-reported confidence feeds the gate's threshold, so only a writer can
    # report it: a pipeline node or other service. From a user or API key it is
    # ignored, and a namespace with a threshold then holds the write.
    confidence = body.get("confidence")
    if confidence is not None and getattr(ctx, "principal_type", "user") == "service":
        confidence = float(confidence)
    else:
        confidence = None
    write_mode_override = body.get("writeModeOverride")
    # Generation contributions of an AI-produced value, forwarded by the writing
    # node from the Models Service result (the contract list; a legacy single
    # ``generatedBy`` block is accepted as an identities-only contribution).
    # Provenance only — no effect on the gate. Only a run can have been produced
    # by a model: a manual envelope (no run id) is a person or API key, and its
    # contributions would be self-attribution — stamp_for_write drops them.
    contributions = body.get("contributions")
    legacy_generated_by = body.get("generatedBy")
    # The pipeline's declared metadata write targets. Present on the
    # sanctioned pipeline-node envelope; absent on manual/legacy system writes.
    declared_targets = body.get("declaredWriteTargets")

    # Reject an envelope targeting a namespace the pipeline never
    # declared — a grant-poor user cannot launder a write through a pipeline
    # they can merely trigger. Nothing is recorded.
    try:
        assert_envelope_target_declared(namespace, declared_targets)
    except UndeclaredWriteTargetError as exc:
        return _forbidden_response(str(exc))

    # Trust boundary: resolve the producing run's TRUE mode from
    # the run record. Unverified / test / draft → forced candidate. Resolved
    # here (before persistence) so the manual-envelope grant gate below can key
    # off whether the run's provenance actually verified.
    provenance_verified = None
    force_candidate = False
    # The producing execution, captured from the verification the gate already
    # performs (no extra call). Stamped on the version so readers can attribute
    # the write to a friendly pipeline name instead of a node-run UUID.
    execution_id: str | None = None
    writer_run: dict | None = None
    if created_by_run_id:
        verification = _execution_verifier.verify(ctx.tenant_id, created_by_run_id)
        provenance_verified = verification.verified
        force_candidate = not verification.production_eligible
        execution_id = verification.execution_id
        writer_run = verification.writer_run

    # Only the pipeline's own signed call for a verified run carries
    # pipeline authority. Every other envelope — no run, an unverified run, or a
    # user/API-key caller replaying a run id or naming its own
    # ``declaredWriteTargets`` — must clear the CALLER's write grant, exactly like
    # a direct API write. Nothing is recorded on denial.
    pipeline_authority = has_pipeline_authority(
        principal_type=getattr(ctx, "principal_type", "user"),
        run_id=created_by_run_id,
        provenance_verified=provenance_verified,
    )
    if not pipeline_authority:
        try:
            assert_write_grant(
                _caller_grants(ctx),
                namespace,
                grant_tenant_id=ctx.tenant_id,
                resource_tenant_id=ctx.tenant_id,
                scope="asset",
            )
        except MetadataGrantDenied as exc:
            return _forbidden_response(str(exc))

    # System-envelope values are schema-validated exactly like a user
    # patch. Compose the schema-scoped shape ({namespace: value}) so the same
    # compiled-schema validator runs; a violation is 422, nothing persists.
    status, validation_errors = _validator.validate(core.get("schemas", []), {namespace: value})
    if status == ComplianceStatus.NON_COMPLIANT:
        return _validation_error_response(validation_errors)

    # R6: typed actor from the AUTHENTICATED context — a body can never assert
    # who is writing (`producedBy`/`createdByRunId` contribute run provenance
    # only, and the run id itself was verified above).
    created_by_type, principal = derive_typed_actor(
        principal_type=getattr(ctx, "principal_type", "user"),
        principal_id=getattr(ctx, "principal_id", "") or "",
        user_id=ctx.user_id or "",
        run_id=created_by_run_id,
    )
    now = utc_iso()
    # The ONE provenance stamp of this version (contract `provenance`).
    provenance = provenance_contract.stamp_for_write(
        principal_type=getattr(ctx, "principal_type", "user"),
        principal_id=getattr(ctx, "principal_id", "") or "",
        user_id=ctx.user_id or "",
        run_id=created_by_run_id,
        verified_writer_run=writer_run,
        contributions=contributions if isinstance(contributions, list) else None,
        legacy_generated_by=legacy_generated_by,
        written_at=now,
        verified_agent_run=(
            None
            if created_by_run_id
            else verified_agent_run_for(ctx, source_service="asset-service")
        ),
    )
    try:
        result = record_system_namespace_write(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            namespace=namespace,
            value=value,
            principal=principal,
            created_by_type=created_by_type,
            run_id=created_by_run_id,
            execution_id=execution_id,
            provenance=provenance,
            confidence=confidence,
            force_candidate=force_candidate,
            write_mode_override=write_mode_override,
            # A loosening override needs the caller's `promote` grant, read only
            # when asked; the same rule as the segment write path.
            override_grants=lambda: _caller_grants(ctx),
            write_mode_resolver=_write_mode_resolver,
        )
    except WriteModeOverrideDenied as exc:
        if exc.unresolvable:
            logger.warning(
                "Could not resolve grants for a writeModeOverride; refusing to loosen",
                exc_info=True,
                extra={"namespace": namespace, "requested_override": write_mode_override},
            )
        return _forbidden_response(str(exc))
    except MetadataTooLarge as exc:
        raise PayloadTooLargeError(str(exc)) from exc
    except BaseMetadataInvalid as exc:
        # descriptive.base has a fixed model; a pipeline value that breaks it is 422.
        return _validation_error_response(exc.errors)
    except NonVersionedDryRunRejected as exc:
        # A dry-run/test write has no candidate slot on a
        # non-versioned namespace — reject 422, nothing recorded.
        return _validation_error_response(
            [{"field": exc.namespace, "rule": "versioning_disabled", "message": str(exc)}]
        )
    except UnresolvedNamespaceReference as exc:
        # An unresolved '{{ref:...}}' target — reject 422, nothing recorded.
        # Ahead of the ValueError arm on purpose: this is not a missing asset.
        return _validation_error_response(
            [
                {
                    "field": exc.namespace,
                    "rule": "namespace_unresolved_reference",
                    "message": str(exc),
                }
            ]
        )
    except WriteConflict as exc:
        # A lost race is retryable, not "not found".
        raise ConflictError(str(exc)) from exc
    except ValueError as exc:
        raise NotFoundError(str(exc)) from exc

    # Contract-shaped events (contracts/events/) — the scope owner emits them,
    # never the pipeline. Lineage joins on created_by_run_id == node_run_id.
    written_detail = {
        "tenant_id": ctx.tenant_id,
        "scope": "asset",
        "grain": "whole",
        "resource_id": asset_id,
        "asset_id": asset_id,
        "namespace": namespace,
        "meta_version": result["version"],
        "alias": result["state"],
        "compliance_status": contract_compliance(result["compliance_status"]),
        "confidence": confidence,
        "created_by_run_id": created_by_run_id,
        "created_by": None if created_by_run_id else principal,
        # The four-value actor type rides the event; the two-value
        # actor below is a projection of it, not a second vocabulary.
        "created_by_type": created_by_type,
        "provenance_verified": provenance_verified,
        # The producing execution and the prompt/model attribution, identifiers
        # only. The lineage projector keys PromptVersion/Model edges off these;
        # without them the graph knew a run wrote the version but not what the
        # run asked a model to do.
        "execution_id": execution_id,
        "provenance": provenance,
        "gate_reason": result["gate_reason"],
        # Mark non-versioned simple writes so Activity never treats
        # the absence of a MetaVersion as a lost write.
        "versioned": result.get("versioned", True),
        "at": now,
    }
    publish_event(make_metadata_event("written", written_detail))
    # A non-versioned simple write advances the mirror but has no alias to move,
    # so it emits only the "written" event (never alias_moved). Nor does a version
    # a newer write superseded before its alias could move: production names the
    # newer one, which announced itself.
    if (
        result["state"] == "production"
        and result.get("versioned", True)
        and not result.get("superseded")
    ):
        # {workflow|human} is a PROJECTION of created_by_type.
        actor = (
            {"type": "workflow", "id": created_by_run_id, "run_id": created_by_run_id}
            if created_by_type == "workflow"
            else {"type": "human", "id": principal, "principal_type": created_by_type}
        )
        publish_event(
            make_metadata_event(
                "alias_moved",
                {
                    "tenant_id": ctx.tenant_id,
                    "scope": "asset",
                    "grain": "whole",
                    "resource_id": asset_id,
                    "asset_id": asset_id,
                    "namespace": namespace,
                    "alias": "production",
                    "action": "promoted",
                    "from_version": (
                        result["from_version"]
                        if result.get("from_version") is not None
                        else KEEP_NULL
                    ),
                    "to_version": result["version"],
                    "actor": actor,
                    "reason": result["gate_reason"],
                    "at": now,
                },
            )
        )

    return json_response(
        data={
            "assetId": asset_id,
            "namespace": namespace,
            "metaVersion": result["version"],
            "alias": result["state"],
            "complianceStatus": result["compliance_status"],
            "validationErrors": [],
            "effectiveWriteMode": result["effective_write_mode"],
            "gateReason": result["gate_reason"],
            "provenanceVerified": provenance_verified,
            "versioned": result.get("versioned", True),
        }
    )


@app.patch("/assets/<asset_id>/metadata")
@tracer.capture_method
def update_metadata(asset_id: str):
    """Validate + persist a metadata write (user patch or system envelope)."""
    ctx = get_current_context()

    # Cheap guard before parsing: no body this large can fit the per-asset
    # metadata budget, so refuse it without decoding.
    raw_body = app.current_event.body or ""
    if len(raw_body.encode("utf-8", errors="ignore")) > MAX_BODY_BYTES:
        raise PayloadTooLargeError(
            f"Request body exceeds {MAX_BODY_BYTES} bytes; an asset's metadata is limited to "
            f"{MAX_CORE_ITEM_BYTES} bytes across all namespaces."
        )
    body = app.current_event.json_body
    if not body or not isinstance(body, dict):
        raise BadRequestError("Request body must be a schema-scoped JSON object")

    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    # Request-shape check, ahead of BOTH forms and ahead of the grant gates: a
    # namespace that is still a '{{ref:...}}' template placeholder is a malformed
    # request, not an authorization question. Left to the domain guard alone, a
    # manual write got "Principal lacks the 'write' metadata grant for namespace
    # '{{ref:schema.transcript.summary}}'" — true, but it sends the reader to the
    # permissions model instead of to the unresolved reference. The domain guard
    # stays as the backstop for callers that do not come through this route.
    targeted = [body["namespace"]] if _is_system_envelope(body) else list(body)
    for namespace in targeted:
        if not isinstance(namespace, str):
            continue
        try:
            assert_namespace_resolved(namespace)
        except UnresolvedNamespaceReference as exc:
            return _validation_error_response(
                [
                    {
                        "field": exc.namespace,
                        "rule": "namespace_unresolved_reference",
                        "message": str(exc),
                    }
                ]
            )

    if _is_system_envelope(body):
        return _system_write(asset_id, body, core)

    # The user-patch form runs the four-step enforcement order
    # (validate → editability → grants → gate) server-side. Resolve the caller's
    # grants + the per-namespace capability blocks so the domain enforces
    # editability floors + write grants before the gate.
    applied_schemas = core.get("schemas", [])
    try:
        result = apply_metadata_patch(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            patch=body,
            user_id=ctx.user_id,
            # R6: an api_key/service principal making a user-form patch is
            # attributed as itself, not as a user.
            created_by_type=getattr(ctx, "principal_type", "user"),
            validator=_validator,
            write_mode_resolver=_write_mode_resolver,
            grants=_caller_grants(ctx),
            resource_tenant_id=ctx.tenant_id,
            grant_tenant_id=ctx.tenant_id,
            capabilities_by_namespace=_capabilities_by_namespace(applied_schemas, body),
            scope="asset",
        )
    except MetadataGrantDenied as exc:
        return _forbidden_response(str(exc))
    except MetadataTooLarge as exc:
        raise PayloadTooLargeError(str(exc)) from exc
    except WriteConflict as exc:
        # Allocation lost every retry: retryable 409, not a bare 400.
        raise ConflictError(str(exc)) from exc
    except UnresolvedNamespaceReference as exc:
        return _validation_error_response(
            [
                {
                    "field": exc.namespace,
                    "rule": "namespace_unresolved_reference",
                    "message": str(exc),
                }
            ]
        )

    if not result.ok:
        return _validation_error_response(result.validation_errors)

    # Contract-shaped events per production-advanced namespace (a candidate-held
    # patch is not announced: search projects production only). A versioned
    # namespace that landed at production also announces its alias move, as a
    # system write does; metadata-trigger and asset-conditions-trigger metadata
    # conditions listen on MetadataAliasUpdated.
    for event in user_write_events(
        tenant_id=ctx.tenant_id,
        asset_id=asset_id,
        user_id=ctx.user_id,
        principal_type=getattr(ctx, "principal_type", None),
        compliance_status=result.compliance_status.value,
        results=result.results or [],
        at=utc_iso(),
    ):
        publish_event(event)

    return json_response(
        data={
            "assetId": asset_id,
            "complianceStatus": result.compliance_status.value,
            "results": result.results,
        }
    )


@app.get("/assets/<asset_id>/metadata")
@tracer.capture_method
def get_metadata(asset_id: str):
    """Return per-namespace metadata values + version metadata (one call)."""
    ctx = get_current_context()
    read = resolve_metadata_read(_repository, tenant_id=ctx.tenant_id, asset_id=asset_id)
    if read is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    # ``metadata`` values are user data — keys must round-trip verbatim.
    return json_response(data=read, preserve_keys=frozenset({"metadata", "value"}))


@app.get("/assets/<asset_id>/metadata/<ns>/versions")
@tracer.capture_method
def list_metadata_versions(asset_id: str, ns: str):
    """A namespace's MetaVersion history, newest-first, cursor-paginated.

    Offset cursor by design: ``VERSION#{n}`` SKs sort lexically (10 < 2), so
    server-side SK pagination would misorder history — versions are read
    (bounded per namespace), numerically sorted, reversed, and sliced.
    """
    ctx = get_current_context()
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    params = app.current_event.query_string_parameters or {}
    limit = parse_page_size(
        params, "limit", "pageSize", default=_DEFAULT_PAGE_SIZE, maximum=_MAX_PAGE_SIZE
    )
    cursor_param = params.get("cursor")
    offset = int((decode_cursor(cursor_param) or {}).get("o", 0)) if cursor_param else 0

    rows = _repository.list_meta_versions(ctx.tenant_id, asset_id, ns)
    if not rows and ns not in (core.get("metadata") or {}):
        raise NotFoundError(f"Metadata namespace {ns} not found on asset {asset_id}")

    newest_first = [project_version_record(r) for r in reversed(rows)]
    page: list[dict] = []
    page_bytes = 0
    for record in newest_first[offset : offset + limit]:
        size = serialized_size(record)
        # Always return at least one row, so a cursor can never stall.
        if page and page_bytes + size > _VERSIONS_PAGE_BYTES:
            break
        page.append(record)
        page_bytes += size
    next_offset = offset + len(page)
    next_cursor = encode_cursor({"o": next_offset}) if next_offset < len(newest_first) else None

    return paginated_response(
        items=page,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=limit,
        preserve_keys=frozenset({"value"}),
    )


def _caller_can_read_values(ctx, ns: str) -> bool:
    """Whether the caller may read version VALUES for *ns* (the diff gate).

    Diff carries field values, so it requires the namespace ``write`` OR
    ``promote`` OR ``rollback`` grant (reviewers see what they promote). Plain
    readers (no such grant) get 403 — they may still read version *metadata* via
    the versions list.
    """
    grants = _caller_grants(ctx)
    for action in _DIFF_VALUE_ACTIONS:
        try:
            assert_write_grant(
                grants,
                ns,
                grant_tenant_id=ctx.tenant_id,
                resource_tenant_id=ctx.tenant_id,
                scope="asset",
                action=action,
            )
            return True
        except MetadataGrantDenied:
            continue
    return False


@app.get("/assets/<asset_id>/metadata/<ns>/diff")
@tracer.capture_method
def diff_metadata_versions(asset_id: str, ns: str):
    """Two-version namespace diff — asset-whole only.

    ``?from=&to=`` version numbers. Returns the contracts/metadata-diff document
    ``{namespace, fromVersion, toVersion, changes}``. The document carries field
    VALUES, so it is gated behind the ``write``/``promote``/``rollback`` grant
    (403 otherwise); plain readers get version metadata via the versions list.
    Segment-grain diff ships later.
    """
    ctx = get_current_context()

    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    if not _caller_can_read_values(ctx, ns):
        return _forbidden_response(
            f"Reading version values for namespace '{ns}' requires a write, "
            f"promote, or rollback grant."
        )

    params = app.current_event.query_string_parameters or {}
    from_raw = params.get("from")
    to_raw = params.get("to")
    if from_raw is None or to_raw is None:
        raise BadRequestError("Both 'from' and 'to' version query parameters are required")
    try:
        from_version = int(from_raw)
        to_version = int(to_raw)
    except (TypeError, ValueError) as exc:
        raise BadRequestError("'from' and 'to' must be integer version numbers") from exc

    try:
        document = diff_namespace_versions(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            namespace=ns,
            from_version=from_version,
            to_version=to_version,
        )
    except WriteConflict as exc:
        # A lost race is retryable, not "not found".
        raise ConflictError(str(exc)) from exc
    except ValueError as exc:
        raise NotFoundError(str(exc)) from exc

    # ``changes`` carries user field values/keys — preserve verbatim (no camelCase).
    return json_response(data=document, preserve_keys=frozenset({"changes"}))


def _repoint(asset_id: str, ns: str, n: str, action: str) -> Response:
    """Shared promote/rollback flow: grant-check, repoint, emit event, respond.

    The endpoint requires the matching ``promote``/``rollback`` grant
    (403 otherwise); ``requireDistinctPromoter`` (from the namespace config) is
    enforced in the domain. Promotion is otherwise permission-based including
    self-promotion. The alias + META#CORE mirror repoint is atomic (single
    transaction).
    """
    ctx = get_current_context()

    # Grant check: promote/rollback are distinct metadata actions in the shared
    # vocabulary — the caller must hold the one matching this endpoint.
    try:
        assert_write_grant(
            _caller_grants(ctx),
            ns,
            grant_tenant_id=ctx.tenant_id,
            resource_tenant_id=ctx.tenant_id,
            scope="asset",
            action=action,
        )
    except MetadataGrantDenied as exc:
        return _forbidden_response(str(exc))

    # Resolve the namespace's requireDistinctPromoter flag off the
    # short-TTL config resolver; a resolution failure defaults to off (the flag
    # is opt-in four-eyes, not a fail-closed control).
    require_distinct = False
    try:
        cfg = _write_mode_resolver.resolve([], ns) or {}
        require_distinct = bool(cfg.get("require_distinct_promoter", False))
    except Exception:  # noqa: BLE001 — config unresolvable → four-eyes stays off
        require_distinct = False

    try:
        res = repoint_production(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            namespace=ns,
            n=int(n),
            user_id=ctx.user_id,
            action=action,
            require_distinct_promoter=require_distinct,
        )
    except DistinctPromoterRequired as exc:
        return _forbidden_response(str(exc))
    except WriteConflict as exc:
        # A lost race is retryable, not "not found".
        raise ConflictError(str(exc)) from exc
    except ValueError as exc:
        raise NotFoundError(str(exc)) from exc

    publish_event(
        make_metadata_event(
            "alias_moved",
            {
                "tenant_id": ctx.tenant_id,
                "scope": "asset",
                "grain": "whole",
                "resource_id": asset_id,
                "asset_id": asset_id,
                "namespace": ns,
                "alias": "production",
                "action": "promoted" if action == "promote" else "rolled_back",
                "from_version": (
                    res["from_version"] if res.get("from_version") is not None else KEEP_NULL
                ),
                "to_version": res["to_version"],
                "actor": {
                    "type": "human",
                    "id": ctx.user_id,
                    "principal_type": getattr(ctx, "principal_type", None) or "user",
                },
                "at": utc_iso(),
            },
        )
    )

    return json_response(
        data={
            "assetId": asset_id,
            "namespace": ns,
            "alias": "production",
            "version": res["to_version"],
            "previousVersion": res["from_version"],
        }
    )


@app.post("/assets/<asset_id>/metadata/<ns>/versions/<n>/promote")
@tracer.capture_method
def promote_metadata_version(asset_id: str, ns: str, n: str):
    """Promote version n to production (repoint, no copy)."""
    return _repoint(asset_id, ns, n, "promote")


@app.post("/assets/<asset_id>/metadata/<ns>/versions/<n>/rollback")
@tracer.capture_method
def rollback_metadata_version(asset_id: str, ns: str, n: str):
    """Roll production back to historical version n (repoint)."""
    return _repoint(asset_id, ns, n, "rollback")
