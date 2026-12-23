"""send-notification 1.0.0: send an in-app message to people and teams as the pipeline.

One ``POST /notifications/send`` per step. The route expands teams to their members,
removes duplicate people, and sends once per person. It answers one outcome each:
``delivered``, ``filtered`` (the person turned ``pipeline_message`` off) or ``not_found``.

The recipient cap is the tenant's ``pipelines.maxNotificationRecipients``; the node's own
``max_recipients`` can only lower it. The node sends the cap as ``maxRecipients``. Over
it the route answers 422 ``RECIPIENT_LIMIT_EXCEEDED`` and sends nothing; the step fails
and is not retried.

Retry safety: the ``idempotencyKey`` is a hash of the execution and the step, so a
retried step gives each person the one message they already have.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.service_errors import error_for_response  # noqa: E402
from medialake_node_core.service_urls import ServicePaths, service_url  # noqa: E402
from medialake_node_core.step_keys import step_key  # noqa: E402
from medialake_node_core.tenant_settings import read_pipeline_limits  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["check_action_url", "handler", "notification_key"]

logger = logging.getLogger(__name__)

NOTIFICATION_TYPE = "pipeline_message"
PRIORITIES = ("low", "normal", "high")
OUTCOMES = ("delivered", "filtered", "not_found")
_SERVICE = "Notifications Service"

JOURNAL_SENT = "PIPELINE_NOTIFICATION_SENT"


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def notification_key(execution_id: str, instance_id: str, iteration: str = "") -> str:
    """One key per run, step and Map iteration: a retry of one iteration re-presents it.

    ``iteration`` is the Map chunk index, empty outside a Map. Every iteration shares the
    execution and step, so without it only the first iteration would notify.
    """
    return step_key("sn-", [execution_id, instance_id, iteration])


def check_action_url(value: str) -> str:
    """An in-app path, by the route's own rule: one leading "/", no scheme, no backslash."""
    if (
        not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or ":" in value.split("?", 1)[0].split("#", 1)[0]
        or any(ord(ch) < 0x20 for ch in value)
    ):
        raise NodePermanentError(
            f"action_url must be an in-app path starting with one '/'; got {value!r}."
        )
    return value


def _ids(value: Any, name: str) -> list[str]:
    """A list of ids from a list, a JSON list or a comma string; blanks dropped, order kept."""
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                value = json.loads(text)
            except json.JSONDecodeError as exc:
                raise NodePermanentError(f"'{name}' is not a valid JSON list: {exc}") from exc
        else:
            value = text.split(",")
    if value is None:
        return []
    if not isinstance(value, list):
        raise NodePermanentError(f"'{name}' must be a list of ids.")
    return list(dict.fromkeys(str(v).strip() for v in value if str(v or "").strip()))


def _cap(config: dict[str, Any], tenant_max: int) -> int:
    raw = config.get("max_recipients")
    if raw in (None, ""):
        return tenant_max
    try:
        own = int(raw)
    except (TypeError, ValueError) as exc:
        raise NodePermanentError(f"max_recipients must be a whole number; got {raw!r}.") from exc
    if own < 1:
        raise NodePermanentError(f"max_recipients must be at least 1; got {own}.")
    return min(own, tenant_max)


def _default_action_url(ctx: NodeContext) -> str | None:
    """The subject asset's page (frontend route ``/assets/$assetId``), when the run has one."""
    asset_ids = [a for a in (ctx.subject_asset_ids or []) if a]
    return f"/assets/{quote(asset_ids[0], safe='')}" if asset_ids else None


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001
    """Send one in-app message to the named people and teams, held to the tenant cap."""
    log = ctx.logger if ctx.logger else logger
    config = ctx.config or {}
    title = str(config.get("title") or "").strip()
    body = str(config.get("body") or "").strip()
    if not title or not body:
        raise NodePermanentError("A notification needs both a title and a body.")
    priority = str(config.get("priority") or "normal").strip().lower()
    if priority not in PRIORITIES:
        raise NodePermanentError(f"priority must be one of {PRIORITIES}; got {priority!r}.")
    raw_url = str(config.get("action_url") or "").strip()
    action_url = check_action_url(raw_url) if raw_url else _default_action_url(ctx)

    users = _ids(config.get("users"), "users")
    teams = _ids(config.get("teams"), "teams")
    run_starter = "not_requested"
    if read_flag(config, "notify_run_starter"):
        starter = str(ctx.triggered_by or "").strip()
        if starter:
            run_starter = "added"
            if starter not in users:
                users.append(starter)
        else:
            run_starter = "skipped_no_starter"
            log.info("No person started this run; notify_run_starter adds nobody.")
    if not users and not teams:
        reason = (
            "notify_run_starter is on, but no person started this run (an event did), "
            "and no users or teams are named."
            if run_starter == "skipped_no_starter"
            else "No recipients: name users or teams, or turn on notify_run_starter."
        )
        raise NodePermanentError(reason)

    limits = read_pipeline_limits(ctx.http, ctx.tenant_id)
    cap = _cap(config, limits.max_notification_recipients)

    request: dict[str, Any] = {
        "recipientUserIds": users,
        "recipientTeamIds": teams,
        "maxRecipients": cap,
        "notificationType": NOTIFICATION_TYPE,
        "idempotencyKey": notification_key(
            ctx.execution_id,
            ctx.instance_id,
            "" if ctx.chunk_index is None else str(ctx.chunk_index),
        ),
        "title": title,
        "body": body,
        "priority": priority,
    }
    if action_url:
        request["actionUrl"] = action_url
    group_key = str(config.get("group_key") or "").strip()
    if group_key:
        request["groupKey"] = group_key

    response = ctx.http.post(service_url(ServicePaths.NOTIFICATIONS, "/send"), json=request)
    status = int(getattr(response, "status_code", 0) or 0)
    if not 200 <= status < 300:
        # 422 RECIPIENT_LIMIT_EXCEEDED: the route sent nothing. Not retried (a 4xx).
        raise error_for_response(response, service=_SERVICE, action="send notification")
    payload = response.json()
    data = payload.get("data", payload) if isinstance(payload, dict) else {}
    results = data.get("results") if isinstance(data, dict) else None

    grouped: dict[str, list[str]] = {o: [] for o in OUTCOMES}
    for row in results or []:
        if isinstance(row, dict) and row.get("outcome") in grouped:
            grouped[row["outcome"]].append(str(row.get("userId") or ""))
    counts = {o: len(grouped[o]) for o in OUTCOMES}
    log.info(
        JOURNAL_SENT,
        extra={
            "journal_event": JOURNAL_SENT,
            "user_count": len(users),
            "team_count": len(teams),
            "max_recipients": cap,
            **{f"count_{o}": n for o, n in counts.items()},
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(data={**grouped, "counts": counts, "run_starter": run_starter})
