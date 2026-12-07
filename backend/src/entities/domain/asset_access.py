"""Asset-read authorization seam for the provenance read.

THE PROVENANCE ACCESS CHOKEPOINT. The provenance route MUST route every
asset-visibility decision through :func:`can_read_asset`:

- the whole-query gate on the keyed representation's asset (deny → 403), and
- the per-input honesty check (deny → opaque ``{redacted: true}`` stub).

v1 evaluates the caller's ``assets:read`` permission scope (wildcards and
platform carve-out honored by the shared matcher). TODO(per-asset auth):
evaluate the per-asset Cedar policy (`Asset` resource entity, ownership +
sharing attributes) here. Keep this signature stable so that change only fills
the body — exactly like ``assets/domain/resolve_authz.py``.

Pure domain logic — no AWS imports (the ctx duck-types
``shared_utilities.request_context.RequestContext``).
"""

from __future__ import annotations


def can_read_asset(ctx, asset_id: str) -> bool:  # noqa: ARG001 — asset_id used by per-asset auth
    """Return True if ``ctx``'s principal may read ``asset_id``.

    Fail closed on an empty asset id — an input whose owning asset is
    unknown must be redacted, never leaked.
    """
    if not asset_id:
        return False
    return bool(ctx.has_permission("assets:read"))


def can_view_run(ctx, pipeline_id: str) -> bool:  # noqa: ARG001 — pipeline_id used by per-pipeline auth
    """Return True if ``ctx``'s principal may view a run vertex.

    Run vertices (NodeRun / PipelineRun) in the lineage traversal are
    independently access-checked with the pipelines read scope. Fail closed
    on an unknown owning pipeline — an unattributable run must be redacted,
    never leaked. TODO(per-pipeline auth): route through the pipelines single
    decision point (``authorize("view", pipeline)``) per-pipeline; keep this
    signature stable so that change only fills the body.
    """
    if not pipeline_id:
        return False
    return bool(ctx.has_permission("pipelines:read"))
