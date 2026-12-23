"""set-share-link 1.0.0: make, reuse or revoke an asset's share links as the pipeline.

``GET``, ``POST`` and ``DELETE /assets/{id}/share-links`` through ``ctx.assets``. The node
calls as the ``pipeline-node`` service identity. No route serves a link yet, so a link
made here is a record that opens nothing until one exists.

Guards, all checked before the first asset call:

* Create needs the tenant switch ``pipelines.shareLinksEnabled`` (default off). Off fails
  the step with ``SHARE_LINKS_DISABLED``. Revoke always runs: it only takes access away.
* Create needs ``expires_in_hours``, a whole number of at least 1 and at most the tenant's
  ``pipelines.maxShareLinkHours``. Over it fails with ``SHARE_LINK_HOURS_OVER_CAP``.
* The tenant's ``maxItemsPerStateChange`` caps the assets in one step; ``max_items`` can only
  lower it.

Reuse (Q38): before a create the node lists the asset's links and takes this pipeline's own
live link, for the same subject and download setting, whose time left is at least
``reuse_if_hours_left`` (default the smaller of 24 h and half the expiry) and at most the
tenant's current ``maxShareLinkHours``. The list shows expired links as active, so
``expiresAt`` is checked here. A revoke by ``link_id`` touches only this pipeline's link;
another's is refused ``NOT_OWN_LINK``. Otherwise it creates one with an ``idempotencyKey`` from the execution, step, Map
iteration and asset, so a retried step gets its first link back (200). A replayed link that
was revoked or has expired since is reported ``refused``, never ``reused``.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.refs import RefError, owning_asset_id, parse_ref  # noqa: E402
from medialake_node_core.service_errors import ServiceRefusedError  # noqa: E402
from medialake_node_core.step_keys import step_key  # noqa: E402
from medialake_node_core.targets import resolve_targets, to_items  # noqa: E402
from medialake_node_core.tenant_settings import (  # noqa: E402
    item_cap,
    read_pipeline_guards,
    read_pipeline_limits,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler", "link_key"]

logger = logging.getLogger(__name__)

ACTIONS = ("create", "revoke")
KEY_MAX = 128
DEFAULT_REUSE_HOURS = 24
_US = 1_000_000
_HOUR = 3600

DISABLED = "SHARE_LINKS_DISABLED"
OVER_CAP = "SHARE_LINK_HOURS_OVER_CAP"
REPLAY_INACTIVE = "REPLAYED_LINK_INACTIVE"
REPLAY_EXPIRED = "REPLAYED_LINK_EXPIRED"
NOT_OWN = "NOT_OWN_LINK"

JOURNAL = "SHARE_LINKS_SET"


def _now() -> int:
    return int(time.time())


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def link_key(execution_id: str, instance_id: str, asset_id: str, iteration: str = "") -> str:
    """One key per run, step, Map iteration and asset; a retry repeats it."""
    return step_key("ssl-", [execution_id, instance_id, iteration, asset_id])[:KEY_MAX]


def _json_value(value: Any, name: str) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise NodePermanentError(f"'{name}' is not valid JSON: {exc}") from exc
    return value


def _seconds(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise NodePermanentError(f"segment {what} must be a number of seconds; got {value!r}.")
    try:
        return float(value)
    except ValueError as exc:
        raise NodePermanentError(f"segment {what} must be a number of seconds.") from exc


def build_subject(segment: Any, asset_id: str) -> dict[str, Any] | None:
    """The link subject: ``None`` (the whole asset) or a segment ref on ``asset_id``.

    Same reading as ``add-asset-comment``: ``{start, end}`` in seconds, ``{ref: <ref>}``,
    or a ref itself. A ref must name this asset.
    """
    segment = _json_value(segment, "segment")
    if not segment:
        return None
    if not isinstance(segment, dict):
        raise NodePermanentError("'segment' must be {start, end} or a ref.")
    ref = segment.get("ref") if "ref" in segment else segment if "kind" in segment else None
    if ref is not None:
        try:
            parsed = parse_ref(ref)
        except RefError as exc:
            raise NodePermanentError(f"segment ref is not valid: {exc}") from exc
        if owning_asset_id(parsed) != asset_id:
            raise NodePermanentError(
                f"segment ref names asset {owning_asset_id(parsed)!r}, not {asset_id!r}."
            )
        return None if parsed.kind == "asset" else ref
    start = _seconds(segment.get("start"), "start")
    end = _seconds(segment.get("end"), "end")
    start_us, end_us = round(start * _US), round(end * _US)
    if start_us < 0 or end_us <= start_us:
        raise NodePermanentError(f"segment needs 0 <= start < end; got {start} to {end}.")
    return {
        "kind": "asset_segment",
        "assetId": asset_id,
        "extent": {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": start_us, "rate": _US},
                "duration": {"value": end_us - start_us, "rate": _US},
            },
        },
    }


def _whole_hours(value: Any) -> int:
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise NodePermanentError(
            f"Create needs expires_in_hours, a whole number of at least 1; got {value!r}."
        )
    return value


def _reuse_hours(value: Any, expires_in_hours: int) -> float:
    """The reuse window. Default: 24 h, or half the expiry when that is less, so the next
    run finds the link it made with time to spare. A window at or above the expiry could
    never reuse a link, so it is a setup error."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return min(float(DEFAULT_REUSE_HOURS), expires_in_hours / 2)
    try:
        hours = float(value) if not isinstance(value, bool) else None
    except ValueError:
        hours = None
    if hours is None or hours < 0 or hours >= expires_in_hours:
        raise NodePermanentError(
            f"reuse_if_hours_left must be a number from 0 to below expires_in_hours "
            f"({expires_in_hours}); got {value!r}."
        )
    return hours


def _expires_at(link: dict[str, Any]) -> int | None:
    value = link.get("expiresAt")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _link_row(link: dict[str, Any], asset_id: str, reused: bool) -> dict[str, Any]:
    return {
        "link_id": str(link.get("linkId") or ""),
        "asset_id": asset_id,
        "expires_at": _expires_at(link),
        "allow_download": bool(link.get("allowDownload")),
        "reused": reused,
    }


def _entry(asset_id: str, code: str, reason: str, link_id: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"asset_id": asset_id}
    if link_id:
        out["link_id"] = link_id
    out["code"] = code
    out["reason"] = reason
    return out


def _refusal(asset_id: str, err: ServiceRefusedError) -> dict[str, Any]:
    return _entry(asset_id, err.code or "REFUSED", str(err.message or err.code))


class _Outcomes:
    def __init__(self) -> None:
        self.links: list[dict[str, Any]] = []
        self.changed: list[dict[str, Any]] = []
        self.unchanged: list[dict[str, Any]] = []
        self.refused: list[dict[str, Any]] = []


def _output(out: _Outcomes, action: str, dry_run: bool, asset_ids: list[str]) -> dict[str, Any]:
    acted = {e["asset_id"] for e in (*out.changed, *out.unchanged)}
    return {
        "links": out.links,
        "changed": out.changed,
        "unchanged": out.unchanged,
        "refused": out.refused,
        "changed_count": len(out.changed),
        "unchanged_count": len(out.unchanged),
        "refused_count": len(out.refused),
        "action": action,
        "dry_run": dry_run,
        "items": to_items([a for a in asset_ids if a in acted]),
    }


# ---------------------------------------------------------------------------
# Create and revoke, one asset at a time
# ---------------------------------------------------------------------------


def _pick_reusable(
    links: list[dict[str, Any]],
    *,
    pipeline_id: str,
    subject: dict[str, Any],
    allow_download: bool,
    min_left: float,
    max_left: float,
    now: int,
) -> dict[str, Any] | None:
    """This pipeline's live link for the same subject and download setting, most time left.

    A link with more time left than the tenant's current ``maxShareLinkHours`` is skipped:
    it was made under a higher cap."""
    best: dict[str, Any] | None = None
    for link in links:
        expires_at = _expires_at(link)
        if (
            link.get("active") is not True
            or not link.get("linkId")
            or link.get("pipelineId") != pipeline_id
            or expires_at is None
            or expires_at - now < min_left * _HOUR
            or expires_at - now > max_left * _HOUR
            or bool(link.get("allowDownload")) != allow_download
            or link.get("subject") != subject
        ):
            continue
        if best is None or expires_at > (_expires_at(best) or 0):
            best = link
    return best


def _create_one(ctx, asset_id: str, plan: dict[str, Any], dry_run: bool, out: _Outcomes) -> None:
    now = _now()
    try:
        links = ctx.assets.list_share_links(asset_id)
    except ServiceRefusedError as err:
        out.refused.append(_refusal(asset_id, err))
        return
    subject = plan["subject"] or {"kind": "asset", "assetId": asset_id}
    reusable = _pick_reusable(
        links,
        pipeline_id=str(ctx.pipeline_id),
        subject=subject,
        allow_download=plan["allow_download"],
        min_left=plan["reuse_hours"],
        max_left=plan["max_hours"],
        now=now,
    )
    if reusable is not None:
        row = _link_row(reusable, asset_id, reused=True)
        out.links.append(row)
        out.unchanged.append(
            _entry(asset_id, "REUSED", "a live link of this pipeline", row["link_id"])
        )
        return
    if dry_run:
        out.changed.append(_entry(asset_id, "WOULD_CREATE", "no reusable link"))
        return
    iteration = "" if ctx.chunk_index is None else str(ctx.chunk_index)
    try:
        made = ctx.assets.create_share_link(
            asset_id,
            expires_in_hours=plan["expires_in_hours"],
            idempotency_key=link_key(ctx.execution_id, ctx.instance_id, asset_id, iteration),
            pipeline_id=str(ctx.pipeline_id),
            allow_download=plan["allow_download"],
            subject=plan["subject"],
        )
    except ServiceRefusedError as err:
        out.refused.append(_refusal(asset_id, err))
        return
    link = made.link
    row = _link_row(link, asset_id, reused=not made.created)
    if made.created:
        out.links.append(row)
        out.changed.append(_entry(asset_id, "CREATED", "new link", row["link_id"]))
        return
    # A 200 replay of this step's key (S5): the first link, whatever its state now.
    expires_at = row["expires_at"]
    if link.get("active") is not True:
        out.refused.append(
            _entry(
                asset_id,
                REPLAY_INACTIVE,
                "the retry key returned a link that was revoked",
                row["link_id"],
            )
        )
    elif expires_at is not None and expires_at <= now:
        out.refused.append(
            _entry(
                asset_id,
                REPLAY_EXPIRED,
                "the retry key returned a link that has expired",
                row["link_id"],
            )
        )
    else:
        out.links.append(row)
        out.unchanged.append(
            _entry(asset_id, "REUSED", "the link this step made before", row["link_id"])
        )


def _revoke_one(ctx, asset_id: str, link_id: str | None, dry_run: bool, out: _Outcomes) -> None:
    try:
        links = ctx.assets.list_share_links(asset_id)
    except ServiceRefusedError as err:
        out.refused.append(_refusal(asset_id, err))
        return
    live = [link for link in links if link.get("active") is True and link.get("linkId")]
    if link_id:
        match = next((link for link in live if link["linkId"] == link_id), None)
        if match is None:
            out.unchanged.append(_entry(asset_id, "UNCHANGED", "already revoked or gone", link_id))
            return
        if match.get("pipelineId") != ctx.pipeline_id:
            out.refused.append(
                _entry(asset_id, NOT_OWN, "the link was not made by this pipeline", link_id)
            )
            return
        wanted = [link_id]
    else:
        wanted = [str(link["linkId"]) for link in live if link.get("pipelineId") == ctx.pipeline_id]
        if not wanted:
            out.unchanged.append(_entry(asset_id, "UNCHANGED", "no live link of this pipeline"))
            return
    for one in wanted:
        if dry_run:
            out.changed.append(_entry(asset_id, "WOULD_REVOKE", "live link", one))
            continue
        try:
            revoked = ctx.assets.revoke_share_link(asset_id, one)
        except ServiceRefusedError as err:
            out.refused.append({**_refusal(asset_id, err), "link_id": one})
            continue
        if revoked:
            out.changed.append(_entry(asset_id, "REVOKED", "revoked", one))
        else:
            out.unchanged.append(_entry(asset_id, "UNCHANGED", "already revoked or gone", one))


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Check the guards, then create (or reuse) or revoke links per asset."""
    log = ctx.logger if ctx.logger else logger
    config = ctx.config or {}
    action = str(config.get("action") or "").strip().lower()
    if action not in ACTIONS:
        raise NodePermanentError(f"'{action}' is not an action; expected one of {ACTIONS}.")
    if config.get("password") not in (None, ""):
        raise NodePermanentError("A pipeline share link takes no password; remove 'password'.")
    dry_run = read_flag(config, "dry_run")
    fail_on_refused = read_flag(config, "fail_on_refused")
    if ctx.assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")

    plan: dict[str, Any] = {}
    if action == "create":
        plan["expires_in_hours"] = _whole_hours(config.get("expires_in_hours"))
        plan["reuse_hours"] = _reuse_hours(
            config.get("reuse_if_hours_left"), plan["expires_in_hours"]
        )
        plan["allow_download"] = read_flag(config, "allow_download")
    link_id = str(config.get("link_id") or "").strip() or None

    # Tenant guards and the item cap. A failed read raises: nothing is touched.
    guards = read_pipeline_guards(ctx.http, ctx.tenant_id)
    if action == "create":
        if not guards.share_links_enabled:
            raise NodePermanentError(
                f"{DISABLED}: share links from pipelines are off for this tenant "
                "(pipelines.shareLinksEnabled). Nothing was created."
            )
        plan["max_hours"] = guards.max_share_link_hours
        if plan["expires_in_hours"] > guards.max_share_link_hours:
            raise NodePermanentError(
                f"{OVER_CAP}: expires_in_hours {plan['expires_in_hours']} is over the tenant "
                f"limit of {guards.max_share_link_hours} (pipelines.maxShareLinkHours). "
                "Nothing was created."
            )
    limit = read_pipeline_limits(ctx.http, ctx.tenant_id).max_items_per_state_change
    cap = item_cap(config.get("max_items"), limit)

    targets = resolve_targets(config, inputs.data or {}, ctx.assets, default_scope="asset")
    asset_ids = list(dict.fromkeys(t.asset_id for t in targets))
    if not asset_ids:
        if read_flag(config, "fail_when_empty", True):
            raise NodePermanentError("Nothing to share: no asset was picked or found upstream.")
        return NodeOutput(data=_output(_Outcomes(), action, dry_run, []))
    if len(asset_ids) > cap:
        raise NodePermanentError(
            f"{len(asset_ids)} assets is over the limit of {cap} per step (tenant limit "
            f"{limit}). Nothing was changed."
        )
    if action == "create":
        # Every subject is built before the first call, so a bad segment writes nothing.
        subjects = {a: build_subject(config.get("segment"), a) for a in asset_ids}

    out = _Outcomes()
    for asset_id in asset_ids:
        if action == "create":
            _create_one(ctx, asset_id, {**plan, "subject": subjects[asset_id]}, dry_run, out)
        else:
            _revoke_one(ctx, asset_id, link_id, dry_run, out)

    log.info(
        JOURNAL,
        extra={
            "journal_event": JOURNAL,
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
            f"{len(out.refused)} of {len(asset_ids)} assets were refused ({', '.join(codes)}); "
            f"{len(out.changed)} changed."
        )
    return NodeOutput(data=_output(out, action, dry_run, asset_ids))
