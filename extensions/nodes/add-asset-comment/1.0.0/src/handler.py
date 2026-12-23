"""add-asset-comment 1.0.0: post a comment on an asset as the pipeline.

``POST /assets/{id}/comments`` through ``ctx.assets.create_comment``, one comment per
target: the asset, or each picked representation (that comment lands on its asset).
The node calls as the ``pipeline-node`` service identity, so the author is shown as
"Pipeline: <pipeline name>".

Retry safety: every comment carries an ``idempotencyKey`` hashed from the execution,
the step, the asset and the representation. The service author is the same for every
pipeline, so the key must name the run and the step; ``retry_attempt`` and
``node_run_id`` change per attempt and are kept out of it.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.refs import RefError, owning_asset_id, parse_ref  # noqa: E402
from medialake_node_core.step_keys import step_key  # noqa: E402
from medialake_node_core.targets import Target, resolve_targets, to_items  # noqa: E402
from medialake_node_core.tenant_settings import item_cap, read_pipeline_limits  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["author_label", "build_subject", "comment_key", "handler", "render_body"]

logger = logging.getLogger(__name__)

AUTHOR_PREFIX = "Pipeline: "
AUTHOR_LABEL_MAX = 120
KEY_MAX = 128
BODY_MAX = 10_000
MENTIONS_MAX = 50
MENTION_KINDS = ("user", "team")
_US = 1_000_000

JOURNAL_COMMENTED = "ASSET_COMMENTS_POSTED"


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def author_label(pipeline_name: str) -> str:
    """The author shown on the comment: "Pipeline: <name>", at most 120 characters."""
    return f"{AUTHOR_PREFIX}{pipeline_name}"[:AUTHOR_LABEL_MAX]


def comment_key(
    execution_id: str,
    instance_id: str,
    asset_id: str,
    rep_id: str | None,
    iteration: str = "",
) -> str:
    """One key per run, step, Map iteration, asset and representation.

    A retry returns the first comment. ``iteration`` is the Map chunk index, empty outside
    a Map: every iteration shares the execution and step.
    """
    key = step_key("aac-", [execution_id, instance_id, iteration, asset_id, rep_id or ""])
    return key[:KEY_MAX]


def render_body(template: str, rep_id: str | None, purpose: str) -> str:
    """Fill ``{{representation.id}}`` and ``{{representation.purpose}}`` ("" for an asset)."""
    return template.replace("{{representation.id}}", rep_id or "").replace(
        "{{representation.purpose}}", purpose
    )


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
    """The comment subject for ``asset_id``: ``None`` (the whole asset) or a segment ref.

    ``segment`` is ``{start, end}`` in seconds, ``{ref: <ref>}``, or a ref itself. A ref
    must name this asset; the route refuses a subject on another asset.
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


def _mentions(raw: Any) -> list[dict[str, str]]:
    raw = _json_value(raw, "mentions")
    if not raw:
        return []
    if not isinstance(raw, list):
        raise NodePermanentError("'mentions' must be a list of {kind, id}.")
    out: list[dict[str, str]] = []
    for entry in raw:
        kind = str(entry.get("kind") or "").strip() if isinstance(entry, dict) else ""
        mention_id = str(entry.get("id") or "").strip() if isinstance(entry, dict) else ""
        if kind not in MENTION_KINDS or not mention_id:
            raise NodePermanentError(f"A mention needs kind user or team and an id; got {entry!r}.")
        out.append({"kind": kind, "id": mention_id})
    if len(out) > MENTIONS_MAX:
        raise NodePermanentError(f"A comment may mention at most {MENTIONS_MAX}; got {len(out)}.")
    return out


def _purposes_by_rep(ctx: NodeContext, targets: list[Target]) -> dict[str, str]:
    """Representation id to its purposes, read only for assets with picked representations."""
    out: dict[str, str] = {}
    for asset_id in dict.fromkeys(t.asset_id for t in targets if t.representation_ids):
        for rep in ctx.assets.list_representations(asset_id) or []:
            rep_id = str(rep.get("representationId") or rep.get("representation_id") or "")
            if rep_id:
                out[rep_id] = ", ".join(str(p) for p in rep.get("purposes") or [])
    return out


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Post one comment per target as the pipeline and report each one."""
    log = ctx.logger if ctx.logger else logger
    config = ctx.config or {}
    template = str(config.get("body") or "")
    if not template.strip():
        raise NodePermanentError("'body' is empty; a comment needs text.")
    mentions = _mentions(config.get("mentions"))
    reply_to = str(config.get("reply_to") or "").strip() or None
    label = author_label(str(ctx.pipeline_name))

    targets = resolve_targets(config, inputs.data or {}, ctx.assets)
    if not targets:
        if read_flag(config, "fail_when_empty", True):
            raise NodePermanentError(
                "Nothing to comment on: 'items' is empty and the upstream payload names no asset."
            )
        return NodeOutput(data={"comments": [], "items": []})
    # Every subject and body is built before the first post, so a bad segment or an
    # over-long body fails the step with nothing written.
    purposes = _purposes_by_rep(ctx, targets) if "{{representation.purpose}}" in template else {}
    planned: list[dict[str, Any]] = []
    for target in targets:
        subject = build_subject(config.get("segment"), target.asset_id)
        for rep_id in target.representation_ids or (None,):
            body = render_body(template, rep_id, purposes.get(rep_id or "", ""))
            if len(body) > BODY_MAX:
                raise NodePermanentError(
                    f"The comment body is {len(body)} characters; the limit is {BODY_MAX}."
                )
            planned.append(
                {"asset_id": target.asset_id, "rep_id": rep_id, "subject": subject, "body": body}
            )

    # The tenant cap on state changes, counted in comments. A node's own max_items can only
    # lower it. Checked before the first post, so an over-limit step posts nothing.
    limit = read_pipeline_limits(ctx.http, ctx.tenant_id).max_items_per_state_change
    cap = item_cap(config.get("max_items"), limit)
    if len(planned) > cap:
        raise NodePermanentError(
            f"{len(planned)} comments is over the limit of {cap} per step (tenant limit "
            f"{limit}). Nothing was posted."
        )

    comments: list[dict[str, Any]] = []
    for plan in planned:
        created = ctx.assets.create_comment(
            plan["asset_id"],
            body=plan["body"],
            subject=plan["subject"],
            parent_comment_id=reply_to,
            mentions=mentions or None,
            idempotency_key=comment_key(
                ctx.execution_id,
                ctx.instance_id,
                plan["asset_id"],
                plan["rep_id"],
                "" if ctx.chunk_index is None else str(ctx.chunk_index),
            ),
            author_label=label,
        )
        comments.append(
            {
                "comment_id": str(created.get("commentId") or ""),
                "asset_id": plan["asset_id"],
                "representation_id": plan["rep_id"],
                "subject": created.get("subject")
                or plan["subject"]
                or {"kind": "asset", "assetId": plan["asset_id"]},
            }
        )

    log.info(
        JOURNAL_COMMENTED,
        extra={
            "journal_event": JOURNAL_COMMENTED,
            "comment_count": len(comments),
            "asset_count": len(targets),
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(data={"comments": comments, "items": to_items(targets)})
