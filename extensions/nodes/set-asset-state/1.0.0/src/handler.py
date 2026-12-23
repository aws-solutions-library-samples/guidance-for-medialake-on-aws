"""set-asset-state 1.0.0: archive, unarchive, trash or restore assets, or remove representations.

An unattended step that changes or deletes assets, so the guards come first:

* The action and scope must pair up (``remove`` needs ``representations``, the others need
  ``asset``). Anything else is a setup error before any call.
* The cap is the tenant's ``maxItemsPerStateChange``; ``max_items`` can only lower it. It is
  checked on the resolved targets before the first write. A failed limit read fails the step.
* An empty pick is never read as "all" (``resolve_targets`` raises).
* Every asset is read first, so one already in the wanted state is ``unchanged`` and a second
  run of the same step writes nothing.
* The node never sends a remove for a ``source/original`` representation.

Per-item refusals are results (``refused``), not exceptions. ``fail_on_refused`` fails the
step after every item was tried. Other service errors (denied, throttled, 5xx) propagate:
they are typed, so the runtime retries only what a retry can clear, and a retried step finds
the finished items ``unchanged``.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable
from typing import Any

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

#: action -> the scope it needs.
ACTION_SCOPE = {
    "archive": "asset",
    "unarchive": "asset",
    "trash": "asset",
    "restore": "asset",
    "remove": "representations",
}
#: Lifecycle states in which the asset already is where the action wants it.
ALREADY = {
    "archive": {"archived"},
    "unarchive": {"active"},
    "trash": {"trashed"},
    "restore": {"active", "archived"},
}
#: Lifecycle states from which the action can start (used by the dry run only).
STARTS = {
    "archive": {"active"},
    "unarchive": {"archived"},
    "trash": {"active", "archived"},
    "restore": {"trashed"},
}

REVISION_TRIES = 3  # reads and sends per asset when the rev keeps moving
BULK_TRASH_CHUNK = 500  # the service's limit per bulk trash call
BULK_TRASH_ROUNDS = 8  # resubmits of notAttempted and conflicted assets, in total
SOURCE_PURPOSE = "source/original"

CONFLICT = "REVISION_CONFLICT"
NOT_REMOVABLE = "REPRESENTATION_NOT_REMOVABLE"
INVALID_STATE = "INVALID_STATE"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _state(asset: dict[str, Any]) -> str:
    lifecycle = asset.get("lifecycle")
    return str((lifecycle or {}).get("state") or "") if isinstance(lifecycle, dict) else ""


def _rev(asset: dict[str, Any]) -> int:
    rev = asset.get("rev")
    if isinstance(rev, bool) or not isinstance(rev, int):
        raise NodePermanentError(f"Asset {asset.get('assetId')!r} was read without a revision.")
    return rev


def _entry(asset_id: str, code: str, reason: str, rep_id: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"asset_id": asset_id}
    if rep_id:
        out["representation_id"] = rep_id
    out["code"] = code
    out["reason"] = reason
    return out


def _refusal(asset_id: str, err: ServiceRefusedError, rep_id: str | None = None) -> dict[str, Any]:
    """A refused entry: the service's code, and the reason it gave (details.reason or state)."""
    details = err.details or {}
    reason = details.get("reason") or details.get("state") or err.message or err.code
    return _entry(asset_id, err.code, str(reason), rep_id)


def _output(out: _Outcomes, action: str, scope: str, dry_run: bool) -> dict[str, Any]:
    return {
        "changed": out.changed,
        "unchanged": out.unchanged,
        "refused": out.refused,
        "changed_count": len(out.changed),
        "unchanged_count": len(out.unchanged),
        "refused_count": len(out.refused),
        "action": action,
        "scope": scope,
        "dry_run": dry_run,
        "items": to_items([e["asset_id"] for e in (*out.changed, *out.unchanged)]),
    }


class _Outcomes:
    def __init__(self) -> None:
        self.changed: list[dict[str, Any]] = []
        self.unchanged: list[dict[str, Any]] = []
        self.refused: list[dict[str, Any]] = []


# ---------------------------------------------------------------------------
# archive, unarchive, restore: one asset at a time, expected rev
# ---------------------------------------------------------------------------


def _set_one(ctx, action: str, asset_id: str, reason: str | None, dry_run: bool, out) -> None:
    assets = ctx.assets
    sends: dict[str, Callable[..., Any]] = {
        "archive": lambda rev: assets.archive_asset(asset_id, expected_rev=rev, reason=reason),
        "unarchive": lambda rev: assets.unarchive_asset(asset_id, expected_rev=rev),
        "restore": lambda rev: assets.restore_asset(asset_id, expected_rev=rev),
    }
    for _ in range(REVISION_TRIES):
        try:
            asset = assets.read_asset(asset_id)
        except ServiceRefusedError as err:
            out.refused.append(_refusal(asset_id, err))
            return
        state = _state(asset)
        if state in ALREADY[action]:
            out.unchanged.append(_entry(asset_id, "UNCHANGED", f"already {state}"))
            return
        if dry_run:
            if state in STARTS[action]:
                out.changed.append(_entry(asset_id, "WOULD_CHANGE", f"{state} -> {action}"))
            else:
                out.refused.append(_entry(asset_id, INVALID_STATE, state))
            return
        try:
            result = sends[action](_rev(asset))
        except ServiceRefusedError as err:
            if err.code == CONFLICT:
                continue
            out.refused.append(_refusal(asset_id, err))
            return
        if result.get("changed") is False:
            out.unchanged.append(_entry(asset_id, "UNCHANGED", "the service reported no change"))
        else:
            out.changed.append(_entry(asset_id, "CHANGED", f"{state} -> {action}"))
        return
    out.refused.append(_entry(asset_id, CONFLICT, "the revision kept changing"))


# ---------------------------------------------------------------------------
# trash: bulk, in chunks, with resubmits
# ---------------------------------------------------------------------------


def _trash(ctx, asset_ids: list[str], reason: str | None, dry_run: bool, out) -> None:
    assets = ctx.assets
    pending: dict[str, int] = {}  # asset id -> rev to send
    tries = dict.fromkeys(asset_ids, 0)
    for asset_id in asset_ids:
        try:
            asset = assets.read_asset(asset_id)
        except ServiceRefusedError as err:
            out.refused.append(_refusal(asset_id, err))
            continue
        state = _state(asset)
        if state in ALREADY["trash"]:
            out.unchanged.append(_entry(asset_id, "UNCHANGED", f"already {state}"))
        elif dry_run and state not in STARTS["trash"]:
            out.refused.append(_entry(asset_id, INVALID_STATE, state))
        elif dry_run:
            out.changed.append(_entry(asset_id, "WOULD_CHANGE", f"{state} -> trash"))
        else:
            pending[asset_id] = _rev(asset)
    if dry_run:
        return

    for _ in range(BULK_TRASH_ROUNDS):
        if not pending:
            return
        retry: dict[str, int] = {}
        ids = list(pending)
        for start in range(0, len(ids), BULK_TRASH_CHUNK):
            chunk = ids[start : start + BULK_TRASH_CHUNK]
            response = assets.bulk_trash(
                [{"assetId": a, "expectedRev": pending[a]} for a in chunk], reason=reason
            )
            results = {
                str(r.get("assetId")): r
                for r in (response.get("results") or [])
                if isinstance(r, dict)
            }
            for asset_id in chunk:
                row = results.get(asset_id) or {"result": "notAttempted"}
                verdict, code = row.get("result"), row.get("code")
                if verdict == "deleted":
                    out.changed.append(_entry(asset_id, "CHANGED", "trashed"))
                elif verdict == "notAttempted":
                    retry[asset_id] = pending[asset_id]
                elif code == CONFLICT and tries[asset_id] + 1 < REVISION_TRIES:
                    tries[asset_id] += 1
                    fresh = _reread(assets, asset_id, out)
                    if fresh is not None:
                        retry[asset_id] = fresh
                elif code == INVALID_STATE and row.get("status") == "trashed":
                    out.unchanged.append(_entry(asset_id, "UNCHANGED", "already trashed"))
                else:
                    reason_text = row.get("status") or row.get("message") or verdict or code
                    out.refused.append(_entry(asset_id, str(code or "NOT_FOUND"), str(reason_text)))
        pending = retry
    for asset_id in pending:
        out.refused.append(_entry(asset_id, "NOT_ATTEMPTED", "the service did not reach it"))


def _reread(assets, asset_id: str, out) -> int | None:
    """The fresh rev after a conflict, or None when the asset is settled or gone."""
    try:
        asset = assets.read_asset(asset_id)
    except ServiceRefusedError as err:
        out.refused.append(_refusal(asset_id, err))
        return None
    if _state(asset) in ALREADY["trash"]:
        out.unchanged.append(_entry(asset_id, "UNCHANGED", "already trashed"))
        return None
    return _rev(asset)


# ---------------------------------------------------------------------------
# remove: one representation at a time, rev chained
# ---------------------------------------------------------------------------


def _purposes_by_rep(ctx, asset: dict[str, Any], asset_id: str) -> dict[str, list[str]]:
    rows = asset.get("representations")
    if not isinstance(rows, list):
        rows = ctx.assets.list_representations(asset_id)
    out: dict[str, list[str]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        rep_id = r.get("representationId") or r.get("representation_id")
        purposes = r.get("purposes") or []
        if isinstance(purposes, str):
            purposes = [purposes]
        if rep_id:
            out[str(rep_id)] = [str(p) for p in purposes]
    return out


def _remove_asset(ctx, asset_id: str, rep_ids: list[str], reason: str | None, dry_run, out) -> None:
    assets = ctx.assets
    try:
        asset = assets.read_asset(asset_id)
        purposes = _purposes_by_rep(ctx, asset, asset_id)
    except ServiceRefusedError as err:
        out.refused.extend(_refusal(asset_id, err, r) for r in rep_ids)
        return
    rev = _rev(asset)
    blocked: dict[str, Any] | None = None  # an asset-level refusal that stops the rest
    for rep_id in rep_ids:
        if rep_id not in purposes:
            # Not on the asset: already gone (a second run), or never there. No call either way.
            out.unchanged.append(_entry(asset_id, "UNCHANGED", "already gone", rep_id))
            continue
        if SOURCE_PURPOSE in purposes[rep_id]:
            # Never sent: the service refuses it too, but an unattended node must not rely on that.
            out.refused.append(_entry(asset_id, NOT_REMOVABLE, "source_original", rep_id))
            continue
        if blocked:
            out.refused.append({**blocked, "representation_id": rep_id})
            continue
        if dry_run:
            out.changed.append(_entry(asset_id, "WOULD_CHANGE", "remove", rep_id))
            continue
        for _ in range(REVISION_TRIES):
            try:
                result = assets.remove_representation(
                    asset_id, rep_id, expected_rev=rev, reason=reason
                )
            except ServiceRefusedError as err:
                if err.code == CONFLICT:
                    rev = _rev(assets.read_asset(asset_id))
                    continue
                if err.status_code == 404:
                    out.unchanged.append(_entry(asset_id, "UNCHANGED", "already gone", rep_id))
                    break
                entry = _refusal(asset_id, err, rep_id)
                out.refused.append(entry)
                if err.code == INVALID_STATE or (err.details or {}).get("reason") == "asset_state":
                    blocked = {k: v for k, v in entry.items() if k != "representation_id"}
                break
            new_rev = result.get("rev")
            rev = new_rev if isinstance(new_rev, int) else _rev(assets.read_asset(asset_id))
            out.changed.append(_entry(asset_id, "CHANGED", "removed", rep_id))
            break
        else:
            out.refused.append(_entry(asset_id, CONFLICT, "the revision kept changing", rep_id))


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Check the guards, act on every target, and report each item's outcome."""
    log = ctx.logger if ctx.logger else logger
    config = {k: v for k, v in (ctx.config or {}).items() if k not in PRESENTATION_KEYS}
    ctx.config = config
    data = inputs.data or {}

    action = str(config.get("action") or "").strip().lower()
    if action not in ACTION_SCOPE:
        raise NodePermanentError(
            f"'{action}' is not an action; expected one of {tuple(ACTION_SCOPE)}."
        )
    scope = str(config.get("scope") or "asset").strip().lower()
    if scope != ACTION_SCOPE[action]:
        raise NodePermanentError(
            f"Action '{action}' needs scope '{ACTION_SCOPE[action]}', not '{scope}'. Nothing was changed."
        )
    config["scope"] = scope
    dry_run = read_flag(config, "dry_run")
    fail_on_refused = read_flag(config, "fail_on_refused")
    reason = str(config.get("reason") or "").strip() or None
    if ctx.assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")

    # The tenant cap. A failed read raises and the step fails before anything is touched.
    limit = read_pipeline_limits(ctx.http, ctx.tenant_id).max_items_per_state_change
    cap = item_cap(config.get("max_items"), limit)

    targets = resolve_targets(config, data, ctx.assets, default_scope="asset")
    if not targets:
        if read_flag(config, "fail_when_empty", True):
            raise NodePermanentError("Nothing to act on: no asset was picked or found upstream.")
        return NodeOutput(data=_output(_Outcomes(), action, scope, dry_run))

    by_asset: dict[str, list[str]] = {}
    for t in targets:
        reps = by_asset.setdefault(t.asset_id, [])
        for rep_id in t.representation_ids:
            if rep_id not in reps:
                reps.append(rep_id)
    if action == "remove":
        if any(not reps for reps in by_asset.values()):
            raise NodePermanentError("Remove needs picked representations, not whole assets.")
        count = sum(len(reps) for reps in by_asset.values())
        unit = "representations"
    else:
        count, unit = len(by_asset), "assets"
    if count > cap:
        raise NodePermanentError(
            f"{count} {unit} is over the limit of {cap} per step (tenant limit {limit}). "
            "Nothing was changed."
        )

    out = _Outcomes()
    if action == "trash":
        _trash(ctx, list(by_asset), reason, dry_run, out)
    elif action == "remove":
        for asset_id, rep_ids in by_asset.items():
            _remove_asset(ctx, asset_id, rep_ids, reason, dry_run, out)
    else:
        for asset_id in by_asset:
            _set_one(ctx, action, asset_id, reason, dry_run, out)

    log.info(
        "ASSET_STATE_SET",
        extra={
            "journal_event": "ASSET_STATE_SET",
            "action": action,
            "changed_count": len(out.changed),
            "unchanged_count": len(out.unchanged),
            "refused_count": len(out.refused),
            "dry_run": dry_run,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    if out.refused and fail_on_refused:
        codes = sorted({str(r["code"]) for r in out.refused})
        raise NodePermanentError(
            f"{len(out.refused)} of {count} {unit} were refused ({', '.join(codes)}); "
            f"{len(out.changed)} changed."
        )
    return NodeOutput(data=_output(out, action, scope, dry_run))
