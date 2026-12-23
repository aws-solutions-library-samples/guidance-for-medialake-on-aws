"""Segment plane routes — chunk-keyed, patch-versioned lanes (live-source-read-efficiency).

POST   /assets/<asset_id>/segments            write 1..N segments of ONE namespace over a range
POST   /assets/<asset_id>/segments/edit       change one row in place (digest-checked)
POST   /assets/<asset_id>/segments/commit     commit an assembled (commit=false) version
GET    /assets/<asset_id>/segments            alias map; +one namespace's rows by range
GET    /assets/<asset_id>/segments/pending    a namespace's pending versions
GET    /assets/<asset_id>/segments/versions   a namespace's version history (edits; appends on request)
GET    /assets/<asset_id>/segments/diff       id-level diff of two versions over a range
GET    /assets/<asset_id>/segments/compare    time-aligned comparison of two lanes
POST   /assets/<asset_id>/segments/promote    apply one or several pending versions
POST   /assets/<asset_id>/segments/reject     drop a pending version
POST   /assets/<asset_id>/segments/revert     undo one version, in its range
POST   /assets/<asset_id>/segments/restore    set a range to its content at a version
POST   /assets/<asset_id>/segments/redact     erasure: clear a field in every image of a lane

The namespace is ALWAYS in the body/query, never the path (platform rule —
namespace ids are dotted names validated only as normalised strings, so a path
segment is also an encoding hazard).

Storage is ``infra.lane_repository``: a lane (one namespace on one asset) is its own
partition, production is one item per chunk of the timeline, a version is the patch
one write made, and a write touches only its chunks — so a live window costs the
same at minute one and after a year, and a promote never drops the windows written
since its version was staged. Plan:
the design notes.

Times: the API speaks ms/seconds RELATIVE to the asset's media-timeline start (0 for
a file); the lane stores absolute ms on the source's clock, pinned at its first write.

Enforcement order, per request — the namespace is per-request so steps 3–8 resolve once:

1. asset exists → 404
2. envelope shape; item count (≤1000) and body bytes (≤5 MB) → 400
3. namespace record resolves → 404 when absent; ``grain != segment`` → 422.
   A DEGRADED resolve keeps fail-closed candidate and does NOT enforce grain.
4. declared write targets (confused-deputy guard) → 403
5. run verification when ``producedBy.runId`` present → force_candidate
6. ``write`` grant when there is no declared target and no verified run → 403
7. schema validation of EVERY item against the bound compiled artifact → 422 with
   every failure named, nothing written
8. write-mode gate → production, or a pending version
9. the write: a range replace (or append) on production with a per-chunk
   compare-and-swap, or staged rows under a pending version.
"""

import json
import os
import random
import time
from typing import NamedTuple

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from botocore.exceptions import ClientError
from domain.crop_lane_rules import validate_crop_lane
from domain.events import KEEP_NULL, make_metadata_event
from domain.lane_time import (
    LaneGeometry,
    LaneTimeError,
    ns_to_ms,
    resolve_chunk_ms,
    seconds_to_ms,
)
from domain.marker_bars import project_marker_bars
from domain.media_timeline import LIVE, STALLED, liveness
from domain.metadata_enforcement import (
    WRITE_MODE_RANK,
    MetadataGrantDenied,
    WriteModeOverrideDenied,
    assert_write_grant,
    authorize_write_mode_override,
    has_pipeline_authority,
)
from domain.metadata_service import derive_typed_actor
from domain.models import (
    CommitSegmentsRequest,
    EditSegmentRequest,
    EditSegmentResponse,
    PromoteSegmentsRequest,
    RedactSegmentsRequest,
    RejectSegmentsRequest,
    RestoreSegmentsRequest,
    RevertSegmentsRequest,
    ReviewHoldRequest,
    WriteSegmentsRequest,
)
from domain.pipeline_write_targets import (
    UndeclaredWriteTargetError,
    assert_envelope_target_declared,
)
from domain.review_hold import decide_repoint, hold_released, validate_new_hold
from domain.segment_service import (
    block_checked_payload,
    derive_group,
    deterministic_segment_id,
    diff_segment_versions,
    group_alias_map,
    range_to_ms,
    resolve_asset_duration_seconds,
    validate_batch_items,
    validate_reference_integrity,
)
from handler import app, tracer
from infra.execution_verifier import PipelineExecutionVerifier
from infra.lane_maintenance import enqueue_split_finish
from infra.lane_repository import (
    AssemblyExpired,
    LaneConflict,
    LaneRepository,
    LaneState,
    LaneTooLarge,
    LaneTransactionTooLarge,
    NotPending,
    PendingConflict,
    VersionNotApplied,
    WriteResult,
    present_version,
)
from infra.namespace_catalog_resolver import SegmentNamespaceCatalogResolver
from infra.namespace_config_resolver import NamespaceConfigWriteModeResolver
from infra.repositories import AssetRepository
from infra.review_reader import ReviewReader
from infra.schema_validator_adapter import CompiledSchemaValidator

from shared_utilities import ErrorCodes, get_current_context, json_response, parse_request_body
from shared_utilities import provenance as provenance_contract
from shared_utilities.agent_runs import verified_agent_run_for
from shared_utilities.events import publish_event
from shared_utilities.metadata_gate import (
    OUTCOME_CANDIDATE,
    OUTCOME_PRODUCTION,
    resolve_gate_outcome,
)
from shared_utilities.metadata_grants_resolution import resolve_effective_grants
from shared_utilities.namespace_governance import (
    REPRESENTATION_SCOPE,
    NamespaceNotGoverned,
    NamespaceNoUsableMajor,
    require_scope,
)
from shared_utilities.pagination import parse_page_size
from shared_utilities.provenance import normalize_stamp
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
# A write past one transaction is staged and applied a batch at a time; the finisher
# (an SQS message 60 s out) resumes it if this request dies mid-way.
_lanes = LaneRepository(os.environ.get("ASSETS_TABLE_NAME", ""), finisher=enqueue_split_finish)
_execution_verifier = PipelineExecutionVerifier()
# One validator for every plane: V2 has no typed sub-collections, because a block's plane is
# intrinsic to the block — so a block id alone says whether it is a segment block, and the
# `segment-schemas` routing this used to need has no counterpart. The artifact memo survives
# warm invocations (module-level, CM1).
_validator = CompiledSchemaValidator()
_review_reader = ReviewReader()
_write_mode_resolver = NamespaceConfigWriteModeResolver()
# Display overlay for the marker-bar projection. Separate from the config
# resolver above because /config is policy-only and carries no presentation;
# cached far longer (300s vs 60s) because nothing here gates a write.
_namespace_catalog = SegmentNamespaceCatalogResolver()

#: Both caps enforced with a 400 naming the limit and the value.
MAX_ITEMS = 1000
MAX_BODY_BYTES = 5 * 1024 * 1024

_DEFAULT_PAGE_SIZE = 100
_MAX_PAGE_SIZE = 500


def _forbidden_response(message: str) -> Response:
    return Response(
        status_code=403,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"error": {"code": "FORBIDDEN", "message": message}}, default=str),
    )


def _validation_error_response(errors: list[dict]) -> Response:
    """422 with EVERY failure named — nothing was written."""
    return Response(
        status_code=422,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(
            {
                "error": {
                    "code": ErrorCodes.SEGMENT_VALIDATION_FAILED,
                    "message": "one or more segments failed validation; nothing was written",
                    "validationErrors": errors,
                }
            },
            default=str,
        ),
    )


def _conflict_response(message: str) -> Response:
    """409 — a write/commit named a version that is not the open candidate."""
    return Response(
        status_code=409,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(
            {"error": {"code": ErrorCodes.SEGMENT_VERSION_CONFLICT, "message": message}}
        ),
    )


def _edit_error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    details: dict | None = None,
    validation_errors: list[dict] | None = None,
) -> Response:
    error: dict = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    if validation_errors is not None:
        error["validationErrors"] = validation_errors
    return Response(
        status_code=status_code,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"error": error}, default=str),
    )


def _grain_mismatch_response(namespace: str, grain: str) -> Response:
    return Response(
        status_code=422,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(
            {
                "error": {
                    "code": ErrorCodes.SEGMENT_GRAIN_MISMATCH,
                    "message": (
                        f"namespace '{namespace}' has grain '{grain}', not 'segment' — "
                        "it cannot host timeline segments"
                    ),
                }
            }
        ),
    )


def _asset_duration_seconds(tenant_id: str, asset_id: str, core: dict) -> float | None:
    """The upper bound for segment time ranges (see ``resolve_asset_duration_seconds``).

    Representations are always read: even when the metadata namespace carries a
    duration, a decoded rendition can show that the container header undercounts.
    """
    return resolve_asset_duration_seconds(
        core, _repository.list_representations(tenant_id, asset_id)
    )


def _resolve_write_namespace(namespace: str):
    """Step 3 of the enforcement order for a write — returns ``(gate_cfg, error)``.

    The namespace rule applies in full: no block claims the namespace → 422
    ``METADATA_NAMESPACE_NOT_GOVERNED``; the block has no usable major (draft only, or
    archived) → 422 ``METADATA_NAMESPACE_NO_USABLE_MAJOR``; the block's scope is
    ``representation`` (a per-file namespace such as ``technical.video``, read out of a file and
    never written here) → 422 ``METADATA_NAMESPACE_WRONG_SCOPE``; the schema service cannot
    answer → 503 ``SCHEMA_UNAVAILABLE``. Each is raised, nothing is stored, and there is no
    degraded candidate write. Write, edit, commit, promote, reject, revert and restore all
    resolve their namespace here, so each refuses a per-file namespace the same way.

    * resolved with grain=segment → ``(cfg, None)``
    * resolved with another grain → ``(None, 422 response)``
    """
    gate_cfg = _write_mode_resolver.resolve([], namespace)
    require_scope(namespace, gate_cfg, refused=REPRESENTATION_SCOPE)
    grain = gate_cfg.get("grain")
    if grain == "segment":
        return gate_cfg, None
    return None, _grain_mismatch_response(namespace, str(grain))


def _resolve_lane_namespace(namespace: str):
    """Step 3 for a lane action that stores no new rows (promote, reject) — ``(cfg, error)``.

    A state change needs the namespace config (four-eyes lives in it), so it is refused when the
    config cannot be read:

    * resolved with grain=segment → ``(cfg, None)``
    * resolved with another grain → ``(None, 422 response)``
    * no block claims the namespace → raises ``NotFoundError`` (the segment plane requires one)
    * block with no usable major   → ``(None, 422 response)``
    * schema service unavailable   → raises ``SchemaUnavailableError`` (503); nothing moves
    """
    try:
        return _resolve_write_namespace(namespace)
    except NamespaceNotGoverned as exc:
        raise NotFoundError(
            f"Namespace '{namespace}' has no record; the segment plane requires one"
        ) from exc
    except NamespaceNoUsableMajor as exc:
        return (
            None,
            _validation_error_response(
                [{"field": namespace, "rule": "schema_status", "message": str(exc)}]
            ),
        )


def _authorize_write(ctx, namespace: str, declared_targets, produced_by):
    """Steps 4–6: declared targets → run verification → grant gate.

    Returns ``(force_candidate, execution_id, run_id, writer_run, error_response)``;
    ``writer_run`` is the Pipelines service's verified writer snapshot (or None).
    """
    run_id = (produced_by.run_id if produced_by else None) or None
    try:
        assert_envelope_target_declared(namespace, declared_targets)
    except UndeclaredWriteTargetError as exc:
        return False, None, run_id, None, _forbidden_response(str(exc))

    provenance_verified = None
    force_candidate = False
    execution_id = None
    writer_run = None
    if run_id:
        verification = _execution_verifier.verify(ctx.tenant_id, run_id)
        provenance_verified = verification.verified
        force_candidate = not verification.production_eligible
        execution_id = verification.execution_id
        writer_run = verification.writer_run

    # Same rule as the whole-asset envelope: only the pipeline's own signed call
    # for a verified run skips the caller's grant. Declared targets narrow a
    # pipeline write; they never replace the grant.
    pipeline_authority = has_pipeline_authority(
        principal_type=getattr(ctx, "principal_type", "user"),
        run_id=run_id,
        provenance_verified=provenance_verified,
    )
    if not pipeline_authority:
        try:
            assert_write_grant(
                resolve_effective_grants(ctx),
                namespace,
                grant_tenant_id=ctx.tenant_id,
                resource_tenant_id=ctx.tenant_id,
                scope="asset",
            )
        except MetadataGrantDenied as exc:
            return force_candidate, execution_id, run_id, writer_run, _forbidden_response(str(exc))
    return force_candidate, execution_id, run_id, writer_run, None


#: Kept as a module name: the marker-lane descriptor check below reads it.
_WRITE_MODE_RANK = WRITE_MODE_RANK


def _authorize_write_mode_override(ctx, namespace: str, gate_cfg: dict, override: str | None):
    """Decide whether a requested ``writeModeOverride`` may be honoured.

    Returns ``(effective_override, error_response)``. The rule (tighten freely,
    loosen only with ``promote``, fail closed on unreadable grants) is
    :func:`domain.metadata_enforcement.authorize_write_mode_override`, shared with
    the whole-asset envelope. A denial is a 403, not a silent downgrade: a caller
    asking to bypass a compliance gate should be told no.
    """
    try:
        effective = authorize_write_mode_override(
            override,
            policy_mode=gate_cfg.get("write_mode"),
            namespace=namespace,
            grants=lambda: resolve_effective_grants(ctx),
            tenant_id=ctx.tenant_id,
        )
    except WriteModeOverrideDenied as exc:
        if exc.unresolvable:
            logger.warning(
                "Could not resolve grants for a writeModeOverride; refusing to loosen",
                exc_info=True,
                extra={"namespace": namespace, "requested_override": override},
            )
        return None, _forbidden_response(str(exc))
    return effective, None


class GateDecision(NamedTuple):
    """Where a write lands, and what the gate itself decided before preference.

    Both are needed to report an HONEST reason: a version held because the caller
    asked for a draft and one held because it failed compliance are the same alias
    and completely different facts.
    """

    outcome: str
    #: What the gate returned BEFORE the caller's destination preference.
    gate_outcome: str


def _gate_outcome(
    gate_cfg: dict,
    *,
    compliance: str,
    confidence,
    force_candidate: bool,
    destination: str = "auto",
) -> GateDecision:
    """The alias this write lands on.

    ``destination`` is the CALLER's preference and can only ever be more
    conservative than the gate: ``"auto"`` takes whatever the namespace policy
    decides, ``"candidate"`` holds the write as a draft even when the gate would
    have published it. There is deliberately no ``"production"`` value — a request
    that could escalate past a gate would make ``require_compliant`` and
    ``confidence_threshold`` advisory, which is the shape of the existing
    ``write_mode_override`` defect (see the module notes). Downgrading after the
    gate rather than feeding the gate keeps that one-directional by construction.

    Not folded into ``dry_run``: that argument means "this is a preview", and a
    user choosing to save a draft is not a preview. Overloading it would make the
    two indistinguishable in the gate's own reasoning.
    """
    gate_outcome = resolve_gate_outcome(
        gate_cfg.get("write_mode"),
        compliance_status=compliance,
        confidence=confidence,
        confidence_threshold=gate_cfg.get("confidence_threshold"),
        require_compliant=gate_cfg.get("require_compliant", False),
        dry_run=force_candidate,
        # Four-eyes has to hold on the COMMIT path too, not just on
        # promote. Without this a namespace requiring a distinct promoter is
        # trivially bypassed — write with a passing gate, land production, never
        # call promote, and the second principal is never involved.
        require_distinct_promoter=bool(gate_cfg.get("require_distinct_promoter")),
    )
    if destination == "candidate":
        return GateDecision(OUTCOME_CANDIDATE, gate_outcome)
    return GateDecision(gate_outcome, gate_outcome)


def _held_for_review(
    tenant_id: str, asset_id: str, namespace: str, state: LaneState | None = None
) -> bool:
    """Whether the lane is held for review: it then moves only on approval.

    Checked on every path that can land ``production`` — promote, rollback, and the
    write, commit and edit paths with ``destination: auto`` — so a direct write cannot
    publish around the reviewer. ``state`` is the lane when the caller already read it.

    A hold whose review ended undecided (cancelled, timed out) or no longer exists does
    not apply, by the same rule as :func:`decide_repoint`. It is cleared here, so the
    write that finds it publishes as if the lane had never been held.
    """
    lane = state if state is not None else _lanes.get_state(tenant_id, asset_id, namespace)
    hold = getattr(lane, "review_hold", None)
    if not (isinstance(hold, dict) and hold.get("review_id")):
        return False
    if not _review_reader.configured:
        return True
    review_id = str(hold["review_id"])
    if hold_released(_review_reader.get(tenant_id, review_id)):
        _lanes.clear_review_hold(tenant_id, asset_id, namespace, review_id)
        return False
    return True


def _drop_released_holds(tenant_id: str, groups: list[dict]) -> None:
    """Hide holds whose review ended undecided, and name the review's status on the rest.

    Read-only: the stale hold row is cleared by the next write or promote. ``status`` lets
    the editor say "rejected" or "approved" instead of "in review" for a hold that stands.
    """
    if not _review_reader.configured:
        return
    for group in groups:
        hold = group.get("reviewHold")
        if not hold:
            continue
        pin = _review_reader.get(tenant_id, hold["reviewId"])
        if hold_released(pin):
            group["reviewHold"] = None
        else:
            hold["status"] = pin.status


def _gate_reason(
    gate_cfg: dict,
    decision: GateDecision,
    *,
    force_candidate: bool,
    held_for_review: bool = False,
) -> str:
    """Why the version landed where it did — one implementation for both paths.

    The write and commit paths derived this separately and had already drifted:
    only one of them reported ``held_for_distinct_promoter``, so the same held
    version described itself differently depending on which call published it.

    Ordering is by how much the reader needs to know. Provenance outranks
    everything (an unverified run can never be trusted for production, whatever
    else is true). A gate that would have HELD outranks the caller's preference —
    reporting ``requested_candidate`` on a non-compliant version would hide the
    compliance failure behind a UI choice, so the preference is only named when it
    is genuinely the reason.
    """
    if force_candidate:
        return "forced_candidate:unverified_or_test_run"
    if held_for_review and decision.outcome != OUTCOME_PRODUCTION:
        return "held_for_review"
    if decision.gate_outcome == OUTCOME_PRODUCTION and decision.outcome != OUTCOME_PRODUCTION:
        return "requested_candidate"
    if decision.outcome == OUTCOME_PRODUCTION:
        return "gate_pass"
    # Named distinctly from a plain `gate_hold`: an operator looking at a held
    # version needs to know whether compliance, confidence, or four-eyes stopped
    # it, because only the last one is resolved by a DIFFERENT person promoting.
    if gate_cfg.get("require_distinct_promoter"):
        return "held_for_distinct_promoter"
    return "gate_hold"


def _provenance_of(ctx, produced_by, *, run_id, writer_run, now: str) -> dict:
    """The ONE provenance stamp this write records (contract ``provenance``).

    Built from the authenticated principal, the Pipelines service's verified writer
    snapshot and the body's contribution list (a legacy single ``generatedBy``
    block is accepted as an identities-only contribution when no list came). The
    producer label is presentation only. Attribution never influences the gate.
    """
    return provenance_contract.stamp_for_write(
        principal_type=getattr(ctx, "principal_type", "user"),
        principal_id=getattr(ctx, "principal_id", "") or "",
        user_id=ctx.user_id or "",
        run_id=run_id,
        verified_writer_run=writer_run,
        contributions=getattr(produced_by, "contributions", None) if produced_by else None,
        legacy_generated_by=getattr(produced_by, "generated_by", None) if produced_by else None,
        producer_label=getattr(produced_by, "label", None) if produced_by else None,
        written_at=now,
        verified_agent_run=(
            None if run_id else verified_agent_run_for(ctx, source_service="asset-service")
        ),
    )


def _event_provenance(stamp: dict | None) -> dict | None:
    """The stamp as an event carries it — identifiers only, which the stamp already is."""
    return stamp or None


def _emit_committed(
    ctx,
    asset_id,
    namespace,
    version,
    state,
    count,
    gate_reason,
    actor,
    *,
    run_id,
    compliance_status,
    execution_id=None,
    provenance=None,
    ranges=None,
):
    """One canonical 'written' event per commit — identifiers only, never values.

    The actor rides it the way the asset-whole plane's does, because the contract is
    shared: ``created_by_run_id`` for a workflow commit XOR ``created_by`` for a human
    one (``make_metadata_event`` drops ``None`` keys, which is what keeps the pair a
    ``oneOf``). The run id is not decoration. It is the rollup ledger's key — without
    it the identity-lane rollup cannot tell a rerun from a second appearance and
    refuses the commit, so every "Appears in" panel stayed empty — and it is the
    lineage projector's join (``created_by_run_id == node_run_id``).
    """
    publish_event(
        make_metadata_event(
            "written",
            {
                "tenant_id": ctx.tenant_id,
                "scope": "asset",
                "grain": "segment",
                "resource_id": namespace,
                "asset_id": asset_id,
                "namespace": namespace,
                "meta_version": version,
                "alias": state,
                "segment_count": count,
                "compliance_status": compliance_status,
                "created_by_run_id": run_id or None,
                "created_by": None if run_id else actor[1],
                "created_by_type": actor[0],
                # Identifiers only: the producing execution and the prompt/model
                # attribution, so the lineage projector can hang the lane version
                # off the prompt version that asked for it (the asset whole plane
                # has always sent these; the segment plane never did).
                "execution_id": execution_id,
                "provenance": _event_provenance(provenance),
                "gate_reason": gate_reason,
                # The ranges a production change touched (relative ms), so a consumer
                # re-reads these chunks and not the lane (live-source-read-efficiency).
                "ranges": (
                    None
                    if ranges is None
                    else [{"from_ms": r["fromMs"], "to_ms": r["toMs"]} for r in ranges]
                ),
                "at": utc_iso(),
            },
        )
    )


def _resolve_editability(ctx, namespaces: list[str]) -> dict[str, dict]:
    """Resolve grants, active schema bindings, and write mode for marker lanes.

    Display-catalog records are deliberately not accepted here. The edit command
    and this descriptor must consume the same short-TTL namespace config so a
    draft ``latestMajor`` can never light an editor for a non-active schema.
    """
    if not namespaces:
        return {}
    try:
        grants = resolve_effective_grants(ctx)
    except Exception:  # noqa: BLE001 — unresolved authority withholds editing
        logger.warning("grant resolve failed; marker bars reported non-editable", exc_info=True)
        return {
            namespace: {
                "state": "no_grant",
                "reason": "write_grant_unavailable",
                "fields": [],
            }
            for namespace in namespaces
        }

    resolved: dict[str, dict] = {}
    for namespace in namespaces:
        try:
            assert_write_grant(
                grants,
                namespace,
                grant_tenant_id=ctx.tenant_id,
                resource_tenant_id=ctx.tenant_id,
                scope="asset",
            )
        except MetadataGrantDenied:
            resolved[namespace] = {
                "state": "no_grant",
                "reason": "caller_has_no_write_grant",
                "fields": [],
            }
            continue
        except Exception:  # noqa: BLE001 — grant checks fail closed
            logger.warning(
                "grant check raised for a namespace; reporting it non-editable",
                extra={"namespace": namespace},
                exc_info=True,
            )
            resolved[namespace] = {
                "state": "no_grant",
                "reason": "write_grant_unavailable",
                "fields": [],
            }
            continue

        try:
            gate_cfg = _write_mode_resolver.resolve([], namespace)
        except Exception:  # noqa: BLE001 — config authority must fail closed
            logger.warning(
                "namespace config resolve failed; reporting the lane non-editable",
                extra={"namespace": namespace},
                exc_info=True,
            )
            gate_cfg = None
        write_mode = gate_cfg.get("write_mode") if isinstance(gate_cfg, dict) else None
        bindings = gate_cfg.get("schema_bindings") if isinstance(gate_cfg, dict) else None
        if (
            not isinstance(gate_cfg, dict)
            or gate_cfg.get("grain") != "segment"
            or write_mode not in _WRITE_MODE_RANK
            or not isinstance(bindings, list)
            or not bindings
            or not all(isinstance(binding, dict) for binding in bindings)
        ):
            resolved[namespace] = {
                "state": "schema_unavailable",
                "reason": "namespace_config_unavailable",
                "fields": [],
            }
            continue

        try:
            artifact = _validator.artifact_for_bindings(bindings)
        except Exception:  # noqa: BLE001 — descriptor authority remains fail closed
            logger.warning(
                "artifact resolve failed; reporting the lane non-editable",
                extra={"namespace": namespace},
                exc_info=True,
            )
            artifact = None
        if artifact is None:
            resolved[namespace] = {
                "state": "schema_unavailable",
                "reason": "compiled_schema_unavailable",
                "fields": [],
            }
            continue

        descriptor_reader = getattr(_validator, "editable_field_descriptors_of", None)
        try:
            if descriptor_reader is not None:
                descriptors = descriptor_reader(artifact)
            else:
                descriptors = [
                    {
                        "name": name,
                        "displayName": name,
                        "type": "string",
                        "required": False,
                        "multiline": False,
                        "constraints": {},
                        "supported": True,
                        "readOnly": False,
                    }
                    for name in _validator.editable_fields_of(artifact)
                ]
        except Exception:  # noqa: BLE001 — malformed descriptors fail closed
            logger.warning(
                "schema descriptor resolve failed; reporting the lane non-editable",
                extra={"namespace": namespace},
                exc_info=True,
            )
            descriptors = None
        if (
            descriptors is None
            or not isinstance(descriptors, list)
            or not all(
                isinstance(field, dict) and isinstance(field.get("name"), str)
                for field in descriptors
            )
        ):
            resolved[namespace] = {
                "state": "schema_unavailable",
                "reason": "schema_descriptor_unavailable",
                "fields": [],
            }
            continue
        base_descriptor = {"write_mode": write_mode, "fields": descriptors}
        if not descriptors:
            resolved[namespace] = {
                **base_descriptor,
                "state": "schema_readonly",
                "reason": "schema_declares_no_editable_fields",
            }
        elif not any(field.get("supported") is not False for field in descriptors):
            resolved[namespace] = {
                **base_descriptor,
                "state": "unsupported_controls",
                "reason": "editable_fields_require_unsupported_controls",
            }
        else:
            resolved[namespace] = {
                **base_descriptor,
                "state": "editable",
                "reason": None,
            }
    return resolved


# ---------------------------------------------------------------------------
# The lane: geometry, rows, projections
# ---------------------------------------------------------------------------

#: How many times a direct write re-reads and retries when a chunk moved under it
#: (another writer landed between its read and its transaction). Bounds work under
#: contention, not correctness — a write that still loses answers 409 and its caller
#: retries. Same bound the slice path had.
_WRITE_ATTEMPTS = 5


def _typed_error(status_code: int, code: str, message: str, **details) -> Response:
    error: dict = {"code": code, "message": message}
    if details:
        error["details"] = details
    return Response(
        status_code=status_code,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"error": error}, default=str),
    )


def _assembly_expired_response(namespace: str, version: int | None, exc) -> Response:
    """410 — an assembly left open past its day: its staged rows are gone; start a new one."""
    return _typed_error(
        410,
        ErrorCodes.ASSEMBLY_EXPIRED,
        str(exc)
        if exc is not None
        else f"assembly {version} of namespace '{namespace}' expired; start a new one",
        namespace=namespace,
        version=version,
    )


def _chunk_conflict_response(namespace: str, ranges, origin_ns) -> Response:
    """409 — the rows a write or promote was built on changed since it read them."""
    return _typed_error(
        409,
        ErrorCodes.SEGMENT_CHUNK_CONFLICT,
        f"rows of namespace '{namespace}' changed since they were read; nothing was written",
        namespace=namespace,
        ranges=[
            {"fromMs": _rel_ms(int(s), origin_ns), "toMs": _rel_ms(int(e), origin_ns)}
            for s, e in (ranges or [])
        ],
    )


def _timeline_of(core: dict) -> tuple[int | None, str | None]:
    """``(origin_ns, liveness)`` of the asset's media timeline; ``(None, None)`` for a
    file-backed asset. The origin pins the lane's absolute clock at its first write."""
    timeline = core.get("media_timeline")
    if not isinstance(timeline, dict) or timeline.get("start") is None:
        return None, None
    return int(timeline["start"]), liveness(timeline, now_iso=utc_iso())


def _origin_ms(origin_ns: int | None) -> int:
    return 0 if origin_ns is None else ns_to_ms(origin_ns)


def _abs_ms(relative_ms: int, origin_ns: int | None) -> int:
    return _origin_ms(origin_ns) + int(relative_ms)


def _rel_ms(absolute_ms: int, origin_ns: int | None) -> int:
    return int(absolute_ms) - _origin_ms(origin_ns)


def _ensure_lane(ctx, asset_id: str, core: dict, namespace: str, gate_cfg: dict) -> LaneState:
    """The lane's ``STATE``, creating the lane at its first write: ``chunk_ms`` from the
    namespace's ``chunking`` setting (60 s on a media-timeline asset, duration-sized on
    a file) and the timeline start as its origin, both pinned for the lane's life."""
    state = _lanes.get_state(ctx.tenant_id, asset_id, namespace)
    if state is not None:
        return state
    origin_ns, _ = _timeline_of(core)
    duration = _asset_duration_seconds(ctx.tenant_id, asset_id, core)
    chunk_ms = resolve_chunk_ms(
        gate_cfg.get("chunking"),
        has_media_timeline=origin_ns is not None,
        duration_ms=None if duration is None else int(duration * 1000),
    )
    policy = gate_cfg.get("granularity")
    return _lanes.create_lane(
        ctx.tenant_id,
        asset_id,
        namespace,
        chunk_ms=chunk_ms,
        origin_ns=origin_ns,
        now=utc_iso(),
        # Pinned to the lane: the indexer coalesces every chunk with the policy the lane
        # was created under, not whatever is current when a chunk is projected.
        granularity=policy if isinstance(policy, dict) else None,
    )


def _range_only(core: dict, state: LaneState) -> bool:
    """A lane whose asset's timeline is open or stalled, or that holds more than
    ``RANGE_ONLY_CHUNKS`` chunks: writes must carry ``replaceRange`` and reads a range."""
    _, state_name = _timeline_of(core)
    floor = _abs_ms(0, state.origin_ns)
    chunk_count = 0
    if state.chunk_ms and state.head_ms > floor:
        chunk_count = (state.head_ms - floor) // state.chunk_ms
    return LaneGeometry(state.chunk_ms, state.origin_ns).range_only(
        timeline_open_or_stalled=state_name in (LIVE, STALLED), chunk_count=chunk_count
    )


def _whole_lane_range(state: LaneState, rows: list[dict]) -> tuple[int, int]:
    """The range a write without ``replaceRange`` replaces: the lane from its floor to
    the later of its head and the last row's end."""
    floor = _abs_ms(0, state.origin_ns)
    end = max([state.head_ms] + [int(r["end_ms"]) for r in rows] + [floor + 1])
    return floor, end


def _whole_lane_read_range(
    ctx, asset_id: str, core: dict, namespace: str, state: LaneState, *, pending: int | None = None
) -> tuple[int, int]:
    """What an unranged read of a (not range-only) lane covers: the floor to the head,
    widened by the asset's duration when known and by a pending version's staged span
    (staged rows may lie past the head)."""
    floor, end = _whole_lane_range(state, [])
    duration = _asset_duration_seconds(ctx.tenant_id, asset_id, core)
    if duration:
        end = max(end, floor + int(duration * 1000) + 1)
    if pending is not None:
        staged = _lanes.pending_range(ctx.tenant_id, asset_id, namespace, pending)
        if staged:
            end = max(end, staged[1])
    return floor, end


def _retention_ms(core: dict) -> int | None:
    seconds = core.get("analysis_retention_seconds")
    return int(seconds) * 1000 if seconds else None


def _lane_rows(
    *,
    namespace: str,
    items: list[dict],
    payloads: list[dict],
    origin_ns: int | None,
    created_by: str,
    created_by_type: str,
    run_id: str | None,
    mounts: dict[str, str | None] | None = None,
) -> list[dict]:
    """Rows as the lane stores them: deterministic id from the payload, ABSOLUTE times
    (the API's relative seconds plus the lane's origin), the author and the run."""
    rows: list[dict] = []
    origin = _origin_ms(origin_ns)
    for item, payload in zip(items, payloads, strict=True):
        start_rel, end_rel = range_to_ms(payload.get("timerange") or {})
        mount = (mounts or {}).get(str(item.get("id") or ""))
        rows.append(
            {
                "segment_id": item.get("id") or deterministic_segment_id(namespace, payload, mount),
                "start_ms": origin + start_rel,
                "end_ms": origin + end_rel,
                "payload": payload,
                "created_by": created_by,
                "created_by_type": created_by_type,
                "run_id": run_id,
            }
        )
    return rows


def _project_row(row: dict, origin_ns: int | None) -> dict:
    """Public per-segment projection: relative times, the row's ``digest`` (an edit's
    base) and the version that wrote it."""
    payload = row.get("payload") or {}
    return {
        "id": row.get("segment_id"),
        "timeRange": payload.get("timerange"),
        "startMs": _rel_ms(int(row.get("start_ms") or 0), origin_ns),
        "endMs": _rel_ms(int(row.get("end_ms") or 0), origin_ns),
        "payload": payload,
        "createdBy": row.get("created_by"),
        "createdByType": row.get("created_by_type"),
        "createdByRunId": row.get("run_id"),
        "version": int(row["ver"]) if row.get("ver") is not None else None,
        "digest": row.get("digest"),
        "chunk": row.get("chunk"),
        **({"pending": int(row["pending"])} if row.get("pending") is not None else {}),
        **({"copiedFrom": row["copied_from"]} if row.get("copied_from") else {}),
    }


def _project_summary(entry: dict, level: str, state: LaneState, origin_ns: int | None) -> dict:
    """Public projection of a ``SUM#H``/``SUM#D`` item: the lane stores absolute ms, the
    API speaks relative ms. Each entry is keyed by chunk (hour summary) or hour (day
    summary) index and names its span on the timeline plus how many rows it holds."""
    level_ms = 3_600_000 if level == "hour" else 86_400_000
    unit_ms = (state.chunk_ms or 1) if level == "hour" else 3_600_000
    out_entries = []
    for key, value in sorted((entry.get("entries") or {}).items(), key=lambda kv: int(kv[0])):
        index = int(key)
        out_entries.append(
            {
                "index": index,
                "fromMs": _rel_ms(index * unit_ms, origin_ns),
                "toMs": _rel_ms((index + 1) * unit_ms, origin_ns),
                "rows": int(value.get("rows") or 0),
                "firstMs": _rel_ms(int(value["first_ms"]), origin_ns)
                if value.get("first_ms") is not None
                else None,
                "lastEndMs": _rel_ms(int(value["last_end_ms"]), origin_ns)
                if value.get("last_end_ms") is not None
                else None,
            }
        )
    index = int(entry.get("index") or 0)
    return {
        "index": index,
        "fromMs": _rel_ms(index * level_ms, origin_ns),
        "toMs": _rel_ms((index + 1) * level_ms, origin_ns),
        "rows": sum(e["rows"] for e in out_entries),
        "entries": out_entries,
    }


def _project_version(record: dict, origin_ns: int | None) -> dict:
    """Public projection of a ``V#``/``VA#`` record (the history list). A write that stayed
    ``applying`` past the deploy's ``lane_applying_stale_seconds`` reads as ``failed`` with
    ``failedReason``; the maintenance worker settles it in storage."""
    record = present_version(record, _lanes.applying_stale_seconds)
    stamp = normalize_stamp(record.get("provenance"))
    author = record.get("author") or {}
    rng = record.get("range")
    outcome = record.get("outcome") or ("production" if record.get("kind") == "append" else None)
    return {
        "version": int(record.get("version") or 0),
        "kind": record.get("kind"),
        "outcome": outcome,
        # `state` is what the frontend's version panel reads today (production | candidate
        # | open); the lane's `outcome` is the finer record. Both until task 5.5.
        "state": {"production": "production", "pending": "candidate", "open": "open"}.get(
            outcome or "", outcome
        ),
        "segmentCount": int(record.get("segment_count") or 0),
        "chunks": [int(c) for c in record.get("span") or []],
        "range": (
            None
            if not rng
            else {
                "fromMs": _rel_ms(int(rng[0]), origin_ns),
                "toMs": _rel_ms(int(rng[1]), origin_ns),
            }
        ),
        "pending": int(record["pending"]) if record.get("pending") is not None else None,
        "createdBy": author.get("id"),
        "createdByType": author.get("type"),
        "createdAt": record.get("created_at"),
        "committedAt": record.get("committed_at"),
        "rejectedAt": record.get("rejected_at"),
        "failedReason": record.get("failed_reason"),
        "provenance": stamp,
        "producerLabel": (stamp or {}).get("producerLabel"),
    }


def _author(ctx, run_id: str | None) -> tuple[str, str, dict]:
    actor_type, principal = derive_typed_actor(
        principal_type=getattr(ctx, "principal_type", "user"),
        principal_id=getattr(ctx, "principal_id", "") or "",
        user_id=ctx.user_id or "",
        run_id=run_id,
    )
    return actor_type, principal, {"id": principal, "type": actor_type}


def _ranges_of(result: WriteResult, origin_ns: int | None) -> list[dict]:
    """The ranges a production change touched, relative — what the response reports and
    what the ``segment.range`` realtime frame will carry."""
    return [
        {"fromMs": _rel_ms(s, origin_ns), "toMs": _rel_ms(e, origin_ns)} for s, e in result.ranges
    ]


# ---------------------------------------------------------------------------
# Write — POST /segments, /segments/commit, /segments/edit
# ---------------------------------------------------------------------------


def _block_version_of(artifact) -> str | None:
    """The full ``MAJOR.MINOR.PATCH`` of the artifact the rows were checked against, if any."""
    return getattr(artifact, "resolved_version", None) or None


def check_segment_payload(validator, artifact, namespace: str, payload: dict) -> list[dict]:
    """Ask a segment's block about the author's fields, not the platform's time range.

    The one place both segment write paths (batch write and single edit) check a payload
    against its block. See :func:`domain.segment_service.block_checked_payload` for why
    ``timerange`` is left out unless the block names it.
    """
    properties = (artifact.compiled_schema or {}).get("properties") or {}
    return validator.validate_payload_against_artifact(
        artifact, namespace, block_checked_payload(payload, properties.keys())
    )


def _apply_production_write(
    ctx,
    asset_id,
    core,
    namespace,
    rows,
    *,
    start_ms,
    end_ms,
    author,
    provenance,
    now,
    kind="replace",
    block_version=None,
):
    """A direct write to production with its conflict retry; returns ``(result, error)``."""
    for attempt in range(_WRITE_ATTEMPTS):
        try:
            result = _lanes.write_range(
                ctx.tenant_id,
                asset_id,
                namespace,
                rows,
                start_ms=start_ms,
                end_ms=end_ms,
                author=author,
                provenance=provenance,
                now=now,
                kind=kind,
                block_version=block_version,
            )
        except LaneConflict as exc:
            if attempt + 1 == _WRITE_ATTEMPTS:
                return None, _chunk_conflict_response(namespace, exc.ranges, _timeline_of(core)[0])
            time.sleep(random.uniform(0.02, 0.1) * (attempt + 1))  # noqa: S311 — jitter, not security
            continue
        except LaneTooLarge as exc:
            # One segment larger than a stored item. A crowded chunk is never refused: its
            # rows continue in more items (``infra.lane_repository``).
            return None, _typed_error(
                422, ErrorCodes.SEGMENT_CHUNK_TOO_LARGE, str(exc), namespace=namespace
            )
        except LaneTransactionTooLarge as exc:
            # A direct write splits itself (``LaneRepository._split_commit``); this is
            # left for a pending version whose promote outgrows one transaction.
            return None, _typed_error(
                422,
                ErrorCodes.SEGMENT_CHUNK_TOO_LARGE,
                f"{exc}; write a narrower range per call",
                namespace=namespace,
            )
        if result.changed:
            _lanes.after_production_change(
                ctx.tenant_id, asset_id, namespace, result.chunks, retention_ms=_retention_ms(core)
            )
        return result, None
    return None, _conflict_response("the write could not be applied")  # pragma: no cover


@app.post("/assets/<asset_id>/segments")
@tracer.capture_method
def write_segments(asset_id: str):
    """Write 1..N segments of one namespace over a range — synchronous, strict, atomic."""
    ctx = get_current_context()

    raw_body = app.current_event.body or ""
    if len(raw_body.encode("utf-8", errors="ignore")) > MAX_BODY_BYTES:
        raise BadRequestError(
            f"request body exceeds {MAX_BODY_BYTES} bytes (Lambda's synchronous "
            "payload ceiling) — split the write into an assembly (commit=false, "
            "then POST /segments/commit)"
        )
    body = parse_request_body(app, WriteSegmentsRequest)
    if len(body.items) > MAX_ITEMS:
        raise BadRequestError(
            f"items exceeds the {MAX_ITEMS}-item cap (got {len(body.items)}) — "
            "split the write into an assembly (commit=false, then /segments/commit)"
        )

    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    # The namespace rule is REQUIRED on this plane: 422 no block / no usable major, 503 unavailable.
    gate_cfg, error = _resolve_write_namespace(body.namespace)
    if error is not None:
        return error
    override, error = _authorize_write_mode_override(
        ctx, body.namespace, gate_cfg, body.write_mode_override
    )
    if error is not None:
        return error
    if override is not None:
        gate_cfg = {**gate_cfg, "write_mode": override}

    # Steps 4–6 — declared targets, run verification, grant gate.
    force_candidate, execution_id, run_id, writer_run, error = _authorize_write(
        ctx, body.namespace, body.declared_write_targets, body.produced_by
    )
    if error is not None:
        return error

    # Resolve the bound artifact ONCE; validate EVERY item.
    bindings = gate_cfg.get("schema_bindings") or []
    artifact = None
    if bindings:
        artifact = _validator.artifact_for_bindings(bindings)
        if artifact is None:
            return _validation_error_response(
                [
                    {
                        "rule": "schema_unresolvable",
                        "message": (
                            f"namespace '{body.namespace}' binds a schema that could "
                            "not be resolved; nothing was written"
                        ),
                    }
                ]
            )

    def _validate_payload(payload: dict) -> list[dict]:
        if artifact is None:
            return []
        return check_segment_payload(_validator, artifact, body.namespace, payload)

    items = [item.model_dump(by_alias=False) for item in body.items]
    payloads, failures = validate_batch_items(
        items,
        asset_duration_seconds=_asset_duration_seconds(ctx.tenant_id, asset_id, core),
        validate_payload=_validate_payload,
    )
    # Reframe crop lanes: a saved plan must render (box shape and bounds; timing when
    # this one call is the whole new version — not an assembly, not a range write).
    failures = failures + validate_crop_lane(
        body.namespace,
        items,
        whole_lane=body.version is None and body.commit and body.replace_range is None,
    )
    if failures:
        return _validation_error_response(failures)

    try:
        state = _ensure_lane(ctx, asset_id, core, body.namespace, gate_cfg)
    except LaneTimeError as exc:
        return _validation_error_response([{"rule": "chunking", "message": str(exc)}])
    origin_ns = state.origin_ns

    # The range this write replaces: the one it names, or the whole lane.
    if body.replace_range is not None:
        start_ms = _abs_ms(seconds_to_ms(body.replace_range.start_seconds), origin_ns)
        end_ms = _abs_ms(seconds_to_ms(body.replace_range.end_seconds), origin_ns)
    elif _range_only(core, state):
        return _typed_error(
            422,
            ErrorCodes.REPLACE_RANGE_REQUIRED,
            f"namespace '{body.namespace}' on asset {asset_id} is written by range (the "
            "source is live or the lane is long); the write must carry replaceRange",
            namespace=body.namespace,
        )
    else:
        start_ms = end_ms = None  # decided from the rows below

    actor_type, principal, author = _author(ctx, run_id)
    rows = _lane_rows(
        namespace=body.namespace,
        items=items,
        payloads=payloads,
        origin_ns=origin_ns,
        created_by=principal,
        created_by_type=actor_type,
        run_id=run_id,
    )
    if start_ms is None:
        start_ms, end_ms = _whole_lane_range(state, rows)
    outside = [r for r in rows if not start_ms <= int(r["start_ms"]) < end_ms]
    if outside:
        return _validation_error_response(
            [
                {
                    "id": r["segment_id"],
                    "rule": "replace_range",
                    "message": "segment starts outside the range this write replaces",
                }
                for r in outside
            ]
        )

    # Reference integrity: sibling targets must exist within the
    # assembly; cross-namespace references must pin an EXISTING version.
    if artifact is not None:
        reference_fields = _validator.reference_fields_of(artifact)
        if reference_fields:
            staged_ids: set[str] = set()
            if body.version is not None:
                staged_ids = {
                    str(r["segment_id"])
                    for r in _lanes.read_range_with_pending(
                        ctx.tenant_id,
                        asset_id,
                        body.namespace,
                        start_ms,
                        end_ms,
                        pending=body.version,
                    ).rows
                }

            def _version_exists(ref_namespace: str, ref_version: int) -> bool:
                return (
                    _lanes.get_version(ctx.tenant_id, asset_id, ref_namespace, ref_version)
                    is not None
                    or _repository.get_meta_version(
                        ctx.tenant_id, asset_id, ref_namespace, ref_version
                    )
                    is not None
                )

            ref_failures = validate_reference_integrity(
                payloads,
                namespace=body.namespace,
                reference_fields=reference_fields,
                batch_ids={str(item["id"]) for item in items if item.get("id")},
                staged_ids=staged_ids,
                version_exists=_version_exists,
            )
            if ref_failures:
                return _validation_error_response(ref_failures)

    # The gate decides whether the write reaches production.
    compliance = "compliant" if artifact is not None else "unvalidated"
    held = _held_for_review(ctx.tenant_id, asset_id, body.namespace, state)
    decision = _gate_outcome(
        gate_cfg,
        compliance=compliance,
        confidence=body.confidence,
        force_candidate=force_candidate,
        destination="candidate" if held else body.destination,
    )
    outcome = decision.outcome
    gate_reason = _gate_reason(
        gate_cfg,
        decision,
        force_candidate=force_candidate,
        held_for_review=held,
    )
    now = utc_iso()
    provenance = _provenance_of(
        ctx, body.produced_by, run_id=run_id, writer_run=writer_run, now=now
    )

    def _reply(version, alias, count, *, committed, changed=True, ranges=None, status=201):
        return json_response(
            data={
                "assetId": asset_id,
                "namespace": body.namespace,
                "version": version,
                "alias": alias,
                "segmentCount": count,
                "segmentIds": [r["segment_id"] for r in rows],
                "committed": committed,
                "changed": changed,
                "ranges": ranges or [],
                "gateReason": gate_reason if committed else "staged_not_committed",
                "complianceStatus": compliance,
                "validationErrors": [],
            },
            status_code=status,
        )

    # An assembly: stage this call's rows under its open version.
    if body.version is not None or not body.commit:
        try:
            version = _lanes.stage_pending(
                ctx.tenant_id,
                asset_id,
                body.namespace,
                rows,
                start_ms=start_ms,
                end_ms=end_ms,
                author=author,
                provenance=provenance,
                now=now,
                kind="replace",
                outcome="open",
                pending=body.version,
                block_version=_block_version_of(artifact),
            )
        except NotPending:
            return _conflict_response(
                f"version {body.version} is not an open assembly of namespace '{body.namespace}'"
            )
        except AssemblyExpired as exc:
            return _assembly_expired_response(body.namespace, body.version, exc)
        except LaneTooLarge as exc:
            return _typed_error(422, ErrorCodes.SEGMENT_CHUNK_TOO_LARGE, str(exc))
        if not body.commit:
            return _reply(version, "open", len(rows), committed=False)
        # a closing call: commit what the assembly holds (this call's rows included)
        return _commit_pending(
            ctx,
            asset_id,
            core,
            body.namespace,
            version,
            outcome=outcome,
            gate_reason=gate_reason,
            compliance=compliance,
            actor=(actor_type, principal),
            author=author,
            run_id=run_id,
            execution_id=execution_id,
            provenance=provenance,
            now=now,
        )

    # One committed call: production, or held as a pending version.
    if outcome != OUTCOME_PRODUCTION:
        try:
            version = _lanes.stage_pending(
                ctx.tenant_id,
                asset_id,
                body.namespace,
                rows,
                start_ms=start_ms,
                end_ms=end_ms,
                author=author,
                provenance=provenance,
                now=now,
                kind="replace",
                outcome="pending",
                block_version=_block_version_of(artifact),
            )
        except LaneTooLarge as exc:
            return _typed_error(422, ErrorCodes.SEGMENT_CHUNK_TOO_LARGE, str(exc))
        _emit_committed(
            ctx,
            asset_id,
            body.namespace,
            version,
            OUTCOME_CANDIDATE,
            len(rows),
            gate_reason,
            (actor_type, principal),
            run_id=run_id,
            compliance_status=compliance,
            execution_id=execution_id,
            provenance=provenance,
        )
        return _reply(version, OUTCOME_CANDIDATE, len(rows), committed=True)

    result, error = _apply_production_write(
        ctx,
        asset_id,
        core,
        body.namespace,
        rows,
        start_ms=start_ms,
        end_ms=end_ms,
        author=author,
        provenance=provenance,
        now=now,
        block_version=_block_version_of(artifact),
    )
    if error is not None:
        return error
    ranges = _ranges_of(result, origin_ns)
    if result.changed:
        _emit_committed(
            ctx,
            asset_id,
            body.namespace,
            result.version,
            OUTCOME_PRODUCTION,
            result.segment_count,
            gate_reason,
            (actor_type, principal),
            run_id=run_id,
            compliance_status=compliance,
            execution_id=execution_id,
            provenance=provenance,
            ranges=ranges,
        )
    return _reply(
        result.version,
        OUTCOME_PRODUCTION,
        result.segment_count,
        committed=True,
        changed=result.changed,
        ranges=ranges,
    )


def _commit_pending(
    ctx,
    asset_id,
    core,
    namespace,
    version,
    *,
    outcome,
    gate_reason,
    compliance,
    actor,
    author,
    run_id,
    execution_id,
    provenance,
    now,
):
    """Commit a staged version: apply it to production when the gate allows, else hold it
    as a pending version for review. Shared by the closing call of an assembly and
    ``POST /segments/commit``."""
    origin_ns, _ = _timeline_of(core)
    if outcome != OUTCOME_PRODUCTION:
        try:
            _lanes.hold_pending(ctx.tenant_id, asset_id, namespace, version, now=now)
        except AssemblyExpired as exc:
            return _assembly_expired_response(namespace, version, exc)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            return _conflict_response(
                f"version {version} of namespace '{namespace}' is not an open assembly"
            )
        record = _lanes.get_version(ctx.tenant_id, asset_id, namespace, version) or {}
        count = int(record.get("segment_count") or 0)
        _emit_committed(
            ctx,
            asset_id,
            namespace,
            version,
            OUTCOME_CANDIDATE,
            count,
            gate_reason,
            actor,
            run_id=run_id,
            compliance_status=compliance,
            execution_id=execution_id,
            provenance=provenance,
        )
        return json_response(
            data={
                "assetId": asset_id,
                "namespace": namespace,
                "version": version,
                "alias": OUTCOME_CANDIDATE,
                "segmentCount": count,
                "committed": True,
                "changed": True,
                "ranges": [],
                "gateReason": gate_reason,
                "complianceStatus": compliance,
            }
        )
    try:
        result = _lanes.promote(ctx.tenant_id, asset_id, namespace, version, author=author, now=now)
    except NotPending:
        return _typed_error(
            409,
            ErrorCodes.SEGMENT_VERSION_NOT_PENDING,
            f"version {version} of namespace '{namespace}' is not pending",
            namespace=namespace,
            version=version,
        )
    except PendingConflict as exc:
        return _chunk_conflict_response(namespace, exc.ranges, origin_ns)
    except LaneTransactionTooLarge as exc:
        return _typed_error(
            422, ErrorCodes.SEGMENT_CHUNK_TOO_LARGE, f"{exc}; write narrower ranges per call"
        )
    if result.changed:
        _lanes.after_production_change(
            ctx.tenant_id, asset_id, namespace, result.chunks, retention_ms=_retention_ms(core)
        )
        _emit_committed(
            ctx,
            asset_id,
            namespace,
            result.version,
            OUTCOME_PRODUCTION,
            result.segment_count,
            gate_reason,
            actor,
            run_id=run_id,
            compliance_status=compliance,
            execution_id=execution_id,
            provenance=provenance,
            ranges=_ranges_of(result, origin_ns),
        )
    return json_response(
        data={
            "assetId": asset_id,
            "namespace": namespace,
            "version": result.version,
            "pendingVersion": version,
            "alias": OUTCOME_PRODUCTION,
            "segmentCount": result.segment_count,
            "committed": True,
            "changed": result.changed,
            "ranges": _ranges_of(result, origin_ns),
            "gateReason": gate_reason,
            "complianceStatus": compliance,
        }
    )


@app.post("/assets/<asset_id>/segments/commit")
@tracer.capture_method
def commit_segments(asset_id: str):
    """Commit an assembly written with ``commit=false``: its staged rows are
    applied like a promote — a per-chunk compare-and-swap, nothing else moves."""
    ctx = get_current_context()
    body = parse_request_body(app, CommitSegmentsRequest)
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    gate_cfg, error = _resolve_write_namespace(body.namespace)
    if error is not None:
        return error
    override, error = _authorize_write_mode_override(
        ctx, body.namespace, gate_cfg, body.write_mode_override
    )
    if error is not None:
        return error
    if override is not None:
        gate_cfg = {**gate_cfg, "write_mode": override}

    force_candidate, execution_id, run_id, writer_run, error = _authorize_write(
        ctx, body.namespace, body.declared_write_targets, body.produced_by
    )
    if error is not None:
        return error
    now = utc_iso()
    # The stamp reported AT COMMIT; a commit never re-attributes rows it did not write.
    commit_provenance = _provenance_of(
        ctx, body.produced_by, run_id=run_id, writer_run=writer_run, now=now
    )

    record = _lanes.get_version(ctx.tenant_id, asset_id, body.namespace, body.version)
    if record is None:
        raise NotFoundError(
            f"Version {body.version} of namespace '{body.namespace}' has no staged rows"
        )
    expires_at = record.get("expires_at")
    if expires_at is not None and int(expires_at) <= int(time.time()):
        return _assembly_expired_response(body.namespace, body.version, None)
    if record.get("outcome") not in ("open", "pending"):
        return _typed_error(
            409,
            ErrorCodes.SEGMENT_VERSION_NOT_PENDING,
            f"version {body.version} of namespace '{body.namespace}' is not open",
            namespace=body.namespace,
            version=body.version,
        )

    raw_bindings = gate_cfg.get("schema_bindings") or []
    bindings = raw_bindings if isinstance(raw_bindings, list) else []
    has_validatable_binding = any(isinstance(binding, dict) for binding in bindings)
    if raw_bindings and not has_validatable_binding:
        logger.warning(
            "Malformed schema_bindings on commit — recording 'unvalidated' rather than 'compliant'",
            extra={"asset_id": asset_id, "namespace": body.namespace, "version": body.version},
        )
    compliance = "compliant" if has_validatable_binding else "unvalidated"
    held = _held_for_review(ctx.tenant_id, asset_id, body.namespace)
    decision = _gate_outcome(
        gate_cfg,
        compliance=compliance,
        confidence=body.confidence,
        force_candidate=force_candidate,
        destination="candidate" if held else body.destination,
    )
    gate_reason = _gate_reason(
        gate_cfg,
        decision,
        force_candidate=force_candidate,
        held_for_review=held,
    )
    actor_type, principal, author = _author(ctx, run_id)
    return _commit_pending(
        ctx,
        asset_id,
        core,
        body.namespace,
        body.version,
        outcome=decision.outcome,
        gate_reason=gate_reason,
        compliance=compliance,
        actor=(actor_type, principal),
        author=author,
        run_id=run_id,
        execution_id=execution_id,
        provenance=commit_provenance,
        now=now,
    )


@app.post("/assets/<asset_id>/segments/edit")
@tracer.capture_method
def edit_segment(asset_id: str):
    """Change one row in place: read its chunk, refuse only if THAT ROW moved, write it."""
    ctx = get_current_context()
    body = parse_request_body(app, EditSegmentRequest)
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    gate_cfg, error = _resolve_write_namespace(body.namespace)
    if error is not None:
        return error
    try:
        assert_write_grant(
            resolve_effective_grants(ctx),
            body.namespace,
            grant_tenant_id=ctx.tenant_id,
            resource_tenant_id=ctx.tenant_id,
            scope="asset",
        )
    except MetadataGrantDenied as exc:
        return _forbidden_response(str(exc))
    except Exception:  # noqa: BLE001 — unresolved authority must fail closed
        logger.warning(
            "Could not resolve the segment edit grant",
            extra={"namespace": body.namespace},
            exc_info=True,
        )
        return _forbidden_response(
            f"write grant for namespace '{body.namespace}' could not be verified"
        )

    bindings = gate_cfg.get("schema_bindings") or []
    if not isinstance(bindings, list) or not bindings:
        return _edit_error_response(
            422,
            ErrorCodes.SEGMENT_SCHEMA_UNAVAILABLE,
            f"namespace '{body.namespace}' has no resolvable schema binding; nothing was written",
        )
    try:
        artifact = _validator.artifact_for_bindings(bindings)
    except Exception:  # noqa: BLE001 — schema authority must fail closed
        logger.warning(
            "Compiled schema resolution failed for a segment edit",
            extra={"namespace": body.namespace},
            exc_info=True,
        )
        artifact = None
    if artifact is None:
        return _edit_error_response(
            422,
            ErrorCodes.SEGMENT_SCHEMA_UNAVAILABLE,
            f"namespace '{body.namespace}' binds a schema that could not be resolved; nothing was written",
        )

    editable_fields = set(_validator.editable_fields_of(artifact))
    refused = sorted(set(body.changes) - editable_fields)
    if refused:
        return _edit_error_response(
            422,
            ErrorCodes.SEGMENT_FIELD_NOT_EDITABLE,
            "one or more changed fields are not schema-editable; nothing was written",
            details={"namespace": body.namespace, "fields": refused},
            validation_errors=[
                {
                    "field": field,
                    "rule": "editable",
                    "message": "field is not editable in the active schema",
                }
                for field in refused
            ],
        )

    state = _lanes.get_state(ctx.tenant_id, asset_id, body.namespace)
    if state is None:
        raise NotFoundError(f"Namespace '{body.namespace}' has no segments on asset {asset_id}")
    origin_ns = state.origin_ns
    start_abs = _abs_ms(body.start_ms, origin_ns)
    # Only the chunk of the row's start is read: the rows that START at that instant.
    current = _lanes.read_range(
        ctx.tenant_id, asset_id, body.namespace, start_abs, start_abs + 1, consistent=True
    ).rows
    at_start = [r for r in current if int(r["start_ms"]) == start_abs]
    matches = [r for r in at_start if r["segment_id"] == body.segment_id]
    if not matches:
        raise NotFoundError(
            f"Segment {body.segment_id} was not found in {body.namespace} at {body.start_ms} ms"
        )
    row = matches[0]
    if row["digest"] != body.base_digest:
        return _chunk_conflict_response(body.namespace, [(start_abs, start_abs + 1)], origin_ns)

    payload = dict(row.get("payload") or {})
    for field, value in body.changes.items():
        if value is None:
            payload.pop(field, None)
        else:
            payload[field] = value
    items = [
        {
            "id": r["segment_id"],
            "timeRange": (r.get("payload") or {}).get("timerange"),
            "payload": payload if r is row else dict(r.get("payload") or {}),
        }
        for r in at_start
    ]

    def _validate_payload(p: dict) -> list[dict]:
        return check_segment_payload(_validator, artifact, body.namespace, p)

    payloads, failures = validate_batch_items(
        items,
        asset_duration_seconds=_asset_duration_seconds(ctx.tenant_id, asset_id, core),
        validate_payload=_validate_payload,
    )
    # A crop lane's boxes are checked on the rows this edit rewrites. An edit here
    # rewrites only the rows at its start, not the whole lane, so the plan's timing
    # (checked on a whole-lane write and again by the render node) is not re-judged.
    failures = failures + validate_crop_lane(body.namespace, items, whole_lane=False)
    if failures:
        return _validation_error_response(failures)

    reference_fields = _validator.reference_fields_of(artifact)
    if reference_fields:

        def _version_exists(ref_namespace: str, ref_version: int) -> bool:
            return (
                _lanes.get_version(ctx.tenant_id, asset_id, ref_namespace, ref_version) is not None
                or _repository.get_meta_version(ctx.tenant_id, asset_id, ref_namespace, ref_version)
                is not None
            )

        ref_failures = validate_reference_integrity(
            payloads,
            namespace=body.namespace,
            reference_fields=reference_fields,
            batch_ids={item["id"] for item in items},
            staged_ids=set(),
            version_exists=_version_exists,
        )
        if ref_failures:
            return _validation_error_response(ref_failures)

    held = _held_for_review(ctx.tenant_id, asset_id, body.namespace, state)
    decision = _gate_outcome(
        gate_cfg,
        compliance="compliant",
        confidence=None,
        force_candidate=False,
        destination="candidate" if held else body.destination,
    )
    outcome = decision.outcome
    gate_reason = _gate_reason(gate_cfg, decision, force_candidate=False, held_for_review=held)
    actor_type, principal, author = _author(ctx, None)
    now = utc_iso()
    provenance = _provenance_of(ctx, None, run_id=None, writer_run=None, now=now)
    # The edited row keeps its id (identity carried through the change — what makes a
    # diff report it as `changed`); the others at the same instant are rewritten as they
    # were and the lane skips them as identical.
    rows = []
    for r, p in zip(at_start, payloads, strict=True):
        rows.append(
            {
                "segment_id": r["segment_id"],
                "start_ms": int(r["start_ms"]),
                "end_ms": int(r["end_ms"])
                if r is not row
                else start_abs + range_to_ms(p["timerange"])[1] - range_to_ms(p["timerange"])[0],
                "payload": p,
                "created_by": principal if r is row else r.get("created_by"),
                "created_by_type": actor_type if r is row else r.get("created_by_type"),
                "run_id": None if r is row else r.get("run_id"),
            }
        )

    if outcome != OUTCOME_PRODUCTION:
        version = _lanes.stage_pending(
            ctx.tenant_id,
            asset_id,
            body.namespace,
            rows,
            start_ms=start_abs,
            end_ms=start_abs + 1,
            author=author,
            provenance=provenance,
            now=now,
            kind="edit",
            outcome="pending",
            block_version=_block_version_of(artifact),
        )
        alias = OUTCOME_CANDIDATE
        count = len(rows)
        ranges = None
    else:
        result, error = _apply_production_write(
            ctx,
            asset_id,
            core,
            body.namespace,
            rows,
            start_ms=start_abs,
            end_ms=start_abs + 1,
            author=author,
            provenance=provenance,
            now=now,
            kind="edit",
            block_version=_block_version_of(artifact),
        )
        if error is not None:
            return error
        version, alias, count = result.version, OUTCOME_PRODUCTION, result.segment_count
        ranges = _ranges_of(result, origin_ns)
    _emit_committed(
        ctx,
        asset_id,
        body.namespace,
        version,
        alias,
        count,
        gate_reason,
        (actor_type, principal),
        run_id=None,
        compliance_status="compliant",
        provenance=provenance,
        ranges=ranges,
    )
    response = EditSegmentResponse(
        asset_id=asset_id,
        namespace=body.namespace,
        version=version,
        alias=alias,
        segment_count=count,
        gate_reason=gate_reason,
    )
    return json_response(data=response.model_dump(by_alias=True), status_code=201)


# ---------------------------------------------------------------------------
# Read — GET /segments, /segments/pending, /marker-bars
# ---------------------------------------------------------------------------


def _int_param(params: dict, name: str) -> int | None:
    raw = params.get(name)
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise BadRequestError(f"{name} must be an integer") from exc


def _alias_rows(ctx, asset_id: str) -> list[dict]:
    """The alias map's unit: the ``LANE#`` directory rows with their ``STATE`` (one batch
    read), never a lane's rows. ``production`` is the lane's latest version when it has
    rows; ``candidate`` is its newest pending version (read only for lanes that have
    one)."""
    out = []
    for lane in _lanes.list_lane_states(ctx.tenant_id, asset_id):
        namespace = str(lane.get("namespace") or "")
        production_count = int(lane.get("production_count") or 0)
        pending_count = int(lane.get("pending_count") or 0)
        candidate = None
        if pending_count > 0:
            newest, _ = _lanes.list_pending(ctx.tenant_id, asset_id, namespace, limit=1)
            if newest:
                candidate = int(newest[0]["version"])
        out.append(
            {
                "namespace": namespace,
                "production": int(lane.get("latest") or 0) if production_count else None,
                "production_count": production_count,
                "candidate": candidate,
                "candidate_count": 0,
                "pending_count": pending_count,
                "latest": int(lane.get("latest") or 0),
                "chunk_ms": lane.get("chunk_ms"),
                "head_ms": lane.get("head_ms"),
                "updated_at": lane.get("updated_at"),
                "review_hold": lane.get("review_hold"),
            }
        )
    return out


def _review_hold_of(groups: list[dict], namespace: str) -> dict | None:
    lane = next((g for g in groups if g.get("namespace") == namespace), None)
    return (lane or {}).get("reviewHold")


@app.get("/assets/<asset_id>/segments")
@tracer.capture_method
def list_asset_segments(asset_id: str):
    """Alias map (every lane's state) + one namespace's rows by range.

    ``namespace`` with ``fromMs``/``toMs`` (relative ms) reads the chunks of that range —
    at production, at ``version``, or with pending version ``pending`` applied;
    ``consistent=true`` for a realtime frame's fetch; ``summary=hour|day`` reads the
    lane's ``SUM#`` items instead. Without a range the lane is paged whole (``cursor``),
    which a range-only lane refuses with ``400 RANGE_REQUIRED``.
    """
    ctx = get_current_context()
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    params = app.current_event.query_string_parameters or {}
    namespace = params.get("namespace")
    alias_name = params.get("alias", "production")
    if alias_name not in ("production", "candidate"):
        raise BadRequestError("alias must be 'production' or 'candidate'")
    # ``version=`` reads one lane at a PINNED version instead of through an alias —
    # what a pipeline replay needs to see exactly the rows the original run saw.
    # Mutually exclusive with ``alias`` because they answer
    # different questions and a caller passing both has not decided which.
    if params.get("version") is not None:
        if not namespace:
            raise BadRequestError("version requires namespace — versions are per-namespace")
        if "alias" in params:
            raise BadRequestError("pass either alias or version, not both")
    cursor = params.get("cursor")
    if cursor and not namespace:
        raise BadRequestError("cursor requires namespace — cursors are per-namespace")
    limit = parse_page_size(
        params, "limit", "pageSize", default=_DEFAULT_PAGE_SIZE, maximum=_MAX_PAGE_SIZE
    )

    alias_rows = _alias_rows(ctx, asset_id)
    groups = group_alias_map(alias_rows)
    for group, row in zip(
        groups,
        sorted(alias_rows, key=lambda r: (derive_group(r["namespace"]), r["namespace"])),
        strict=True,
    ):
        group["pendingCount"] = row["pending_count"]
        group["chunkMs"] = None if row["chunk_ms"] is None else int(row["chunk_ms"])
    _drop_released_holds(ctx.tenant_id, groups)
    data: dict = {"groups": groups}
    if not namespace:
        return json_response(data=data, preserve_keys={"payload", "timeRange"})

    state = _lanes.get_state(ctx.tenant_id, asset_id, namespace)
    if state is None or state.purged_at:
        raise NotFoundError(f"Namespace '{namespace}' has no segments on asset {asset_id}")
    origin_ns = state.origin_ns
    from_ms, to_ms = _int_param(params, "fromMs"), _int_param(params, "toMs")
    version = _int_param(params, "version")
    if version is not None:
        if version < 1:
            raise BadRequestError("version must be >= 1")
        if _lanes.get_version(ctx.tenant_id, asset_id, namespace, version) is None:
            raise NotFoundError(f"Version {version} of namespace '{namespace}' does not exist")
        alias_name = "version"
    pending = _int_param(params, "pending")
    consistent = str(params.get("consistent") or "").lower() in ("1", "true")
    summary = params.get("summary")

    if alias_name == "candidate" and pending is None:
        newest, _ = _lanes.list_pending(ctx.tenant_id, asset_id, namespace, limit=1)
        if not newest:
            data["segments"] = {
                "namespace": namespace,
                "alias": "candidate",
                "version": None,
                "items": [],
                "pagination": {"nextCursor": None, "hasMore": False, "pageSize": limit},
                "reviewHold": _review_hold_of(groups, namespace),
            }
            return json_response(data=data, preserve_keys={"payload", "timeRange"})
        pending = int(newest[0]["version"])

    if summary:
        if summary not in ("hour", "day"):
            raise BadRequestError("summary must be 'hour' or 'day'")
        if from_ms is None or to_ms is None:
            raise BadRequestError("summary requires fromMs and toMs")
        entries = _lanes.read_summaries(
            ctx.tenant_id,
            asset_id,
            namespace,
            _abs_ms(from_ms, origin_ns),
            _abs_ms(to_ms, origin_ns),
            level=summary,
        )
        data["summary"] = {
            "namespace": namespace,
            "level": summary,
            "items": [_project_summary(e, summary, state, origin_ns) for e in entries],
        }
        return json_response(data=data)

    if (from_ms is None) != (to_ms is None):
        raise BadRequestError("fromMs and toMs go together")
    if from_ms is None:
        if _range_only(core, state):
            return _typed_error(
                400,
                ErrorCodes.RANGE_REQUIRED,
                f"namespace '{namespace}' on asset {asset_id} is read by range; give fromMs and toMs",
                namespace=namespace,
            )
        # A whole, not range-only, lane paged by a cursor that is an offset into the
        # lane's rows in start order (a VoD title: at most a few thousand rows).
        start_abs, end_abs = _whole_lane_read_range(
            ctx, asset_id, core, namespace, state, pending=pending
        )
        offset = int(cursor or 0)
    else:
        if to_ms <= from_ms:
            raise BadRequestError("toMs must be after fromMs")
        if consistent and state.chunk_ms and (to_ms - from_ms) > 10 * state.chunk_ms:
            raise BadRequestError("a consistent read covers at most 10 chunks")
        start_abs, end_abs = _abs_ms(from_ms, origin_ns), _abs_ms(to_ms, origin_ns)
        offset = 0

    if pending is not None:
        read = _lanes.read_range_with_pending(
            ctx.tenant_id, asset_id, namespace, start_abs, end_abs, pending=pending, consistent=True
        )
        shown_version = pending
        alias_name = "candidate"
    else:
        read = _lanes.read_range(
            ctx.tenant_id,
            asset_id,
            namespace,
            start_abs,
            end_abs,
            version=version,
            consistent=consistent,
            now_ms=int(time.time() * 1000),
        )
        shown_version = version if version is not None else (state.latest or None)
    rows = read.rows
    page = rows[offset : offset + limit] if from_ms is None else rows
    next_cursor = str(offset + limit) if from_ms is None and offset + limit < len(rows) else None
    data["segments"] = {
        "namespace": namespace,
        "alias": alias_name,
        "version": shown_version,
        "items": [_project_row(r, origin_ns) for r in page],
        "chunkRevs": {str(c): int(rev) for c, rev in read.chunk_revs.items()},
        "range": (None if from_ms is None else {"fromMs": from_ms, "toMs": to_ms}),
        "pagination": {
            "nextCursor": next_cursor,
            "hasMore": next_cursor is not None,
            "pageSize": limit,
        },
        # The review the lane is held for (plan), so an editor can say why Approve is
        # not available. Same projection as the lane's entry in ``groups``.
        "reviewHold": _review_hold_of(groups, namespace),
    }
    # `preserve_keys` on `payload` and `timeRange`: both subtrees are keyed by SCHEMA
    # field names, not service-internal names, so camelCasing would rename the
    # author's own fields on the way out (and break the read-modify-write round trip).
    return json_response(data=data, preserve_keys={"payload", "timeRange"})


@app.get("/assets/<asset_id>/segments/pending")
@tracer.capture_method
def list_pending_segment_versions(asset_id: str):
    """A namespace's pending versions, newest first, paged."""
    ctx = get_current_context()
    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    params = app.current_event.query_string_parameters or {}
    namespace = params.get("namespace")
    if not namespace:
        raise BadRequestError("namespace query parameter is required")
    state = _lanes.get_state(ctx.tenant_id, asset_id, namespace)
    if state is None:
        raise NotFoundError(f"Namespace '{namespace}' has no segments on asset {asset_id}")
    limit = parse_page_size(params, "limit", "pageSize", default=50, maximum=_MAX_PAGE_SIZE)
    records, next_cursor = _lanes.list_pending(
        ctx.tenant_id, asset_id, namespace, limit=limit, cursor=params.get("cursor")
    )
    return json_response(
        data={
            "namespace": namespace,
            # The same projection as the history list, plus when the version was held: the
            # panel's pending section names the producer and the range exactly as the
            # history does.
            "items": [
                {**_project_version(r, state.origin_ns), "heldAt": r.get("held_at")}
                for r in records
            ],
            "pagination": {
                "nextCursor": next_cursor,
                "hasMore": next_cursor is not None,
                "pageSize": limit,
            },
        }
    )


@app.get("/assets/<asset_id>/marker-bars")
@tracer.capture_method
def list_asset_marker_bars(asset_id: str):
    """The asset's marker-bar projection — ONE lane list for every surface.

    Reads the ``LANE#`` directory (one small row per lane), never a lane's rows. Display
    metadata is a best-effort overlay: if the Schema Service catalog read fails, lanes
    fall back to a humanized namespace, the dotted group prefix and a hierarchy-derived
    colour token. Decoration, never a gate.
    """
    ctx = get_current_context()
    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    alias_rows = _alias_rows(ctx, asset_id)
    try:
        records = _namespace_catalog.resolve()
    except Exception:  # noqa: BLE001 — the overlay is decoration, never a gate
        logger.warning("namespace catalog resolver failed; deriving lane display", exc_info=True)
        records = {}
    bars = project_marker_bars(
        alias_rows,
        records,
        editability=_resolve_editability(
            ctx,
            sorted({str(row.get("namespace")) for row in alias_rows if row.get("namespace")}),
        ),
        edit_endpoint=f"assets/{asset_id}/segments/edit",
    )
    return json_response(data={"bars": bars}, preserve_keys={"levels", "constraints"})


# ---------------------------------------------------------------------------
# History — /segments/versions, /segments/compare, /segments/diff
# ---------------------------------------------------------------------------


def _review_gate(
    ctx, namespace: str, state: LaneState, versions: list[int]
) -> tuple[Response | None, bool]:
    """A lane held for review moves only to the version the review approved (plan).

    ``versions`` are the pending numbers a promote applies (what a review pins), or
    ``[0]`` for a revert/restore, which no review pins. Answers ``(refusal, release)``:
    a 409 to return before anything is written, or whether to clear the hold after.
    """
    hold = state.review_hold
    if not isinstance(hold, dict) or not hold.get("review_id"):
        return None, False
    pin = _review_reader.get(ctx.tenant_id, str(hold["review_id"]))
    release = False
    for version in versions:
        verdict = decide_repoint(hold, pin, version)
        if not verdict.allowed:
            return (
                Response(
                    status_code=409,
                    content_type=content_types.APPLICATION_JSON,
                    body=json.dumps(
                        {
                            "error": {
                                "code": verdict.code,
                                "message": verdict.message,
                                "details": {
                                    "namespace": namespace,
                                    "reviewId": hold.get("review_id"),
                                    "reviewVersion": int(hold.get("version") or 0),
                                },
                            }
                        }
                    ),
                ),
                False,
            )
        release = release or verdict.release
    return None, release


def _lane_or_404(ctx, asset_id: str, namespace: str) -> LaneState:
    state = _lanes.get_state(ctx.tenant_id, asset_id, namespace)
    if state is None or state.purged_at:
        raise NotFoundError(f"Namespace '{namespace}' has no segments on asset {asset_id}")
    return state


def _optional_range(params: dict, state: LaneState, core: dict) -> tuple[int, int]:
    """``fromMs``/``toMs`` as absolute ms, required on a range-only lane; the whole lane
    otherwise."""
    from_ms, to_ms = _int_param(params, "fromMs"), _int_param(params, "toMs")
    if from_ms is None or to_ms is None:
        if _range_only(core, state):
            raise BadRequestError("fromMs and toMs are required on a lane read by range")
        return _whole_lane_range(state, [])  # the production head bounds history reads
    if to_ms <= from_ms:
        raise BadRequestError("toMs must be after fromMs")
    return _abs_ms(from_ms, state.origin_ns), _abs_ms(to_ms, state.origin_ns)


@app.get("/assets/<asset_id>/segments/versions")
@tracer.capture_method
def list_segment_versions(asset_id: str):
    """A namespace's version history, newest first, paged — edits only; ``appends=true``
    lists the window appends instead."""
    ctx = get_current_context()
    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    params = app.current_event.query_string_parameters or {}
    namespace = params.get("namespace")
    if not namespace:
        raise BadRequestError("namespace query parameter is required")
    state = _lane_or_404(ctx, asset_id, namespace)
    limit = parse_page_size(params, "limit", "pageSize", default=50, maximum=_MAX_PAGE_SIZE)
    appends = str(params.get("appends") or "").lower() in ("1", "true")
    records, next_cursor = _lanes.list_versions(
        ctx.tenant_id,
        asset_id,
        namespace,
        limit=limit,
        cursor=params.get("cursor"),
        appends=appends,
    )
    items = [_project_version(r, state.origin_ns) for r in records]
    return json_response(
        data={
            "namespace": namespace,
            "production": state.latest if state.production_count else None,
            "latest": state.latest,
            "pendingCount": state.pending_count,
            "candidates": [i["version"] for i in items if i["outcome"] == "pending"],
            "items": items,
            "pagination": {
                "nextCursor": next_cursor,
                "hasMore": next_cursor is not None,
                "pageSize": limit,
            },
        }
    )


@app.get("/assets/<asset_id>/segments/compare")
@tracer.capture_method
def compare_segment_versions(asset_id: str):
    """Time-aligned comparison of two lanes (or two versions of one) over a range."""
    from domain.lane_compare import compare_lane_versions

    ctx = get_current_context()
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    params = app.current_event.query_string_parameters or {}
    ns_a, ns_b = params.get("a"), params.get("b")
    if not ns_a or not ns_b:
        raise BadRequestError("a and b (namespaces) query parameters are required")
    try:
        min_iou = float(params.get("minIou") or 0.3)
    except ValueError as exc:
        raise BadRequestError("minIou must be a number") from exc
    if not 0.0 < min_iou <= 1.0:
        raise BadRequestError("minIou must be in (0, 1]")

    sides = []
    for namespace, raw_version in ((ns_a, params.get("aVersion")), (ns_b, params.get("bVersion"))):
        state = _lane_or_404(ctx, asset_id, namespace)
        version = None
        if raw_version:
            try:
                version = int(raw_version)
            except ValueError as exc:
                raise BadRequestError("aVersion/bVersion must be integers") from exc
            if version > state.latest:
                raise NotFoundError(f"Version {version} of namespace '{namespace}' does not exist")
        start_abs, end_abs = _optional_range(params, state, core)
        rows = _lanes.read_range(
            ctx.tenant_id, asset_id, namespace, start_abs, end_abs, version=version
        ).rows
        sides.append(({"namespace": namespace, "version": version or state.latest}, rows))

    (meta_a, rows_a), (meta_b, rows_b) = sides
    return json_response(
        data={"a": meta_a, "b": meta_b, **compare_lane_versions(rows_a, rows_b, min_iou=min_iou)},
        preserve_keys={"fields"},
    )


@app.get("/assets/<asset_id>/segments/diff")
@tracer.capture_method
def diff_segment_namespace(asset_id: str):
    """Id-level diff of two versions over the chunks changed between them (optionally
    within ``fromMs``/``toMs``): added / removed / changed."""
    ctx = get_current_context()
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    params = app.current_event.query_string_parameters or {}
    namespace = params.get("namespace")
    from_v, to_v = _int_param(params, "from"), _int_param(params, "to")
    if not namespace or from_v is None or to_v is None:
        raise BadRequestError("namespace, from and to query parameters are required")
    state = _lane_or_404(ctx, asset_id, namespace)
    start_abs, end_abs = _optional_range(params, state, core)
    rows_a = _lanes.read_range(
        ctx.tenant_id, asset_id, namespace, start_abs, end_abs, version=from_v
    ).rows
    rows_b = _lanes.read_range(
        ctx.tenant_id, asset_id, namespace, start_abs, end_abs, version=to_v
    ).rows
    if not rows_a and not rows_b:
        raise NotFoundError(f"Versions {from_v}/{to_v} of namespace '{namespace}' have no rows")
    diff = diff_segment_versions(rows_a, rows_b)
    return json_response(data={"namespace": namespace, "from": from_v, "to": to_v, **diff})


# ---------------------------------------------------------------------------
# Promote, reject, revert, restore
# ---------------------------------------------------------------------------


def _alias_moved(ctx, asset_id, namespace, action, to_version, principal, actor_type, now):
    publish_event(
        make_metadata_event(
            "alias_moved",
            {
                "tenant_id": ctx.tenant_id,
                "scope": "asset",
                "grain": "segment",
                "resource_id": namespace,
                "asset_id": asset_id,
                "namespace": namespace,
                "alias": "production",
                "action": action,
                # The contract REQUIRES ``from_version``. A segment lane's production is
                # per chunk, so there is no single version it pointed at before; it is an
                # explicit null (``make_metadata_event`` drops ``None`` keys).
                "from_version": KEEP_NULL,
                "to_version": to_version,
                "actor": {"type": "human", "id": principal, "principal_type": actor_type},
                "at": now,
            },
        )
    )


@app.post("/assets/<asset_id>/segments/promote")
@tracer.capture_method
def promote_segment_version(asset_id: str):
    """Apply one or several pending versions. Each is a per-chunk compare-and-swap
    on the rows it was built on; a version whose rows changed underneath answers 409
    naming the ranges, and the others still apply."""
    ctx = get_current_context()
    body = parse_request_body(app, PromoteSegmentsRequest)
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    gate_cfg, error = _resolve_lane_namespace(body.namespace)
    if error is not None:
        return error
    state = _lane_or_404(ctx, asset_id, body.namespace)
    refusal, release_hold = _review_gate(ctx, body.namespace, state, list(body.all_versions()))
    if refusal is not None:
        return refusal
    actor_type, principal, author = _author(ctx, None)
    now = utc_iso()

    applied: list[dict] = []
    conflicts: list[dict] = []
    for pending in body.all_versions():
        record = _lanes.get_version(ctx.tenant_id, asset_id, body.namespace, pending)
        if record is None:
            raise NotFoundError(f"Version {pending} of namespace '{body.namespace}' does not exist")
        if record.get("outcome") not in ("pending", "open"):
            return _typed_error(
                409,
                ErrorCodes.SEGMENT_VERSION_NOT_PENDING,
                f"version {pending} of namespace '{body.namespace}' is not pending",
                namespace=body.namespace,
                version=pending,
            )
        # four-eyes, at the namespace level: the promoting principal must differ
        # from the version's author when required.
        if (
            gate_cfg.get("require_distinct_promoter")
            and (record.get("author") or {}).get("id") == principal
        ):
            return _forbidden_response(
                "requireDistinctPromoter: the promoting principal must differ from the version's author"
            )
        try:
            result = _lanes.promote(
                ctx.tenant_id, asset_id, body.namespace, pending, author=author, now=now
            )
        except PendingConflict as exc:
            conflicts.append(
                {
                    "pendingVersion": pending,
                    "ranges": [
                        {"fromMs": _rel_ms(s, state.origin_ns), "toMs": _rel_ms(e, state.origin_ns)}
                        for s, e in exc.ranges
                    ],
                }
            )
            continue
        except NotPending:
            return _typed_error(
                409,
                ErrorCodes.SEGMENT_VERSION_NOT_PENDING,
                f"version {pending} of namespace '{body.namespace}' is not pending",
                namespace=body.namespace,
                version=pending,
            )
        if result.changed:
            _lanes.after_production_change(
                ctx.tenant_id,
                asset_id,
                body.namespace,
                result.chunks,
                retention_ms=_retention_ms(core),
            )
            _alias_moved(
                ctx,
                asset_id,
                body.namespace,
                "promoted",
                result.version,
                principal,
                actor_type,
                now,
            )
        applied.append(
            {
                "pendingVersion": pending,
                "version": result.version,
                "changed": result.changed,
                "ranges": _ranges_of(result, state.origin_ns),
            }
        )
    if release_hold and applied:
        _lanes.clear_review_hold(
            ctx.tenant_id, asset_id, body.namespace, str(state.review_hold["review_id"])
        )
    data = {
        "assetId": asset_id,
        "namespace": body.namespace,
        "action": "promoted",
        "production": applied[-1]["version"] if applied else (state.latest or None),
        "applied": applied,
        "conflicts": conflicts,
    }
    if conflicts and not applied:
        return Response(
            status_code=409,
            content_type=content_types.APPLICATION_JSON,
            body=json.dumps(
                {
                    "error": {
                        "code": ErrorCodes.SEGMENT_CHUNK_CONFLICT,
                        "message": "the rows the pending version was built on changed since; nothing was written",
                        "details": data,
                    }
                },
                default=str,
            ),
        )
    return json_response(data=data)


@app.post("/assets/<asset_id>/segments/reject")
@tracer.capture_method
def reject_segment_version(asset_id: str):
    """Drop a pending version: its staged rows go, production is untouched."""
    ctx = get_current_context()
    body = parse_request_body(app, RejectSegmentsRequest)
    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    _, error = _resolve_lane_namespace(body.namespace)
    if error is not None:
        return error
    _lane_or_404(ctx, asset_id, body.namespace)
    actor_type, principal, author = _author(ctx, None)
    now = utc_iso()
    if _lanes.get_version(ctx.tenant_id, asset_id, body.namespace, body.version) is None:
        raise NotFoundError(
            f"Version {body.version} of namespace '{body.namespace}' does not exist"
        )
    try:
        _lanes.reject(ctx.tenant_id, asset_id, body.namespace, body.version, author=author, now=now)
    except NotPending:
        return _typed_error(
            409,
            ErrorCodes.SEGMENT_VERSION_NOT_PENDING,
            f"version {body.version} of namespace '{body.namespace}' is not pending",
            namespace=body.namespace,
            version=body.version,
        )
    publish_event(
        make_metadata_event(
            "alias_moved",
            {
                "tenant_id": ctx.tenant_id,
                "scope": "asset",
                "grain": "segment",
                "resource_id": body.namespace,
                "asset_id": asset_id,
                "namespace": body.namespace,
                "alias": "candidate",
                "action": "rejected",
                # Required by the contract; per-chunk lanes have no prior scalar version.
                "from_version": KEEP_NULL,
                "to_version": body.version,
                "actor": {"type": "human", "id": principal, "principal_type": actor_type},
                "at": now,
            },
        )
    )
    return json_response(
        data={
            "assetId": asset_id,
            "namespace": body.namespace,
            "version": body.version,
            "action": "rejected",
        }
    )


def _new_production_version(ctx, asset_id, core, namespace, action, fn):
    """Shared tail of revert and restore: a new production version, its summaries, the
    alias event and the response."""
    state = _lane_or_404(ctx, asset_id, namespace)
    # Main gated rollback like promote; revert and restore are what replaced it.
    refusal, release_hold = _review_gate(ctx, namespace, state, [0])
    if refusal is not None:
        return refusal
    actor_type, principal, author = _author(ctx, None)
    now = utc_iso()
    try:
        result = fn(state, author, now)
    except LaneConflict as exc:
        return _chunk_conflict_response(namespace, exc.ranges, state.origin_ns)
    except LaneTooLarge as exc:
        return _typed_error(422, ErrorCodes.SEGMENT_CHUNK_TOO_LARGE, str(exc))
    if result.changed:
        _lanes.after_production_change(
            ctx.tenant_id, asset_id, namespace, result.chunks, retention_ms=_retention_ms(core)
        )
        _alias_moved(ctx, asset_id, namespace, action, result.version, principal, actor_type, now)
    if release_hold:
        _lanes.clear_review_hold(
            ctx.tenant_id, asset_id, namespace, str(state.review_hold["review_id"])
        )
    return json_response(
        data={
            "assetId": asset_id,
            "namespace": namespace,
            "action": action,
            "production": result.version,
            "changed": result.changed,
            "ranges": _ranges_of(result, state.origin_ns),
        }
    )


@app.post("/assets/<asset_id>/segments/review-hold")
@tracer.capture_method
def hold_segments_for_review(asset_id: str):
    """Hold a lane for a review: ``production`` then moves only on its approval.

    The review must exist in the tenant, be about this asset, still be deciding, and pin
    a version of the namespace in one of its subjects (``metadata.versions``). The version
    held is read from the REVIEW, never from the request, so a caller cannot hold one
    version and have another approved. A new hold replaces an older one.
    """
    ctx = get_current_context()
    body = parse_request_body(app, ReviewHoldRequest)
    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    if not _review_reader.configured:
        raise BadRequestError("review holds are not available in this deployment")
    version, reason = validate_new_hold(
        _review_reader.get(ctx.tenant_id, body.review_id),
        asset_id=asset_id,
        namespace=body.namespace,
    )
    if not version:
        return _validation_error_response(
            [{"field": "reviewId", "rule": "review_hold", "message": reason}]
        )
    _lane_or_404(ctx, asset_id, body.namespace)
    if _lanes.get_version(ctx.tenant_id, asset_id, body.namespace, version) is None:
        raise NotFoundError(f"Version {version} of namespace '{body.namespace}' does not exist")
    held_at = utc_iso()
    hold = {
        "review_id": body.review_id,
        "version": version,
        "held_at": held_at,
        "held_by": ctx.user_id or getattr(ctx, "principal_id", "") or "",
    }
    _lanes.set_review_hold(ctx.tenant_id, asset_id, body.namespace, hold, now=held_at)
    return json_response(
        {"namespace": body.namespace, "reviewId": body.review_id, "version": version},
        status_code=201,
        app=app,
    )


@app.post("/assets/<asset_id>/segments/revert")
@tracer.capture_method
def revert_segment_version(asset_id: str):
    """A new version undoing what ``version`` changed, in its range only."""
    ctx = get_current_context()
    body = parse_request_body(app, RevertSegmentsRequest)
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    _, error = _resolve_lane_namespace(body.namespace)
    if error is not None:
        return error

    def _do(_state, author, now):
        try:
            return _lanes.revert(
                ctx.tenant_id, asset_id, body.namespace, body.version, author=author, now=now
            )
        except VersionNotApplied as exc:
            raise NotFoundError(str(exc)) from exc

    return _new_production_version(ctx, asset_id, core, body.namespace, "reverted", _do)


@app.post("/assets/<asset_id>/segments/restore")
@tracer.capture_method
def restore_segment_range(asset_id: str):
    """A new version setting the rows that start in ``[fromMs, toMs)`` to their content at
    ``toVersion``; rows outside the range are untouched (what replaced ``rollback``)."""
    ctx = get_current_context()
    body = parse_request_body(app, RestoreSegmentsRequest)
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    _, error = _resolve_lane_namespace(body.namespace)
    if error is not None:
        return error

    def _do(state, author, now):
        if body.to_version > state.latest:
            raise NotFoundError(
                f"Version {body.to_version} of namespace '{body.namespace}' does not exist"
            )
        if body.from_ms is None or body.to_ms is None:
            if _range_only(core, state):
                raise BadRequestError(
                    f"namespace '{body.namespace}' is restored by range (the source is live "
                    "or the lane is long); give fromMs and toMs"
                )
            start_abs, end_abs = _whole_lane_range(state, [])
        else:
            start_abs = _abs_ms(body.from_ms, state.origin_ns)
            end_abs = _abs_ms(body.to_ms, state.origin_ns)
        at_version = _lanes.read_range(
            ctx.tenant_id,
            asset_id,
            body.namespace,
            start_abs,
            end_abs,
            version=body.to_version,
            consistent=True,
        ).rows
        rows = [
            {k: v for k, v in r.items() if k not in ("digest", "chunk", "ver")}
            for r in at_version
            if start_abs <= int(r["start_ms"]) < end_abs
        ]
        return _lanes.write_range(
            ctx.tenant_id,
            asset_id,
            body.namespace,
            rows,
            start_ms=start_abs,
            end_ms=end_abs,
            author=author,
            provenance={"restores": body.to_version},
            now=now,
            kind="restore",
        )

    return _new_production_version(ctx, asset_id, core, body.namespace, "restored", _do)


# ---------------------------------------------------------------------------
# Erasure — /segments/redact
# ---------------------------------------------------------------------------

#: Fields the redaction route will clear. A closed list, because this is the one
#: operation that mutates committed content and "which field" is exactly the
#: parameter that decides how much damage a mistake does. ``personId`` is the
#: identity binding erasure exists to remove; ``speaker`` is
#: not here on purpose — it is a provider-scoped label, not a person.
_REDACTABLE_FIELDS = frozenset({"personId"})


@app.post("/assets/<asset_id>/segments/redact")
@tracer.capture_method
def redact_segments(asset_id: str):
    """Clear a named field across every image of one lane: production chunks, the
    history that a revert or restore could bring back, and staged pending rows.

    The single place this plane's immutability rule is broken, broken explicitly, and
    audited. It clears a **field**, never a row, never a time range, and requires the
    ``assets.segments:redact`` capability (the erasure worker's principal, no human role,
    no pipeline principal). The lane's ``erasure_epoch`` moves so a promote or copy
    built on pre-erasure content is refused.
    """
    ctx = get_current_context()
    body = parse_request_body(app, RedactSegmentsRequest)

    if body.field not in _REDACTABLE_FIELDS:
        raise BadRequestError(
            f"field {body.field!r} is not redactable; this route clears only "
            f"{sorted(_REDACTABLE_FIELDS)} — a general field-clearing primitive on "
            "committed versions is not something this plane offers"
        )

    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    state = _lanes.get_state(ctx.tenant_id, asset_id, body.namespace)
    if state is None:
        result = {"items_examined": 0, "items_redacted": 0, "rows_redacted": 0, "per_item": []}
    else:
        result = _lanes.redact_field(
            ctx.tenant_id,
            asset_id,
            body.namespace,
            field=body.field,
            value=body.value,
            erasure_id=body.erasure_id,
            now=utc_iso(),
        )
    now = utc_iso()

    # Identifiers only, like every other segment event. The redacted VALUE is
    # deliberately absent: it is the id of a person being erased.
    publish_event(
        make_metadata_event(
            "redacted",
            {
                "tenant_id": ctx.tenant_id,
                "scope": "asset",
                "grain": "segment",
                "resource_id": body.namespace,
                "asset_id": asset_id,
                "namespace": body.namespace,
                "field": body.field,
                "erasure_id": body.erasure_id,
                "versions_redacted": result["items_redacted"],
                "rows_redacted": result["rows_redacted"],
                "at": now,
            },
        )
    )

    return json_response(
        data={
            "assetId": asset_id,
            "namespace": body.namespace,
            "field": body.field,
            "erasureId": body.erasure_id,
            "itemsExamined": result["items_examined"],
            "itemsRedacted": result["items_redacted"],
            "rowsRedacted": result["rows_redacted"],
            "perItem": result["per_item"],
        }
    )
