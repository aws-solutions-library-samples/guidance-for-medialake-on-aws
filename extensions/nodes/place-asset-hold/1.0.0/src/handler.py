"""place-asset-hold 1.0.0: place a retention or investigation hold on assets.

An unattended step that freezes assets until a person releases them, so the guards come first:

* ``kind`` is ``retention`` or ``investigation``. ``legal`` and ``compliance`` stay a person's
  call. ``reason`` is required (1 to 1024 characters). Anything else is a setup error before
  any call.
* The cap is the tenant's ``maxItemsPerStateChange``; ``max_items`` can only lower it. It is
  checked on the resolved targets before the first call. A failed limit read fails the step.
* The ``holdId`` is always a hash of the pipeline id, the kind and the asset id; there is no
  setting for it. It does not contain the run id, so a retry or a re-run of the same pipeline
  finds its hold and writes nothing. A second pipeline, or the other kind, makes its own hold.
* An asset may carry 20 holds. A pipeline fills at most 15 of them: an asset that already has
  15 is ``refused`` ``HOLD_SLOTS_RESERVED`` with no call, so a person can still place one.
* A pipeline cannot release a hold: the route refuses a service caller on release. When a
  person releases a pipeline's hold, the next run of that pipeline places it again.

The route needs ``expectedRev``, so each asset's holds are read first (that read also shows a
hold already in place). ``AssetAccessor.place_hold`` re-reads the rev and retries once on a
409 ``REVISION_CONFLICT`` itself; the node does not loop, and a conflict that survives is
reported as ``refused``.

Per-item refusals are results (``refused``), not exceptions. ``fail_on_refused`` fails the
step after every item was tried. Other service errors (denied, throttled, 5xx) propagate.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from typing import Any
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.service_errors import ServiceRefusedError  # noqa: E402
from medialake_node_core.targets import resolve_targets, to_items  # noqa: E402
from medialake_node_core.tenant_settings import item_cap, read_pipeline_limits  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

PRESENTATION_KEYS = frozenset({"label"})

#: The only kinds a pipeline may place (plan Q3).
KINDS = ("retention", "investigation")
REASON_MAX = 1024  # the route's limit
REFERENCE_MAX = 512  # the route's limit for reference

#: The route's most active holds on one asset (``assets/domain/lifecycle.py`` ``MAX_HOLDS``).
ROUTE_MAX_HOLDS = 20
#: Slots a pipeline never fills, so a person can still place a legal or compliance hold.
SLOTS_KEPT_FOR_PEOPLE = 5
#: An asset already carrying this many active holds is refused with no call.
PIPELINE_HOLD_CEILING = ROUTE_MAX_HOLDS - SLOTS_KEPT_FOR_PEOPLE
SLOTS_RESERVED = "HOLD_SLOTS_RESERVED"


def _default_hold_id(pipeline_id: str, kind: str, asset_id: str) -> str:
    """Stable across runs: no execution id in it, so a re-run is the same hold."""
    digest = hashlib.sha256(f"{pipeline_id}\x1f{kind}\x1f{asset_id}".encode()).hexdigest()
    return f"ph-{digest[:40]}"


def _run_link(execution_id: str) -> str:
    """The run's page in the web app: ``/workflows/executions?executionId=<id>``.

    That route opens the run's detail (``frontend/src/routes/_layout/workflows/executions.tsx``,
    ``validateSearch.executionId``). The node has no UI host name, so the link is the path.
    """
    return f"/workflows/executions?executionId={quote(execution_id, safe='')}"[:REFERENCE_MAX]


def _entry(asset_id: str, code: str, reason: str, **more: Any) -> dict[str, Any]:
    return {"asset_id": asset_id, "code": code, "reason": reason, **more}


def _refusal(asset_id: str, err: ServiceRefusedError) -> dict[str, Any]:
    details = err.details or {}
    reason = details.get("reason") or details.get("state") or err.message or err.code
    return _entry(asset_id, err.code, str(reason))


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Check the guards, hold every target, and report each item's outcome."""
    log = ctx.logger if ctx.logger else logger
    config = {k: v for k, v in (ctx.config or {}).items() if k not in PRESENTATION_KEYS}
    ctx.config = config
    data = inputs.data or {}

    kind = str(config.get("kind") or "").strip().lower()
    if kind not in KINDS:
        raise NodePermanentError(f"'{kind}' is not a hold kind; expected one of {KINDS}.")
    reason = str(config.get("reason") or "").strip()
    if not reason:
        raise NodePermanentError("A hold needs a reason.")
    if len(reason) > REASON_MAX:
        raise NodePermanentError(f"The reason is over {REASON_MAX} characters.")
    dry_run = read_flag(config, "dry_run")
    fail_on_refused = read_flag(config, "fail_on_refused")
    if ctx.assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")

    # The tenant cap. A failed read raises and the step fails before anything is touched.
    limit = read_pipeline_limits(ctx.http, ctx.tenant_id).max_items_per_state_change
    cap = item_cap(config.get("max_items"), limit)

    # A hold is on a whole asset: no scope setting, so resolve_targets reads the default.
    targets = resolve_targets(config, data, ctx.assets, default_scope="asset")
    asset_ids = list(dict.fromkeys(t.asset_id for t in targets))
    changed: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    run_link = _run_link(ctx.execution_id)

    if not asset_ids and read_flag(config, "fail_when_empty", True):
        raise NodePermanentError("Nothing to act on: no asset was picked or found upstream.")
    if len(asset_ids) > cap:
        raise NodePermanentError(
            f"{len(asset_ids)} assets is over the limit of {cap} per step (tenant limit {limit}). "
            "Nothing was changed."
        )

    for asset_id in asset_ids:
        hold_id = _default_hold_id(ctx.pipeline_id, kind, asset_id)
        more = {"hold_id": hold_id, "kind": kind}
        try:
            view = ctx.assets.list_holds(asset_id)
            active = [h for h in view.get("holds") or [] if isinstance(h, dict)]
            if any(h.get("holdId") == hold_id for h in active):
                unchanged.append(
                    _entry(asset_id, "UNCHANGED", "the hold is already in place", **more)
                )
                continue
            if len(active) >= PIPELINE_HOLD_CEILING:
                refused.append(
                    _entry(
                        asset_id,
                        SLOTS_RESERVED,
                        f"the asset has {len(active)} holds; the last {SLOTS_KEPT_FOR_PEOPLE} "
                        "of its slots are kept for people",
                    )
                )
                continue
            if dry_run:
                changed.append(_entry(asset_id, "WOULD_CHANGE", f"{kind} hold", **more))
                continue
            rev = view.get("rev")
            if isinstance(rev, bool) or not isinstance(rev, int):
                raise NodePermanentError(f"Asset {asset_id!r} was read without a revision.")
            result = ctx.assets.place_hold(
                asset_id,
                hold_id=hold_id,
                kind=kind,
                reason=reason,
                expected_rev=rev,
                reference=run_link,
            )
        except ServiceRefusedError as err:
            refused.append(_refusal(asset_id, err))
            continue
        if result.get("changed") is False:
            unchanged.append(
                _entry(asset_id, "UNCHANGED", "the service reported no change", **more)
            )
        else:
            changed.append(_entry(asset_id, "CHANGED", f"{kind} hold placed", **more))

    log.info(
        "ASSET_HOLD_PLACED",
        extra={
            "journal_event": "ASSET_HOLD_PLACED",
            "kind": kind,
            "changed_count": len(changed),
            "unchanged_count": len(unchanged),
            "refused_count": len(refused),
            "dry_run": dry_run,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    if refused and fail_on_refused:
        codes = sorted({str(r["code"]) for r in refused})
        raise NodePermanentError(
            f"{len(refused)} of {len(asset_ids)} assets were refused ({', '.join(codes)}); "
            f"{len(changed)} changed."
        )
    held = [*changed, *unchanged]
    return NodeOutput(
        data={
            "changed": changed,
            "unchanged": unchanged,
            "refused": refused,
            "changed_count": len(changed),
            "unchanged_count": len(unchanged),
            "refused_count": len(refused),
            "holds": [
                {"asset_id": e["asset_id"], "hold_id": e["hold_id"], "kind": e["kind"]}
                for e in held
            ],
            "kind": kind,
            "reference": run_link,
            "dry_run": dry_run,
            "items": to_items([e["asset_id"] for e in held]),
        }
    )
