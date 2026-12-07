"""Two-lens execution authorization model.

Pure decision logic — no AWS. An execution is **visible** if the viewer can read
its **pipeline OR** any of its **subject assets**. The lens then determines how
much they see:

- **FULL lens** — viewer has pipeline read: summary + full step timeline + node
  graph + canvas replay.
- **ASSET lens** — viewer has only subject-asset read: a restricted projection
  (that asset's participation — overall status/timings + this asset's own I/O),
  with NO full timeline, NO node graph, NO canvas replay, NO other-asset chips,
  NO "open on canvas".
- **NONE** — viewer can read neither the pipeline nor any subject asset → the
  execution is not visible at all.

This model is enforced server-side (mirrored in Cedar, evaluated via AVP) and is
identical across REST reads, WS subscribe, and media-sign. The UI CASL mirror is
for affordance only.
"""

from __future__ import annotations

from enum import StrEnum


class Lens(StrEnum):
    """The projection a viewer receives for an execution."""

    FULL = "full"
    ASSET = "asset"
    NONE = "none"


def decide_lens(
    *,
    can_read_pipeline: bool,
    readable_asset_ids: set[str],
    involved_asset_ids: set[str],
) -> Lens:
    """Decide the viewer's lens for one execution.

    Args:
        can_read_pipeline: viewer has read on the execution's pipeline.
        readable_asset_ids: the subject-asset ids the viewer can read.
        involved_asset_ids: the execution's involved assets (input + produced).

    Returns:
        FULL when the viewer can read the pipeline; else ASSET when they can
        read at least one involved asset; else NONE.
    """
    if can_read_pipeline:
        return Lens.FULL
    if readable_asset_ids & involved_asset_ids:
        return Lens.ASSET
    return Lens.NONE


def is_visible(lens: Lens) -> bool:
    """True when the execution is visible at all (FULL or ASSET)."""
    return lens is not Lens.NONE


# Fields the ASSET lens is permitted to expose (everything else is stripped).
_ASSET_LENS_ALLOWED = frozenset(
    {
        "execution_id",
        "pipeline_id",
        "pipeline_name",
        "status",
        "start_time",
        "end_time",
        "duration_seconds",
        "trigger_source",
        "environment_id",
    }
)

# Fields the ASSET lens must NEVER expose (full-graph / cross-asset structure).
_ASSET_LENS_DENIED = frozenset(
    {
        "steps",
        "timeline",
        "input_subjects",
        "produced_assets",
        "trigger_input",
        "state_machine_arn",
        "sfn_version_arn",
        "sfn_alias_arn",
    }
)


def project_for_lens(
    execution: dict,
    lens: Lens,
    *,
    viewer_asset_ids: set[str] | None = None,
) -> dict:
    """Project an execution dict down to what the lens permits.

    FULL returns the record unchanged. ASSET returns the restricted projection:
    only allow-listed summary fields plus this-viewer's own involved assets
    (never the full input/produced sets, never the timeline/graph). NONE raises
    — callers must not project an invisible execution.
    """
    if lens is Lens.NONE:
        raise PermissionError("execution is not visible to this viewer")
    if lens is Lens.FULL:
        return execution

    viewer_asset_ids = viewer_asset_ids or set()
    projected = {k: execution[k] for k in _ASSET_LENS_ALLOWED if k in execution}
    # The asset lens may see WHICH of its own assets this run touched — but never
    # other tenants'/other assets' chips, and never the full input/produced sets.
    own = [a for a in execution.get("involved_assets", []) if a in viewer_asset_ids]
    projected["involved_assets"] = own
    projected["_lens"] = Lens.ASSET.value
    return projected


def can_view_asset_content(
    asset_id: str,
    *,
    readable_asset_ids: set[str],
) -> bool:
    """Gate per-asset content (node I/O, media preview) by the asset's own ACL.

    Independent of execution visibility: even a
    pipeline-authorized (FULL-lens) viewer is denied a specific asset's node I/O
    or media preview when that asset's ACL does not grant them read. Returns
    True only when the viewer can read that specific asset.
    """
    return asset_id in readable_asset_ids


class MediaSigningError(Exception):
    """Raised when media signing is attempted outside the viewer's identity."""


def assert_viewer_identity_signing(*, signer_principal: str, viewer_principal: str) -> None:
    """Enforce that media-signing runs in the VIEWER's identity.

    Media preview URLs must be signed through the assets/media signed-delivery
    path in the viewer's identity — never the pipeline service role — so an
    asset-level ACL denial actually blocks delivery. Raises when the signer is
    not the viewer (e.g. a pipeline/service role leaked into the signing path).
    """
    if signer_principal != viewer_principal:
        raise MediaSigningError(
            "media must be signed in the viewer's identity, not a service/pipeline role"
        )


# Realtime channel → the lens it may carry. asset channels are
# asset-lens-safe; execution/pipeline channels are full-lens (pipeline-gated).
_CHANNEL_SCOPE_LENS = {
    "asset": Lens.ASSET,
    "execution": Lens.FULL,
    "pipeline": Lens.FULL,
    "correlation": Lens.FULL,
}


def parse_channel(channel: str) -> tuple[str, str, str] | None:
    """Parse a typed channel ``{domain}:{scope}:{id}`` into its parts."""
    parts = channel.split(":")
    if len(parts) != 3:
        return None
    return parts[0], parts[1], parts[2]


def authorize_subscribe(
    channel: str,
    *,
    connection_tenant: str,
    resource_tenant: str,
    can_read_pipeline: bool,
    can_read_any_subject_asset: bool,
) -> bool:
    """Authorize a WS subscribe with the SAME two-lens rule as REST.

    Enforces:
      1. resource-tenant match (``resource.tenant == connection.tenant``) — a
         prefix/string check is insufficient, the resource is resolved and its
         tenant compared;
      2. the lens the channel carries: a full-lens channel
         (``executions:execution|pipeline:*``) requires pipeline read; an
         asset-lens channel (``executions:asset:*``) requires subject-asset read.

    Returns True only when both hold.
    """
    parsed = parse_channel(channel)
    if parsed is None:
        return False
    _domain, scope, _id = parsed

    # (1) resource-tenant match — cross-tenant subscribe is always denied.
    if not resource_tenant or resource_tenant != connection_tenant:
        return False

    # (2) lens the channel carries.
    lens = _CHANNEL_SCOPE_LENS.get(scope)
    if lens is Lens.FULL:
        return can_read_pipeline
    if lens is Lens.ASSET:
        return can_read_pipeline or can_read_any_subject_asset
    return False


def redrive_audit_event(
    *,
    action: str,
    execution_id: str,
    tenant_id: str,
    user_id: str,
    outcome: str = "requested",
) -> dict:
    """Build an audit-event payload for a re-drive/resume/abort/invalidation.

    Every authz-gated action emits an audit event to the Audit domain.
    Returns the event detail (published via EventBridge by the
    caller).
    """
    return {
        "action": action,
        "executionId": execution_id,
        "tenantId": tenant_id,
        "userId": user_id,
        "outcome": outcome,
    }
