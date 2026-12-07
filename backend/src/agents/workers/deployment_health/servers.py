"""MCP server validation, re-sync and health probes.

The deployment health worker runs this every 5 minutes, and the register,
rotate and sync routes invoke it at once for one server. It is the one health
health worker, so servers add no Lambda, schedule or queue.

- A ``validating`` server whose target is READY is scanned through the gateway
  and finished with ``complete_validation``. A target that
  failed fails the validation; one still being created waits, and a validation
  older than 10 minutes expires.
- A re-sync scans again and writes one ToolQuarantined per changed tool in the
  same transaction as the first write.
- Every ``available`` server is probed with ``tools/list``: one failure makes
  it ``degraded``, three in a row ``unhealthy``, a success ``healthy`` and resets
  the count. Only a change is written.
"""

from __future__ import annotations

import contextlib
import uuid
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

SCHEMA_VERSION = "2.0.0"
PERFORMED_BY = "system:server-health"
SYSTEM_PERMISSIONS = {"platform.agents:manage", "agents:manage"}


def _scan(aws: Any, server: Any, token: Any) -> dict[str, Any]:
    try:
        return aws.list_target_tools(server.gateway_target_name or "", token())
    except Exception as exc:  # noqa: BLE001 — an unreachable server fails the check
        logger.warning(
            "scan failed", extra={"server_id": server.server_id, "error": type(exc).__name__}
        )
        return {"error": type(exc).__name__}


#: How long after a first sign-in a still-pending target is waited for.
FIRST_SIGN_IN_WAIT_SECONDS = 600


def _just_signed_in(server: Any, now: str) -> bool:
    from datetime import datetime

    at = getattr(server, "first_sign_in_at", None)
    if not at:
        return False

    def parse(ts: str) -> datetime:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))

    return (parse(now) - parse(at)).total_seconds() < FIRST_SIGN_IN_WAIT_SECONDS


def validate(server: Any, *, service: Any, aws: Any, token: Any, now: str) -> str:
    """Finish one validating server; returns what happened, for the counts."""
    if service.expire_validation(server.server_id, now=now) is not None:
        return "expired"
    if not server.gateway_target_id:
        return "waiting"
    status, reasons = aws.target_status(server.gateway_target_id)
    if status in ("CREATING", "UPDATING", "SYNCHRONIZING"):
        return "waiting"
    if status.endswith("PENDING_AUTH"):
        if _just_signed_in(server, now):
            return "waiting"
        service.complete_validation(server.server_id, {"error": "authorization-pending"})
        return "failed"
    if status != "READY":
        logger.warning(
            "target not ready",
            extra={"server_id": server.server_id, "status": status, "reasons": reasons},
        )
        service.complete_validation(
            server.server_id, {"error": f"target-{status.lower() or 'missing'}"}
        )
        return "failed"
    done = service.complete_validation(server.server_id, _scan(aws, server, token))
    return done.status.value


def quarantine_events(server: Any, prior: list[Any], scanned: list[dict[str, Any]], *, now: str):
    """ToolQuarantined for each active tool whose digest the scan changes."""
    from domain.models import OutboxRecord
    from domain.tools_registry import tool_digest

    tenant = "SYSTEM" if server.owner_scope.value == "platform" else server.tenant_id
    by_name = {t.source_name: t for t in prior if t.status.value == "active"}
    out = []
    for raw in scanned:
        old = by_name.get(str(raw.get("name") or ""))
        if old is None:
            continue
        new = tool_digest(raw)
        if new == old.digest:
            continue
        event_id = str(uuid.uuid4())
        out.append(
            OutboxRecord(
                event_id=event_id,
                tenant_id=tenant,
                detail_type="ToolQuarantined",
                detail={
                    "tenant_id": tenant,
                    "event_id": event_id,
                    "correlation_id": event_id,
                    "performed_by": PERFORMED_BY,
                    "schema_version": SCHEMA_VERSION,
                    "occurred_at": now,
                    "server_id": server.server_id,
                    "tool_id": old.tool_id,
                    "previous_digest": old.digest,
                    "new_digest": new,
                },
                correlation_ids={"correlation_id": event_id},
                performed_by=PERFORMED_BY,
                created_at=now,
            )
        )
    return out


def _ready_scan(aws: Any, server: Any, token: Any) -> dict[str, Any]:
    """Scan only through a READY target: a missing one lists no tools, which is no pass."""
    if not server.gateway_target_id:
        return {"error": "target-missing"}
    status, _ = aws.target_status(server.gateway_target_id)
    if status != "READY":
        return {"error": f"target-{status.lower() or 'missing'}"}
    return _scan(aws, server, token)


def resync(
    server: Any, *, repo: Any, service: Any, aws: Any, token: Any, now: str
) -> dict[str, int]:
    from domain.tools_registry import ToolCaller

    report = _ready_scan(aws, server, token)
    events = quarantine_events(
        server, repo.tools_of(server.server_id), report.get("tools") or [], now=now
    )
    with repo.emitting(events):
        result = service.resync(
            server.server_id,
            report,
            caller=ToolCaller(user_id=PERFORMED_BY, permissions=SYSTEM_PERMISSIONS),
        )
    return {
        "added": len(result.added),
        "quarantined": len(result.quarantined),
        "retired": len(result.retired),
    }


def probe(server: Any, *, repo: Any, aws: Any, token: Any) -> Any:
    """Probe one server and set its health from the consecutive failure count.

    Writes the server only on a change.
    """
    from domain.health import UNHEALTHY_CONSECUTIVE_PROBES
    from domain.models import Health

    ok = "error" not in _scan(aws, server, token)
    failures = 0 if ok else server.consecutive_probe_failures + 1
    if ok:
        health = Health.HEALTHY
    elif failures >= UNHEALTHY_CONSECUTIVE_PROBES:
        health = Health.UNHEALTHY
    else:
        health = Health.DEGRADED
    if health is server.health and failures == server.consecutive_probe_failures:
        return server
    changed = server.model_copy(update={"health": health, "consecutive_probe_failures": failures})
    repo.put_server(changed)
    return changed


def retry_teardown(server: Any, *, service: Any, aws_for: Any) -> bool:
    """A retired server's unfinished teardown, retried (deletes are idempotent)."""
    try:
        aws_for(server.tenant_id).teardown(
            service.teardown_steps(server), provider_kind=service.provider_kind(server)
        )
    except Exception as exc:  # noqa: BLE001 — the next cycle retries
        logger.info(
            "server teardown still pending",
            extra={"server_id": server.server_id, "error": type(exc).__name__},
        )
        return False
    service.mark_teardown_pending(server.server_id, pending=False)
    return True


def run_cycle(
    *, servers: list[Any], service_for: Any, repo_for: Any, aws_for: Any, token: Any, now: str
) -> dict[str, int]:
    """One pass over every server; one server's failure never stops the pass."""
    counts = {"servers": 0, "validated": 0, "unhealthy": 0}
    for server in servers:
        status = server.status.value
        if status == "retired":
            if getattr(server, "teardown_pending", False):
                retry_teardown(server, service=service_for(server.tenant_id), aws_for=aws_for)
            continue
        counts["servers"] += 1
        tenant = server.tenant_id
        try:
            if status == "validating":
                if validate(
                    server, service=service_for(tenant), aws=aws_for(tenant), token=token, now=now
                ) in (
                    "available",
                    "failed-validation",
                    "failed",
                    "expired",
                ):
                    counts["validated"] += 1
                continue
            if status == "available" and server.gateway_target_name:
                server = probe(server, repo=repo_for(tenant), aws=aws_for(tenant), token=token)
            if server.health.value == "unhealthy":
                counts["unhealthy"] += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "server cycle step failed",
                extra={"server_id": server.server_id, "error": type(exc).__name__},
            )
    return counts


def handle_one(
    event: dict[str, Any], *, repo_for: Any, service_for: Any, aws_for: Any, token: Any, now: str
) -> dict[str, Any]:
    """An invoke from a route: ``{serverId, tenantId, mode}``."""
    tenant = str(event.get("tenantId") or "")
    repo = repo_for(tenant)
    server = repo.get_server(str(event.get("serverId") or ""))
    if server is None:
        return {"status": "missing"}
    if event.get("mode") == "resync":
        aws = aws_for(tenant)
        # The sync route's SynchronizeGatewayTargets leaves the target
        # SYNCHRONIZING; scan once it is READY again (a bounded wait).
        if server.gateway_target_id:
            with contextlib.suppress(Exception):
                aws.wait_ready(server.gateway_target_id)
        counts = resync(
            server, repo=repo, service=service_for(tenant), aws=aws, token=token, now=now
        )
        return {"status": "resynced", **counts}
    if server.status.value != "validating":
        return {"status": server.status.value}
    # The target is usually still being created when the route invokes us.
    aws = aws_for(tenant)
    if server.gateway_target_id:
        # A bounded wait, then validate() reads the status and decides.
        with contextlib.suppress(Exception):
            aws.wait_ready(server.gateway_target_id)
    return {"status": validate(server, service=service_for(tenant), aws=aws, token=token, now=now)}
