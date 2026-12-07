"""Shared wiring for the Collections API routes.

One place to build the service, the event publisher, and the ``Caller``
authorization context from the request context, so routes stay thin.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger
from domain.services import Caller, CollectionsService
from infra.repositories import CollectionsRepository

from shared_utilities import get_current_context

logger = Logger(child=True)

TABLE_NAME = os.environ.get("COLLECTIONS_TABLE_NAME", "")

#: JWT claim carrying team roles as ``teamId:role`` pairs, when present.
_TEAM_ROLES_CLAIM = "custom:team_roles"


class EventBridgePublisher:
    """Publishes domain events to the service's EventBridge bus.

    Import of ``publish_event`` is lazy so unit tests can construct the service
    without the shared utility's AWS wiring.
    """

    def publish(self, event: Any) -> None:
        from shared_utilities import publish_event

        publish_event(event)


class EventBridgeRealtimePublisher:
    """Pushes live updates onto the platform's generalized realtime transport.

    Emits the shared ``RealtimePublishRequested`` envelope, which the
    notifications domain's single fanout consumer delivers to subscribed
    WebSocket connections — no per-domain Lambda or EventBridge rule needed.
    """

    def publish_realtime(
        self,
        *,
        tenant_id: str,
        channels: list[str],
        message_type: str,
        payload: dict[str, Any],
        coalesce_key: str | None = None,
    ) -> None:
        from shared_utilities import EventSources
        from shared_utilities.events import publish_realtime

        publish_realtime(
            source=EventSources.COLLECTIONS,
            tenant_id=tenant_id,
            channels=channels,
            message_type=message_type,
            payload=payload,
            coalesce_key=coalesce_key,
        )


def build_caller() -> Caller:
    """Build the authorization context for the current request.

    ``team_roles`` maps team id → role. It is sourced from a
    ``custom:team_roles`` claim (``"team-1:admin,team-2:member"``); when only
    plain group membership is available, every team defaults to ``member`` —
    which grants read/write but deliberately **not** delete or share.
    """
    ctx = get_current_context()
    team_roles: dict[str, str] = {}

    raw_roles = ""
    claims = getattr(ctx, "raw_claims", None) or {}
    if isinstance(claims, dict):
        raw_roles = str(claims.get(_TEAM_ROLES_CLAIM) or "")

    if raw_roles:
        for pair in raw_roles.split(","):
            if ":" in pair:
                team_id, _, role = pair.partition(":")
                if team_id.strip():
                    team_roles[team_id.strip()] = role.strip().lower() or "member"
    for team_id in getattr(ctx, "teams", None) or []:
        team_roles.setdefault(str(team_id), "member")

    return Caller(
        ctx.user_id,
        is_tenant_admin=bool(getattr(ctx, "is_admin", False)),
        team_roles=team_roles,
    )


def build_service(tenant_id: str | None = None) -> CollectionsService:
    """Construct a tenant-scoped service with its repository, publishers and searcher."""
    resolved_tenant = tenant_id or get_current_context().tenant_id
    repository = CollectionsRepository(TABLE_NAME, resolved_tenant)
    return CollectionsService(
        repository,
        EventBridgePublisher(),
        EventBridgeRealtimePublisher(),
        searcher=build_collection_searcher(),
    )


def build_collection_searcher() -> Any | None:
    """A ``(body, cursor) -> (documents, next_cursor)`` reader over the collections index.

    ``None`` when no search backend is configured, which makes the service fall back to
    the store scan. That is the degradation route, not a normal mode: the scan cannot sort
    or paginate the whole result set.
    """
    endpoint = os.environ.get("OPENSEARCH_ENDPOINT", "")
    if not endpoint:
        logger.warning("OPENSEARCH_ENDPOINT not set — collections listing falls back to scan")
        return None

    try:
        from domain.collection_search import search_collections
        from opensearch_client import get_client
    except ImportError:
        logger.warning("Search client unavailable — collections listing falls back to scan")
        return None

    index = os.environ.get("OPENSEARCH_COLLECTION_INDEX", "collections-0001")

    def searcher(body: dict[str, Any], cursor: str | None):
        # get_client() takes NO arguments — it reads OPENSEARCH_ENDPOINT itself. Passing
        # the endpoint raised TypeError on every call in three other Lambdas.
        return search_collections(get_client(), index, body, cursor=cursor)

    return searcher


def tenant_id() -> str:
    """The current request's tenant."""
    return get_current_context().tenant_id


def build_rule_matcher() -> Any | None:
    """A ``(tenant_id, rule) -> set[asset_id]`` matcher, or ``None``.

    Rule preview and manual evaluation must agree with the scheduled evaluator,
    so this delegates to the **same** query builder and search executor the
    worker uses (``collections.rule_matching``) rather than re-deriving the
    OpenSearch translation here — two implementations of "what does this rule
    match" would drift, and the preview is precisely the feature that must not
    lie about what evaluation will do.

    Returns ``None`` when no search backend is configured, so callers can report
    "not evaluated" instead of presenting an empty result as a real answer.
    """
    endpoint = os.environ.get("OPENSEARCH_ENDPOINT", "")
    if not endpoint:
        logger.warning("OPENSEARCH_ENDPOINT not set — rule matching unavailable")
        return None

    try:
        from domain.rule_matching import matching_asset_ids
        from opensearch_client import get_client
    except ImportError:
        logger.warning("Search client unavailable — rule matching disabled")
        return None

    def matcher(tenant: str, rule: Any) -> set[str]:
        # get_client() takes NO arguments: it reads OPENSEARCH_ENDPOINT from the
        # environment itself. Passing the endpoint raised TypeError on every call.
        client = get_client()
        # fail_on_truncation: evaluate_now reconciles from this, and a capped set
        # would delete every match beyond the cap.
        return matching_asset_ids(client, tenant, rule, fail_on_truncation=True)

    return matcher
