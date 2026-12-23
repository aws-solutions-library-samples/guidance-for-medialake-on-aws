"""set-entity-state 1.0.0: archive, trash or restore entities. Never purge.

An unattended step that changes entities, so the guards come first:

* ``action`` is one of ``archive``, ``trash``, ``restore``. There is no purge action, and
  the node never calls a purge route.
* The cap is the tenant's ``maxItemsPerStateChange``; ``max_items`` can only lower it. It is
  checked before the first call. A failed limit read fails the step.
* An empty pick is never read as "all".
* Every entity is read first (``POST /entities/batch-get``), so one already in the wanted
  state is ``unchanged`` and a second run of the same step writes nothing. Trash answers 204
  whether or not the entity was already in the trash, so only that read can tell.

Outcome per entity, from the service's answer:

=================================  =============================================
Answer                             Outcome
=================================  =============================================
archive 403 ``UNATTENDED_IDENTITIES_OFF``  ``refused`` with that code (Q29)
archive 4xx ``ENT_NOT_AN_IDENTITY``        ``refused`` ``NOT_AN_IDENTITY``
archive of a merged entity (422)   ``refused`` ``MERGED`` (also caught by the read)
restore 409 ``NOT_IN_TRASH``       ``unchanged``
restore 409 ``ENTITY_PURGING``     ``refused``
restore 409 ``ENTITY_TYPE_UNAVAILABLE``  ``refused``
``CONFLICT_RETRY`` (any status)    the step fails retryable; a retry finds the
                                   finished entities ``unchanged``
any other 403                      the step fails (not retried)
=================================  =============================================

Other refusals are ``refused`` with the service's code. Denied, throttled and 5xx answers
propagate typed, so the runtime retries only what a retry can clear.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.entity_state import (  # noqa: E402
    ENTITY_TYPE_UNAVAILABLE,
    NOT_AN_IDENTITY,
    NOT_IN_TRASH,
    UNATTENDED_IDENTITIES_OFF,
    archive_entity,
    restore_entity,
    trash_entity,
)
from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.service_errors import (  # noqa: E402
    ServiceCallError,
    ServiceDeniedError,
    ServiceRefusedError,
    error_for_response,
)
from medialake_node_core.service_urls import ServicePaths, service_url  # noqa: E402
from medialake_node_core.tenant_settings import item_cap, read_pipeline_limits  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)

__all__ = ["handler", "requested_ids"]

logger = logging.getLogger(__name__)

ACTIONS = ("archive", "trash", "restore")
#: The ``policyRef`` recorded on an unattended archive, with the node run id as ``runId``.
POLICY_REF = "pipeline:set-entity-state"
#: The batch-get route's own limit per call.
READ_CHUNK = 100

ENTITY_PURGING = "ENTITY_PURGING"
CONFLICT_RETRY = "CONFLICT_RETRY"
MERGED = "MERGED"
NOT_FOUND = "NOT_FOUND"
NO_ACCESS = "NO_ACCESS"

#: Restore codes that are an outcome for that entity, not a failure of the step.
RESTORE_REFUSED = {ENTITY_PURGING, ENTITY_TYPE_UNAVAILABLE}


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def _text_list(value: Any) -> list[str]:
    """A list of non-empty strings from a list, a JSON list string or a comma string."""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                value = json.loads(text)
            except json.JSONDecodeError as exc:
                raise NodePermanentError(f"entity_ids is not a JSON list: {exc}") from exc
        else:
            value = text.split(",")
    if not isinstance(value, list):
        raise NodePermanentError(f"entity_ids must be a list of ids, got {type(value).__name__}.")
    out: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            raise NodePermanentError(f"entity_ids holds a non-string value: {raw!r}.")
        if raw.strip():
            out.append(raw.strip())
    return out


def _given(value: Any) -> bool:
    return value is not None and not (isinstance(value, str) and not value.strip())


def requested_ids(config_ids: Any, subject_inputs: list[dict[str, Any]]) -> list[str]:
    """The configured ids, else the run's entity subjects (only when the setting is unset)."""
    ids = _text_list(config_ids)
    if not ids and not _given(config_ids):
        ids = [
            str(ref["entityId"])
            for ref in subject_inputs or []
            if isinstance(ref, dict) and ref.get("kind") == "entity" and ref.get("entityId")
        ]
    return list(dict.fromkeys(ids))


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


class _Outcomes:
    def __init__(self) -> None:
        self.changed: list[dict[str, Any]] = []
        self.unchanged: list[dict[str, Any]] = []
        self.refused: list[dict[str, Any]] = []


def _entry(entity_id: str, code: str, reason: str) -> dict[str, Any]:
    return {"entity_id": entity_id, "code": code, "reason": reason}


def _output(out: _Outcomes, action: str, dry_run: bool) -> dict[str, Any]:
    return {
        "changed": out.changed,
        "unchanged": out.unchanged,
        "refused": out.refused,
        "changed_count": len(out.changed),
        "unchanged_count": len(out.unchanged),
        "refused_count": len(out.refused),
        "action": action,
        "dry_run": dry_run,
        "entity_ids": [e["entity_id"] for e in (*out.changed, *out.unchanged)],
    }


# ---------------------------------------------------------------------------
# Service calls
# ---------------------------------------------------------------------------


def _read(ctx: NodeContext, ids: list[str]) -> dict[str, dict[str, Any]]:
    """Each id's batch-get summary (``result``, ``status``, ``lifecycleState``, ``trashed``)."""
    url = service_url(ServicePaths.ENTITIES, "batch-get")
    found: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), READ_CHUNK):
        response = ctx.http.post(url, json={"entityIds": ids[start : start + READ_CHUNK]})
        if not 200 <= response.status_code < 300:
            raise error_for_response(response, service="entities", action="batch-get")
        body = response.json()
        data = body.get("data") if isinstance(body, dict) else None
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            raise NodePermanentError("entities: batch-get answered without a results list.")
        for row in results:
            if isinstance(row, dict) and row.get("entityId"):
                found[str(row["entityId"])] = row
    return found


def _retry_if_conflict(err: ServiceCallError, entity_id: str) -> None:
    """``CONFLICT_RETRY`` fails the step retryable (the route answers it as a 503)."""
    if err.code == CONFLICT_RETRY:
        raise NodeTransientError(
            f"Entity {entity_id}: too many concurrent writes ({CONFLICT_RETRY}); retry."
        ) from err


def _is_trashed(summary: dict[str, Any]) -> bool:
    return bool(summary.get("trashed")) or str(summary.get("status") or "").lower() == "deleted"


def _lifecycle(summary: dict[str, Any]) -> str:
    return str(summary.get("lifecycleState") or "").lower()


def _archive(ctx, entity_id, summary, reason, dry_run, out) -> None:
    state = _lifecycle(summary)
    if state == "merged":
        into = summary.get("mergedInto") or "another entity"
        out.refused.append(_entry(entity_id, MERGED, f"merged into {into}"))
        return
    if state == "archived":
        out.unchanged.append(_entry(entity_id, "UNCHANGED", "already archived"))
        return
    if dry_run:
        out.changed.append(_entry(entity_id, "WOULD_CHANGE", f"{state or 'active'} -> archived"))
        return
    run_id = str(ctx.node_run_id or ctx.execution_id or "")
    try:
        archive_entity(ctx.http, entity_id, policy_ref=POLICY_REF, run_id=run_id, reason=reason)
    except ServiceDeniedError as err:
        if err.code != UNATTENDED_IDENTITIES_OFF:
            raise
        out.refused.append(_entry(entity_id, UNATTENDED_IDENTITIES_OFF, err.message))
        return
    except ServiceRefusedError as err:
        _retry_if_conflict(err, entity_id)
        if err.code == NOT_AN_IDENTITY:
            out.refused.append(_entry(entity_id, "NOT_AN_IDENTITY", err.message))
        elif err.status_code == 422 and "merged" in (err.message or "").lower():
            out.refused.append(_entry(entity_id, MERGED, err.message))
        else:
            out.refused.append(_entry(entity_id, err.code, err.message))
        return
    out.changed.append(_entry(entity_id, "CHANGED", f"{state or 'active'} -> archived"))


def _trash(ctx, entity_id, summary, dry_run, out) -> None:
    if _is_trashed(summary):
        out.unchanged.append(_entry(entity_id, "UNCHANGED", "already in the trash"))
        return
    if dry_run:
        out.changed.append(_entry(entity_id, "WOULD_CHANGE", "-> trash"))
        return
    try:
        trash_entity(ctx.http, entity_id)
    except ServiceRefusedError as err:
        _retry_if_conflict(err, entity_id)
        code = NOT_FOUND if err.status_code == 404 else err.code
        out.refused.append(_entry(entity_id, code, err.message))
        return
    out.changed.append(_entry(entity_id, "CHANGED", "-> trash"))


def _restore(ctx, entity_id, summary, dry_run, out) -> None:
    if not _is_trashed(summary):
        out.unchanged.append(_entry(entity_id, NOT_IN_TRASH, "not in the trash"))
        return
    if dry_run:
        out.changed.append(_entry(entity_id, "WOULD_CHANGE", "trash -> restored"))
        return
    try:
        restore_entity(ctx.http, entity_id)
    except ServiceRefusedError as err:
        _retry_if_conflict(err, entity_id)
        if err.code == NOT_IN_TRASH:
            out.unchanged.append(_entry(entity_id, NOT_IN_TRASH, "not in the trash"))
        elif err.code in RESTORE_REFUSED:
            out.refused.append(_entry(entity_id, err.code, err.message))
        else:
            code = NOT_FOUND if err.status_code == 404 else err.code
            out.refused.append(_entry(entity_id, code, err.message))
        return
    out.changed.append(_entry(entity_id, "CHANGED", "trash -> restored"))


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001 — config-driven
    """Check the guards, act on every entity, and report each one's outcome."""
    log = ctx.logger if ctx.logger else logger
    config = ctx.config or {}

    action = str(config.get("action") or "").strip().lower()
    if action not in ACTIONS:
        raise NodePermanentError(f"'{action}' is not an action; expected one of {ACTIONS}.")
    dry_run = read_flag(config, "dry_run")
    fail_on_refused = read_flag(config, "fail_on_refused")
    reason = str(config.get("reason") or "").strip() or None
    if ctx.http is None:
        raise NodePermanentError("set-entity-state needs ctx.http; none is configured.")

    limit = read_pipeline_limits(ctx.http, ctx.tenant_id).max_items_per_state_change
    cap = item_cap(config.get("max_items"), limit)

    ids = requested_ids(config.get("entity_ids"), ctx.subject_inputs)
    if not ids:
        if read_flag(config, "fail_when_empty", True):
            raise NodePermanentError("Nothing to act on: no entity id was given or found.")
        return NodeOutput(data=_output(_Outcomes(), action, dry_run))
    if len(ids) > cap:
        raise NodePermanentError(
            f"{len(ids)} entities is over the limit of {cap} per step (tenant limit {limit}). "
            "Nothing was changed."
        )

    summaries = _read(ctx, ids)
    out = _Outcomes()
    for entity_id in ids:
        summary = summaries.get(entity_id) or {"result": "not_found"}
        result = str(summary.get("result") or "not_found")
        if result == "no_access":
            out.refused.append(_entry(entity_id, NO_ACCESS, "the pipeline cannot read it"))
            continue
        if result != "found":
            out.refused.append(_entry(entity_id, NOT_FOUND, "no such entity"))
            continue
        if action == "archive":
            _archive(ctx, entity_id, summary, reason, dry_run, out)
        elif action == "trash":
            _trash(ctx, entity_id, summary, dry_run, out)
        else:
            _restore(ctx, entity_id, summary, dry_run, out)

    log.info(
        "ENTITY_STATE_SET",
        extra={
            "journal_event": "ENTITY_STATE_SET",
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
            f"{len(out.refused)} of {len(ids)} entities were refused ({', '.join(codes)}); "
            f"{len(out.changed)} changed."
        )
    return NodeOutput(data=_output(out, action, dry_run))
