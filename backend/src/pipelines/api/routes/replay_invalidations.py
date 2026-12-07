"""Soft replay invalidation — admin API.

POST /pipelines/replay-invalidations — revoke replay eligibility by scope
GET  /pipelines/replay-invalidations — list the immutable audit records

Invalidation is **soft**: S3 manifests and pointer rows are never
deleted; matching Step Replay Pointers get ``invalidated=true`` (+ actor
/ reason / timestamp) and every act writes an **immutable** audit
record first. Subsequent middleware replay lookups
treat matches as misses; a later successful run with the same key writes
a fresh ``invalidated=false`` pointer, naturally superseding (self-clearing,
no permanent block).

Scopes: ``asset`` | ``node_type`` | ``pipeline`` | ``identity``.

Authorization: replay invalidation is a named admin
action. The edge authorizer gates the route on ``pipelines:update``; the
handler additionally requires the platform admin capability
(``platform.pipelines:manage`` family) — non-admins receive the standard
403, and every invalidation AND denied attempt emits an audit event on
the existing audit rails.

**This API is the only surface** — no invalidation UI ships;
see the OpenAPI descriptions below.

"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Literal

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.step_reuse import invalidate_replay
from pydantic import Field, model_validator

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.config_utils import get_env
from shared_utilities.events import publish_event
from shared_utilities.models import BaseRequest

logger = Logger(child=True)
tracer = Tracer()

# Explicit platform capability — a tenant ``*:*`` never satisfies these
# (platform carve-out); only the seeded platform admin qualifies (AR-P2-7).
_PLATFORM_REPLAY_SCOPES = (
    "platform.pipelines:manage",
    "platform.pipelines:*",
    "platform:*",
)

_repo = None


def _get_repository():
    """Per-container ReplayPointerRepository singleton (lazy boto3)."""
    global _repo  # noqa: PLW0603
    if _repo is None:
        from infra.replay_pointer_repository import ReplayPointerRepository

        table = os.environ.get("EXECUTIONS_TABLE_NAME") or os.environ.get("EXECUTIONS_TABLE", "")
        _repo = ReplayPointerRepository(table)
    return _repo


def _environment() -> str:
    """Environment segment of the replay-pointer keyspace (ENV#{env}).

    REQUIRED — no fallback: a silent "dev" default would file invalidation
    records from other environments into the dev partition.
    """
    return get_env("ENVIRONMENT", required=True)


def _is_platform_admin() -> bool:
    ctx = get_current_context()
    return ctx.has_any_permission(*_PLATFORM_REPLAY_SCOPES)


# ---------------------------------------------------------------------------
# Request / audit models
# ---------------------------------------------------------------------------


class CreateInvalidationRequest(BaseRequest):
    """Invalidation request — one scope per act."""

    scope: Literal["asset", "node_type", "pipeline", "identity"]
    asset_id: str | None = Field(default=None, max_length=256)
    node_type: str | None = Field(default=None, max_length=128)
    pipeline_id: str | None = Field(default=None, max_length=256)
    identity_hash: str | None = Field(default=None, max_length=256)
    reason: str = Field(..., min_length=1, max_length=1024)

    @model_validator(mode="after")
    def _scope_target_present(self) -> CreateInvalidationRequest:
        required = {
            "asset": self.asset_id,
            "node_type": self.node_type,
            "pipeline": self.pipeline_id,
            "identity": self.identity_hash,
        }[self.scope]
        if not required:
            msg = f"scope '{self.scope}' requires its matching id field"
            raise ValueError(msg)
        if self.scope == "identity" and not self.asset_id:
            # identity pointers live in the asset partition — need both.
            msg = "scope 'identity' additionally requires asset_id"
            raise ValueError(msg)
        return self


@dataclass
class ReplayInvalidationIssued:
    """Audit-rail event — one per invalidation act (or denied attempt)."""

    tenant_id: str
    scope: str
    target: str
    reason: str
    issued_by: str
    pointers_invalidated: int
    denied: bool = False
    source: str = field(default="media-lake.pipelines", init=False)
    detail_type: str = field(default="ReplayInvalidationIssued", init=False)


def _publish_audit_event(event: ReplayInvalidationIssued) -> None:
    try:
        publish_event(event)
    except Exception:
        logger.exception("Failed to publish replay-invalidation audit event")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


def register_replay_invalidation_routes(app: APIGatewayRestResolver) -> None:
    """Register the replay invalidation admin routes."""

    @app.post("/pipelines/replay-invalidations")
    @tracer.capture_method
    def create_replay_invalidation():
        """Softly invalidate matching replay pointers (platform admin only).

        The only invalidation surface — no UI ships for this.
        Writes an immutable audit record, then flips
        ``invalidated=true`` on matching pointers; history and manifests
        are never deleted.
        """
        ctx = get_current_context()
        body = parse_request_body(app, CreateInvalidationRequest)
        target = body.identity_hash or body.asset_id or body.node_type or body.pipeline_id or ""

        if not _is_platform_admin():
            # Denied attempts are audited too.
            _publish_audit_event(
                ReplayInvalidationIssued(
                    tenant_id=ctx.tenant_id,
                    scope=body.scope,
                    target=target,
                    reason=body.reason,
                    issued_by=ctx.user_id or "",
                    pointers_invalidated=0,
                    denied=True,
                )
            )
            logger.warning(
                "Replay invalidation denied — platform admin capability required",
                extra={"scope": body.scope, "target": target, "user_id": ctx.user_id},
            )
            return error_response(
                status_code=403,
                code="REPLAY_001_PLATFORM_ADMIN_REQUIRED",
                message="Replay invalidation requires the platform.pipelines capability",
            )

        record = invalidate_replay(
            identity_hash=body.identity_hash,
            asset_id=body.asset_id,
            node_type=body.node_type,
            pipeline_id=body.pipeline_id,
            invalidated_by=ctx.user_id or "",
            reason=body.reason,
        )
        # Preserve the caller's declared scope on the audit record (the
        # helper's inference is for defaulting only).
        record["scope"] = body.scope

        repo = _get_repository()
        environment = _environment()

        # 1. Immutable audit record FIRST — never mutated.
        audit_item = repo.put_invalidation_record(ctx.tenant_id, environment, record)

        # 2. Flip matching pointers (soft — rows/manifests untouched).
        count = repo.invalidate_matching_pointers(
            ctx.tenant_id,
            environment,
            identity_hash=body.identity_hash,
            asset_id=body.asset_id,
            node_type=body.node_type,
            pipeline_id=body.pipeline_id,
            invalidated_by=ctx.user_id or "",
            reason=body.reason,
            invalidated_at=record["invalidated_at"],
        )

        # 3. Audit event on the existing rails.
        _publish_audit_event(
            ReplayInvalidationIssued(
                tenant_id=ctx.tenant_id,
                scope=body.scope,
                target=target,
                reason=body.reason,
                issued_by=ctx.user_id or "",
                pointers_invalidated=count,
            )
        )
        logger.info(
            "Replay pointers invalidated",
            extra={"scope": body.scope, "target": target, "count": count},
        )
        return json_response(
            data={
                "scope": body.scope,
                "target": target,
                "pointers_invalidated": count,
                "issued_at": audit_item["issuedAt"],
                "issued_by": audit_item["issuedBy"],
            },
            status_code=201,
        )

    @app.get("/pipelines/replay-invalidations")
    @tracer.capture_method
    def list_replay_invalidations():
        """List the immutable invalidation audit records (platform admin only)."""
        ctx = get_current_context()
        if not _is_platform_admin():
            return error_response(
                status_code=403,
                code="REPLAY_001_PLATFORM_ADMIN_REQUIRED",
                message="Listing replay invalidations requires the platform.pipelines capability",
            )
        records = _get_repository().list_invalidation_records(ctx.tenant_id, _environment())
        items: list[dict[str, Any]] = [
            {
                "scope": r.get("scope"),
                "target": r.get("targetValue"),
                "reason": r.get("reason"),
                "issued_by": r.get("issuedBy"),
                "issued_at": r.get("issuedAt"),
                "asset_id": r.get("asset_id"),
                "node_type": r.get("node_type"),
                "pipeline_id": r.get("pipeline_id"),
                "identity_hash": r.get("identity_hash"),
            }
            for r in records
        ]
        return json_response(data={"items": items})
