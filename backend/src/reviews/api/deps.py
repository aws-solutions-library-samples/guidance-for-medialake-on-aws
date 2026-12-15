"""API-layer dependency wiring — adapters for the domain ports.

The domain (``domain/services.create_review`` + the ``*Port`` protocols) is pure
Python; this module supplies the AWS-backed adapters the route layer injects:
the DynamoDB repository, the EventBridge Scheduler adapter, the SFN callback
module, the event publisher, a clock, an id generator, and the cross-domain
asset gateway.

Everything is constructed lazily inside factories so import stays side-effect
free (cold-start safe — matches the audit/pipelines route pattern).
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger
from domain.access import AssetOwnerFacts
from domain.services import (
    Clock,
    CreateReviewPorts,
    IdGen,
)

from shared_utilities import new_prefixed_id, publish_event, validate_event_detail
from shared_utilities.request_context import RequestContext, get_request_context
from shared_utilities.time_utils import from_iso, to_iso, utc_iso, utc_now

logger = Logger(child=True)

REVIEWS_TABLE_ENV = "REVIEWS_TABLE_NAME"
# Cross-domain asset table. Optional: when unset the gateway treats
# assets as existing with no resolvable owner, so the service stays deployable
# and testable ahead of an explicit asset-table grant (documented port).
ASSET_TABLE_ENV = "ASSET_TABLE_NAME"


# ---------------------------------------------------------------------------
# Repository / infra singletons
# ---------------------------------------------------------------------------


def get_repository(tenant_id: str | None = None) -> Any:
    """Build a tenant-bound :class:`ReviewRepository` for the current request."""
    from infra.repositories import ReviewRepository

    ctx = get_request_context()
    return ReviewRepository(os.environ[REVIEWS_TABLE_ENV], tenant_id or ctx.tenant_id)


def get_scheduler() -> Any:
    from infra.scheduler import ReviewScheduler

    return ReviewScheduler()


# ---------------------------------------------------------------------------
# Clock / id generator
# ---------------------------------------------------------------------------


class _Clock(Clock):
    """Deterministic-in-tests wall clock (UTC ISO-8601)."""

    def now_iso(self) -> str:
        return utc_iso()

    def plus_hours_iso(self, hours: float) -> str:
        """A future instant in the canonical stored form.

        Deadlines feed GSI2 sort keys as strings; a default deadline with microseconds
        sorted before an explicit one in the same second (``.`` < ``Z``).
        """
        from datetime import timedelta

        from domain.models import canonical_utc

        return canonical_utc(to_iso(utc_now() + timedelta(hours=hours)))


class _IdGen(IdGen):
    def new_review_id(self) -> str:
        return new_prefixed_id("rev")


# ---------------------------------------------------------------------------
# Event publisher port
# ---------------------------------------------------------------------------


class EventPublisher:
    """``EventPort`` adapter — validates + publishes domain event dataclasses.

    ``publish_event`` injects the event envelope (tenant_id, correlation_id,
    performed_by) from the request context; ``validate_event_detail`` guards the
    detail shape before publish.
    """

    def publish(self, event: object) -> None:
        # ``validate_event_detail`` checks the event envelope fields on the
        # *detail dict* (event_id/tenant_id/correlation_id/timestamp/performed_by).
        # Those are injected by ``publish_event`` from the request context, so we
        # validate the composed detail — mirroring the dataclass field set plus
        # the context-derived envelope — rather than the raw dataclass.
        try:
            from dataclasses import asdict, is_dataclass

            detail = asdict(event) if is_dataclass(event) else {}
            ctx = get_request_context()
            detail.setdefault("event_id", "pending")
            detail.setdefault("timestamp", "pending")
            detail.setdefault("tenant_id", ctx.tenant_id)
            detail.setdefault("correlation_id", ctx.correlation_id)
            detail.setdefault("performed_by", ctx.user_id or ctx.principal_id)
            missing = validate_event_detail(detail)
            if missing:
                logger.warning("Event detail missing envelope fields", extra={"missing": missing})
        except Exception as exc:  # validation is advisory — never block the write path
            logger.warning("Event detail validation failed", extra={"error": str(exc)})
        publish_event(event)


# ---------------------------------------------------------------------------
# Cross-domain asset gateway
# ---------------------------------------------------------------------------


_GONE_ASSET_STATES = frozenset({"trashed", "purging", "deleted"})


class AssetGateway:
    """Resolves asset existence + owner facts inside the *claimed* tenant scope.

    Reads the asset core item (``PK = TENANT#{t}#ASSET#{id}``, ``SK = META#CORE``)
    from the assets table. Running inside the claimed tenant means a forged
    tenant resolves no assets and creation fails at validation.

    When ``ASSET_TABLE_NAME`` is unset (service deployed ahead of the grant) the
    gateway is permissive: assets are treated as existing with no owner, so
    self-review prevention simply does not fire. This is the documented port
    seam — a real asset-table grant flips it on with no code change.
    """

    def __init__(self, table_name: str | None = None, dynamodb_resource: Any = None) -> None:
        self._table_name = table_name if table_name is not None else os.environ.get(ASSET_TABLE_ENV)
        self._dynamodb = dynamodb_resource
        self._table = None

    @property
    def _enabled(self) -> bool:
        return bool(self._table_name)

    @property
    def table(self) -> Any:
        if self._table is None:
            import boto3

            if self._dynamodb is None:
                self._dynamodb = boto3.resource("dynamodb")
            self._table = self._dynamodb.Table(self._table_name)
        return self._table

    def _core(self, tenant_id: str, asset_id: str) -> dict[str, Any] | None:
        pk = f"TENANT#{tenant_id}#ASSET#{asset_id}"
        resp = self.table.get_item(Key={"PK": pk, "SK": "META#CORE"})
        return resp.get("Item")

    def asset_exists(self, tenant_id: str, asset_id: str) -> bool:
        if not self._enabled:
            return True
        core = self._core(tenant_id, asset_id)
        if core is None:
            return False
        # Same states the Assets service treats as gone (assets lifecycle: TRASHED,
        # PURGING). A trashed asset must not take a new review.
        if str(core.get("status") or "") in _GONE_ASSET_STATES:
            from domain.errors import AssetDeletedError

            raise AssetDeletedError(f"Asset {asset_id} is deleted")
        return True

    def owner_facts(self, tenant_id: str, asset_id: str) -> AssetOwnerFacts:
        if not self._enabled:
            return AssetOwnerFacts()
        core = self._core(tenant_id, asset_id) or {}
        return AssetOwnerFacts(
            assigned_owner=core.get("assigned_owner"),
            uploader=core.get("uploader") or core.get("created_by"),
            folder_owner=core.get("folder_owner"),
        )


# ---------------------------------------------------------------------------
# Duplicate-detection port (repository-backed)
# ---------------------------------------------------------------------------


class _DuplicatePort:
    def __init__(self, repo: Any) -> None:
        self._repo = repo

    def find_active_reviews_for_asset(self, tenant_id: str, asset_id: str, type_id: str):
        return self._repo.find_active_reviews_for_asset(tenant_id, asset_id, type_id)


def build_create_ports(
    repo: Any, *, asset_gateway: AssetGateway | None = None
) -> CreateReviewPorts:
    """Assemble the ``CreateReviewPorts`` bundle for ``create_review``."""
    return CreateReviewPorts(
        types=repo,
        queues=repo,
        assets=asset_gateway or AssetGateway(),
        duplicates=_DuplicatePort(repo),
        scheduler=get_scheduler(),
        repo=repo,
        events=EventPublisher(),
        clock=_Clock(),
        ids=_IdGen(),
    )


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def current_context() -> RequestContext:
    return get_request_context()


def clock() -> _Clock:
    return _Clock()


def parse_iso(value: str):
    return from_iso(value)
