"""Playback state-index rebuild tool.

The state-rebuild half of the recovery contract — and what the mandatory
alias pair exists for:

    provision the next concrete state index → scan the canonical DynamoDB
    execution records → project through the CURRENT contract → validate →
    atomically swap the aliases → retain the previous index through a
    rollback window.

Manually invoked (no event source), phase-driven so each invocation is
bounded and auditable::

    {"phase": "project", "target_index": "ml-pipeline-execution-state-000002",
     "next_token"?: {...}}          — bounded scan+project slice; repeat with
                                      the returned next_token until null
    {"phase": "status", "target_index"?} — alias→index mapping + doc counts,
                                      the count/tenant validation aid
    {"phase": "cutover", "target_index": ...}
                                    — ATOMIC alias swap (write+read in one
                                      update_aliases call); the previous
                                      index is retained, never deleted here

Projection notes:

* Root resolution runs per row with a parent cache — the SAME
  ``resolve_root`` + ``build_state_document`` the live dispatcher uses, so
  a rebuilt document is byte-shaped like a live one.
* The reconciler-owned ``playback`` object cannot be rebuilt from DynamoDB
  (it exists only in OpenSearch). Rebuilt documents are born with
  ``playback.coverage=none`` — deliberately: the scheduled repair sweep
  finds terminal executions without verified coverage and re-verifies them,
  so coverage self-heals after a cutover instead of being faked.
"""

from __future__ import annotations

import os
import time
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Attr
from domain.playback_state import build_state_document, resolve_root
from infra.playback_mappings import STATE_PATTERN, STATE_READ_ALIAS, STATE_WRITE_ALIAS

from shared_utilities import background_middleware
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")

#: EXEC rows projected per invocation — bounded so a large table is rebuilt
#: by repeated invocation (continuation token in/out), never a mid-write
#: Lambda timeout.
_MAX_ROWS = 2_000

_table = None
_os_client = None


def _get_table():
    global _table  # noqa: PLW0603
    if _table is None:
        import boto3  # noqa: PLC0415

        _table = boto3.resource("dynamodb").Table(_EXECUTIONS_TABLE)
    return _table


def _get_os_client():
    global _os_client  # noqa: PLW0603
    if _os_client is None:
        from opensearch_client import get_client  # noqa: PLC0415

        _os_client = get_client()
    return _os_client


# ---------------------------------------------------------------------------
# phase: project
# ---------------------------------------------------------------------------


def _project_slice(payload: dict[str, Any], table: Any, os_client: Any) -> dict[str, Any]:
    """Scan one bounded slice of EXEC rows into the target concrete index."""
    target_index = str(payload.get("target_index") or "")
    if not target_index or not target_index.startswith("ml-pipeline-execution-state"):
        raise ValueError(
            "phase=project requires target_index matching "
            f"{STATE_PATTERN!r} (a concrete rebuild index, never an alias)"
        )
    if target_index in (STATE_WRITE_ALIAS, STATE_READ_ALIAS):
        raise ValueError("target_index must be a concrete index, not the live alias")

    scan_kwargs: dict[str, Any] = {
        "FilterExpression": Attr("SK").begins_with("EXEC#"),
        "Limit": 500,
    }
    if payload.get("next_token"):
        scan_kwargs["ExclusiveStartKey"] = payload["next_token"]

    projected = 0
    degraded = 0
    next_token: dict[str, Any] | None = None
    parent_cache: dict[tuple[str, str], dict[str, Any] | None] = {}

    def _get_parent(tenant_id: str, exec_id: str) -> dict[str, Any] | None:
        cache_key = (tenant_id, exec_id)
        if cache_key not in parent_cache:
            resp = table.get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": f"EXEC#{exec_id}"})
            parent_cache[cache_key] = resp.get("Item")
        return parent_cache[cache_key]

    while projected < _MAX_ROWS:
        resp = table.scan(**scan_kwargs)
        items = resp.get("Items", [])
        for item in items:
            tenant_id = str(item.get("tenant_id", ""))
            execution_id = str(item.get("execution_id", ""))
            if not tenant_id or not execution_id:
                continue

            root_id, root_status = resolve_root(item, lambda eid, t=tenant_id: _get_parent(t, eid))
            if root_status == "degraded":
                degraded += 1
            doc = build_state_document(
                item,
                root_execution_id=root_id,
                root_resolution_status=root_status,
                projected_at=utc_iso(),
                projection_revision=int(time.time() * 1000),
            )
            # Born unverified — the repair sweep re-verifies coverage after
            # cutover; a rebuild must never fake a reconciler verdict.
            doc["playback"] = {"coverage": "none"}
            os_client.index(index=target_index, id=execution_id, body=doc)
            projected += 1
            if projected >= _MAX_ROWS:
                # Mid-page stop: resume exclusively after THIS row. Handing back
                # `LastEvaluatedKey` here pointed past the whole scan page, so
                # every row in it that had not been projected yet was skipped
                # forever — the run still reported success. `LastEvaluatedKey` is
                # only safe once a page has been fully consumed (below).
                next_token = {"PK": item["PK"], "SK": item["SK"]}
                break

        if projected >= _MAX_ROWS:
            break
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            next_token = None
            break
        scan_kwargs["ExclusiveStartKey"] = last_key

    return {
        "phase": "project",
        "target_index": target_index,
        "projected": projected,
        "degraded_roots": degraded,
        # Continuation for the next invocation; None = table exhausted.
        "next_token": next_token,
    }


# ---------------------------------------------------------------------------
# phase: status
# ---------------------------------------------------------------------------


def _status(payload: dict[str, Any], os_client: Any) -> dict[str, Any]:
    """Alias→index mapping + document counts — the drill validation aid."""
    aliases: dict[str, list[str]] = {}
    for alias in (STATE_WRITE_ALIAS, STATE_READ_ALIAS):
        try:
            # Index-qualified so FGAC evaluates against the role's OWN state
            # pattern — an unqualified GET /_alias/{name} resolves across ALL
            # indices and the security plugin 403s it (found live: status
            # reported both aliases empty on a healthy cluster).
            resolved = os_client.indices.get_alias(index=STATE_PATTERN, name=alias)
            aliases[alias] = sorted(resolved.keys())
        except Exception:  # noqa: BLE001 — absent alias is reportable state
            aliases[alias] = []

    counts: dict[str, int] = {}
    for index in sorted({i for indices in aliases.values() for i in indices}):
        counts[index] = int(os_client.count(index=index).get("count", 0))
    target_index = str(payload.get("target_index") or "")
    if target_index and target_index not in counts:
        counts[target_index] = int(os_client.count(index=target_index).get("count", 0))

    return {"phase": "status", "aliases": aliases, "doc_counts": counts}


# ---------------------------------------------------------------------------
# phase: cutover
# ---------------------------------------------------------------------------


def _cutover(payload: dict[str, Any], os_client: Any) -> dict[str, Any]:
    """Atomically repoint BOTH aliases at the rebuilt index.

    One ``update_aliases`` call carries every remove+add, so readers and
    writers move together — no instant where the write alias points at the
    new index while reads still serve the old one, or vice versa. The
    previous index is retained (rollback window); deleting it is a separate,
    human, decision.
    """
    target_index = str(payload.get("target_index") or "")
    if not target_index:
        raise ValueError("phase=cutover requires target_index")

    doc_count = int(os_client.count(index=target_index).get("count", 0))
    if doc_count == 0 and not bool(payload.get("allow_empty", False)):
        raise ValueError(
            f"target index {target_index!r} holds zero documents — refusing "
            "to cut the live aliases over to an empty index (pass "
            "allow_empty: true only if that is genuinely intended)"
        )

    actions: list[dict[str, Any]] = []
    previous: dict[str, list[str]] = {}
    for alias in (STATE_WRITE_ALIAS, STATE_READ_ALIAS):
        try:
            # Index-qualified for FGAC — see _status.
            current = sorted(os_client.indices.get_alias(index=STATE_PATTERN, name=alias).keys())
        except Exception:  # noqa: BLE001 — first cutover on a fresh cluster
            current = []
        previous[alias] = current
        actions.extend(
            {"remove": {"index": index, "alias": alias}}
            for index in current
            if index != target_index
        )
        actions.append({"add": {"index": target_index, "alias": alias}})

    os_client.indices.update_aliases(body={"actions": actions})
    logger.info(
        "Playback state aliases cut over",
        extra={"target_index": target_index, "previous": previous},
    )
    return {
        "phase": "cutover",
        "target_index": target_index,
        "doc_count": doc_count,
        # The rollback window: these indices still exist, unaliased.
        "previous_indices": previous,
    }


def rebuild(payload: dict[str, Any], *, table: Any, os_client: Any) -> dict[str, Any]:
    """Dispatch one phase of the state rebuild (testable core)."""
    phase = str(payload.get("phase") or "")
    if phase == "project":
        return _project_slice(payload, table, os_client)
    if phase == "status":
        return _status(payload, os_client)
    if phase == "cutover":
        return _cutover(payload, os_client)
    raise ValueError(f"unknown phase {phase!r} — expected project | status | cutover")


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Manual-invoke entry point for the state alias-cutover drill."""
    if not _EXECUTIONS_TABLE:
        raise RuntimeError("EXECUTIONS_TABLE is not configured")
    result = rebuild(event or {}, table=_get_table(), os_client=_get_os_client())
    logger.info("Playback state rebuild phase complete", extra={"phase": result.get("phase")})
    return result
