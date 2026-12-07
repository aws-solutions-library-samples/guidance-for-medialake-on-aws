"""PATCH/GET /entities/<entity_id>/metadata — entity-scope versioned metadata (E1 shape).

ONE write route, two body forms (namespace ALWAYS in the body — never the path;
parity with the Assets scope owner's ``PATCH /assets/{id}/metadata``):

* **User patch** (schema-scoped): top-level keys are applied schema/namespace
  ids. Runs the four-step enforcement order server-side — **validate →
  editability → grants → gate** — via ``apply_metadata_patch``. On success the
  merged metadata + recomputed ``complianceStatus`` are stored (200); a
  validation/editability failure returns 422 ``ENTITY_VALIDATION_FAILED`` and a
  missing ``write`` grant returns 403.
* **System write envelope** (the sanctioned pipeline-node path via
  ``MetadataWriteClient``): ``{"namespace": str, "value": dict,
  "createdByRunId"?, "confidence"?, "writeModeOverride"?}``. The envelope's
  ``value`` is schema-validated exactly like a user patch, then
  routed to ``record_system_namespace_write`` (REPLACE semantics, run provenance
  stamped, shared gate applied, entity-row mirror updated on production). The
  producing run's TRUE test/draft mode is verified server-side from the run
  record (trust boundary) — unverified/test/draft runs are
  forced ``candidate``.

The two forms are structurally disjoint: a user patch maps namespace ids to
value *objects*, while the envelope's ``namespace`` key holds a *string*.

Reads: ``GET …/metadata/<ns>/versions`` lists the immutable version chain + alias
pointers; ``GET …/metadata/<ns>/diff?from=&to=`` produces the
``contracts/metadata-diff`` document (values-bearing — gated behind the
write/promote/rollback grant).

Promote/rollback (``POST …/versions/<n>/promote|rollback``) repoint the
``production`` alias + entity-row mirror atomically, gated by the matching
``promote``/``rollback`` grant and the namespace's ``requireDistinctPromoter``.

The scope owner emits the contract-shaped ``EntityMetadataUpdated`` (+
``MetadataAliasUpdated`` on alias moves) — the pipeline emits neither.
"""

import json
from dataclasses import dataclass

from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.events import make_metadata_event, patch_written_events
from domain.metadata_enforcement import MetadataGrantDenied, assert_write_grant
from domain.metadata_models import ComplianceStatus
from domain.metadata_service import (
    DistinctPromoterRequired,
    NonVersionedDryRunRejected,
    apply_metadata_patch,
    diff_namespace_versions,
    record_system_namespace_write,
    repoint_production,
)
from handler import app, tracer
from infra.execution_verifier import PipelineExecutionVerifier
from infra.namespace_config_resolver import NamespaceConfigWriteModeResolver
from infra.repositories import EntityRepository
from infra.schema_validator_adapter import CompiledSchemaValidator
from routes._provenance import activity_context

from shared_utilities import get_current_context, json_response
from shared_utilities import provenance as provenance_contract
from shared_utilities.agent_runs import verified_agent_run_for
from shared_utilities.metadata_grants_resolution import resolve_effective_grants
from shared_utilities.time_utils import utc_iso

_repository = EntityRepository()
_execution_verifier = PipelineExecutionVerifier()
# The real compiled-schema validator reads each pinned block major's
# artifact from the Schema Service. Module-level so its lazily built HTTP client
# survives warm invocations.
_validator = CompiledSchemaValidator()
# The namespace-config resolver replaces the SchemaBindingWriteModeResolver
# default — gate config now comes from the Schema Service NAMESPACE record
# (short-TTL cached, fail-closed taxonomy). Module-level so the ≤60s TTL cache
# survives warm invocations.
_write_mode_resolver = NamespaceConfigWriteModeResolver()

# Metadata grants that let a caller READ version VALUES via the diff:
# reviewers see what they promote, so write/promote/rollback each qualify.
_DIFF_VALUE_ACTIONS = ("write", "promote", "rollback")


def _int_or_none(value) -> int | None:
    return None if value is None else int(value)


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
    """422 ENTITY_VALIDATION_FAILED — the shared reject shape (nothing persists)."""
    error = {
        "code": "ENTITY_VALIDATION_FAILED",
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
    """403 FORBIDDEN — grant denial (nothing persists)."""
    return Response(
        status_code=403,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"error": {"code": "FORBIDDEN", "message": message}}, default=str),
    )


def _system_write(entity_id: str, body: dict, entity: dict):
    """The node/system write branch — E1 engine, pipeline trust boundary.

    Enforcement, before any persistence:

    * **manual-write grant gate** — the entity envelope carries no
      declared-target contract, so an envelope with no verified run provenance is a
      manual/legacy system write with no pipeline authority behind it and must
      clear the CALLER's ``write`` grant for the namespace exactly like a direct
      API write (403 otherwise). A verified producing run keeps the pipeline
      authority path (its write targets were grant-checked at pipeline save time).
    * **value validation** — the envelope's ``value`` is schema-validated exactly
      like a user patch; a violating payload is rejected 422, never recorded.

    The run-provenance trust boundary forces an unverified/test/draft run's write
    to ``candidate``.
    """
    ctx = get_current_context()

    namespace = body["namespace"]
    value = body["value"]
    created_by_run_id = body.get("createdByRunId") or None
    confidence = body.get("confidence")
    if confidence is not None:
        confidence = float(confidence)
    write_mode_override = body.get("writeModeOverride")
    # Generation contributions of an AI-produced value, forwarded by the writing
    # node (the contract list; a legacy single ``generatedBy`` block is accepted
    # as an identities-only contribution). Provenance only: never the gate, and
    # a write with no run cannot claim a model (stamp_for_write drops them).
    contributions = body.get("contributions")
    legacy_generated_by = body.get("generatedBy")

    # Trust boundary: resolve the producing run's TRUE mode from the
    # run record. Unverified / test / draft → forced candidate. Resolved here
    # (before persistence) so the manual-envelope grant gate below can key off
    # whether the run's provenance actually verified.
    provenance_verified = None
    force_candidate = False
    # The producing execution, captured from the verification the gate already
    # performs (no extra call) — it was resolved here all along and discarded.
    execution_id: str | None = None
    writer_run: dict | None = None
    if created_by_run_id:
        verification = _execution_verifier.verify(ctx.tenant_id, created_by_run_id)
        provenance_verified = verification.verified
        force_candidate = not verification.production_eligible
        execution_id = verification.execution_id
        writer_run = verification.writer_run

    # A MANUAL/legacy system write — no verified run provenance
    # (createdByRunId absent, or the execution verifier could not verify the run)
    # — is not backed by pipeline authority, so it must clear the CALLER's own
    # write grant, exactly like a direct API write. The entity envelope carries no
    # declaredWriteTargets contract, so provenance is the sole authority signal
    # here. A verified producing run keeps the pipeline authority path ONLY for
    # the pipeline's own IAM-signed call (principal_type == "service"): a
    # user or API-key caller can replay any historical production run id, so for
    # them the run is provenance and their own grant still rules. Nothing is
    # recorded on denial.
    caller_is_pipeline = getattr(ctx, "principal_type", "user") == "service"
    pipeline_authority = bool(created_by_run_id and provenance_verified and caller_is_pipeline)
    if not pipeline_authority:
        try:
            assert_write_grant(
                _caller_grants(ctx),
                namespace,
                grant_tenant_id=ctx.tenant_id,
                resource_tenant_id=ctx.tenant_id,
                scope="entity",
            )
        except MetadataGrantDenied as exc:
            return _forbidden_response(str(exc))

    # System-envelope values are schema-validated exactly like a user
    # patch. Compose the schema-scoped shape ({namespace: value}) so the same
    # compiled-schema validator runs; a violation is 422, nothing persists.
    status, validation_errors = _validator.validate(entity.get("schemas", []), {namespace: value})
    if status == ComplianceStatus.NON_COMPLIANT:
        return _validation_error_response(validation_errors)

    principal = created_by_run_id or ctx.user_id or "system"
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
            else verified_agent_run_for(ctx, source_service="entity-service")
        ),
    )
    try:
        result = record_system_namespace_write(
            _repository,
            tenant_id=ctx.tenant_id,
            entity_id=entity_id,
            namespace=namespace,
            value=value,
            principal=principal,
            run_id=created_by_run_id,
            confidence=confidence,
            force_candidate=force_candidate,
            write_mode_override=write_mode_override,
            write_mode_resolver=_write_mode_resolver,
            execution_id=execution_id,
            provenance=provenance,
            ctx=activity_context(ctx, stamp=provenance),
            events_for=lambda outcome: _system_write_events(
                tenant_id=ctx.tenant_id,
                entity_id=entity_id,
                outcome=outcome,
                confidence=confidence,
                created_by_run_id=created_by_run_id,
                principal=principal,
                provenance_verified=provenance_verified,
                execution_id=execution_id,
                provenance=provenance,
            ),
        )
    except NonVersionedDryRunRejected as exc:
        # A dry-run/test write has no candidate slot on a non-versioned
        # namespace — reject 422, nothing recorded.
        return _validation_error_response(
            [{"field": exc.namespace, "rule": "versioning_disabled", "message": str(exc)}]
        )
    except ValueError as exc:
        raise NotFoundError(str(exc)) from exc

    return json_response(
        data={
            "entityId": entity_id,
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


def _system_write_events(
    *,
    tenant_id: str,
    entity_id: str,
    outcome: dict,
    confidence,
    created_by_run_id,
    principal,
    provenance_verified,
    execution_id,
    provenance,
) -> list:
    """The contract-shaped events of a system write (contracts/events/).

    The scope owner emits them, never the pipeline; lineage joins on
    ``created_by_run_id == node_run_id``. Committed with the write and relayed.
    """
    now = utc_iso()
    versioned = bool(outcome.get("versioned", True))
    events = [
        make_metadata_event(
            "written",
            {
                "tenant_id": tenant_id,
                "scope": "entity",
                "grain": "whole",
                "resource_id": entity_id,
                "namespace": outcome["namespace"],
                "meta_version": outcome.get("version"),
                "alias": outcome["state"] if versioned else None,
                "compliance_status": outcome.get("compliance_status"),
                "confidence": confidence,
                "created_by_run_id": created_by_run_id,
                "created_by": None if created_by_run_id else principal,
                "provenance_verified": provenance_verified,
                # Identifiers only — the lineage projector hangs the MetaVersion
                # off the prompt version / model these name.
                "execution_id": execution_id,
                "provenance": provenance,
                "gate_reason": outcome.get("gate_reason"),
                # Mark non-versioned simple writes so Activity never
                # treats the absence of a MetaVersion as a lost write.
                "versioned": versioned,
                "at": now,
            },
        )
    ]
    # A non-versioned simple write has no alias to move, so it emits only "written".
    if outcome["state"] == "production" and versioned:
        actor = (
            {"type": "workflow", "id": created_by_run_id, "run_id": created_by_run_id}
            if created_by_run_id
            else {"type": "human", "id": principal}
        )
        events.append(
            make_metadata_event(
                "alias_moved",
                {
                    "tenant_id": tenant_id,
                    "scope": "entity",
                    "grain": "whole",
                    "resource_id": entity_id,
                    "namespace": outcome["namespace"],
                    "alias": "production",
                    "action": "promoted",
                    "from_version": None,
                    "to_version": outcome.get("version"),
                    "actor": actor,
                    "reason": outcome.get("gate_reason"),
                    "at": now,
                },
            )
        )
    return events


@app.patch("/entities/<entity_id>/metadata")
@tracer.capture_method
def write_entity_metadata(entity_id: str):
    """Versioned, gated entity metadata write — user patch OR system envelope."""
    return apply_write_metadata(
        get_current_context(), entity_id, app.current_event.json_body
    ).response


@dataclass
class MetadataWriteOutcome:
    """The route's ``Response`` plus the entity's core version before and after.

    A metadata write changes ``CORE`` only when it changes the compliance status; the
    batch API needs to know when it did, to thread later operations' versions.
    """

    response: Response
    core_version_before: int | None = None
    core_version_after: int | None = None


def apply_write_metadata(ctx, entity_id: str, body) -> MetadataWriteOutcome:
    """``PATCH /entities/{id}/metadata`` minus request parsing; shared with the batch API.

    The response is 200 with the per-namespace results, 400 for validation errors,
    403 for a grant denial.
    """
    if not body or not isinstance(body, dict):
        raise BadRequestError("Request body must be a schema-scoped JSON object")

    entity = _repository.get(ctx.tenant_id, entity_id)
    if entity is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    before = _int_or_none(entity.get("core_version"))
    if _is_system_envelope(body):
        return MetadataWriteOutcome(_system_write(entity_id, body, entity), before, None)

    # The user-patch form runs the four-step enforcement order
    # (validate → editability → grants → gate) server-side, scope="entity".
    applied_schemas = entity.get("schemas", [])
    try:
        result = apply_metadata_patch(
            _repository,
            tenant_id=ctx.tenant_id,
            entity_id=entity_id,
            patch=body,
            user_id=ctx.user_id,
            validator=_validator,
            write_mode_resolver=_write_mode_resolver,
            grants=_caller_grants(ctx),
            resource_tenant_id=ctx.tenant_id,
            grant_tenant_id=ctx.tenant_id,
            capabilities_by_namespace=_capabilities_by_namespace(applied_schemas, body),
            scope="entity",
            ctx=activity_context(ctx),
            # One EntityMetadataUpdated per production-advanced namespace.
            events_for=patch_written_events(ctx.tenant_id, entity_id, ctx.user_id),
        )
    except MetadataGrantDenied as exc:
        return MetadataWriteOutcome(_forbidden_response(str(exc)), before, before)

    if not result.ok:
        return MetadataWriteOutcome(
            _validation_error_response(result.validation_errors), before, before
        )

    after = (
        _int_or_none((result.updated_entity or {}).get("core_version"))
        if isinstance(result.updated_entity, dict)
        else None
    )
    return MetadataWriteOutcome(
        json_response(
            data={
                "entityId": entity_id,
                "complianceStatus": result.compliance_status.value,
                "results": result.results,
                **({"coreVersion": after} if after is not None else {}),
            }
        ),
        before,
        after,
    )


@app.get("/entities/<entity_id>/metadata/<namespace>/versions")
@tracer.capture_method
def list_versioned_metadata(entity_id: str, namespace: str):
    """List a namespace's immutable MetaVersions + the alias pointers."""
    ctx = get_current_context()
    if _repository.get(ctx.tenant_id, entity_id) is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    alias_row = _repository.get_meta_alias(ctx.tenant_id, entity_id, namespace) or {}
    versions = _repository.list_meta_versions(ctx.tenant_id, entity_id, namespace)
    return json_response(
        data={
            "entityId": entity_id,
            "namespace": namespace,
            "aliases": {
                "production": alias_row.get("production"),
                "candidate": alias_row.get("candidate"),
            },
            "latestVersion": alias_row.get("latest"),
            "versions": versions,
        }
    )


def _caller_can_read_values(ctx, namespace: str) -> bool:
    """Whether the caller may read version VALUES for *namespace* (the diff gate).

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
                namespace,
                grant_tenant_id=ctx.tenant_id,
                resource_tenant_id=ctx.tenant_id,
                scope="entity",
                action=action,
            )
            return True
        except MetadataGrantDenied:
            continue
    return False


@app.get("/entities/<entity_id>/metadata/<namespace>/diff")
@tracer.capture_method
def diff_metadata_versions(entity_id: str, namespace: str):
    """Two-version namespace diff — entity-whole.

    ``?from=&to=`` version numbers. Returns the contracts/metadata-diff document
    ``{namespace, fromVersion, toVersion, changes}``. The document carries field
    VALUES, so it is gated behind the ``write``/``promote``/``rollback`` grant
    (403 otherwise); plain readers get version metadata via the versions list.
    """
    ctx = get_current_context()

    if _repository.get(ctx.tenant_id, entity_id) is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    if not _caller_can_read_values(ctx, namespace):
        return _forbidden_response(
            f"Reading version values for namespace '{namespace}' requires a write, "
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
            entity_id=entity_id,
            namespace=namespace,
            from_version=from_version,
            to_version=to_version,
        )
    except ValueError as exc:
        raise NotFoundError(str(exc)) from exc

    # ``changes`` carries user field values/keys — preserve verbatim (no camelCase).
    return json_response(data=document, preserve_keys=frozenset({"changes"}))


def _repoint(entity_id: str, namespace: str, n: str, action: str) -> Response:
    """Shared promote/rollback flow: grant-check, repoint, emit event, respond.

    The endpoint requires the matching ``promote``/``rollback`` grant
    (403 otherwise); ``requireDistinctPromoter`` (from the namespace config) is
    enforced in the domain. Promotion is otherwise permission-based including
    self-promotion. The alias + entity-row mirror repoint is atomic (single
    transaction).
    """
    ctx = get_current_context()

    # Grant check: promote/rollback are distinct metadata actions in the shared
    # vocabulary — the caller must hold the one matching this endpoint.
    try:
        assert_write_grant(
            _caller_grants(ctx),
            namespace,
            grant_tenant_id=ctx.tenant_id,
            resource_tenant_id=ctx.tenant_id,
            scope="entity",
            action=action,
        )
    except MetadataGrantDenied as exc:
        return _forbidden_response(str(exc))

    # Resolve the namespace's requireDistinctPromoter flag off the
    # short-TTL config resolver; a resolution failure defaults to off (the flag
    # is opt-in four-eyes, not a fail-closed control).
    require_distinct = False
    try:
        cfg = _write_mode_resolver.resolve([], namespace) or {}
        require_distinct = bool(cfg.get("require_distinct_promoter", False))
    except Exception:  # noqa: BLE001 — config unresolvable → four-eyes stays off
        require_distinct = False

    try:
        res = repoint_production(
            _repository,
            tenant_id=ctx.tenant_id,
            entity_id=entity_id,
            namespace=namespace,
            n=int(n),
            user_id=ctx.user_id,
            action=action,
            require_distinct_promoter=require_distinct,
            ctx=activity_context(ctx),
            events_for=lambda outcome: [
                make_metadata_event(
                    "alias_moved",
                    {
                        "tenant_id": ctx.tenant_id,
                        "scope": "entity",
                        "grain": "whole",
                        "resource_id": entity_id,
                        "namespace": namespace,
                        "alias": "production",
                        "action": "promoted" if action == "promote" else "rolled_back",
                        "from_version": outcome.get("from_version"),
                        "to_version": outcome.get("to_version"),
                        "actor": {"type": "human", "id": ctx.user_id},
                        "at": utc_iso(),
                    },
                )
            ],
        )
    except DistinctPromoterRequired as exc:
        return _forbidden_response(str(exc))
    except ValueError as exc:
        raise NotFoundError(str(exc)) from exc

    return json_response(
        data={
            "entityId": entity_id,
            "namespace": namespace,
            "alias": "production",
            "version": res["to_version"],
            "previousVersion": res["from_version"],
        }
    )


@app.post("/entities/<entity_id>/metadata/<namespace>/versions/<n>/promote")
@tracer.capture_method
def promote_metadata_version(entity_id: str, namespace: str, n: str):
    """Promote version n to production (repoint, no copy)."""
    return _repoint(entity_id, namespace, n, "promote")


@app.post("/entities/<entity_id>/metadata/<namespace>/versions/<n>/rollback")
@tracer.capture_method
def rollback_metadata_version(entity_id: str, namespace: str, n: str):
    """Roll production back to historical version n (repoint)."""
    return _repoint(entity_id, namespace, n, "rollback")
