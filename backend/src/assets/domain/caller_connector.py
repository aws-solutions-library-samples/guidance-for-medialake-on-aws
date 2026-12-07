"""Which connector a signed service call comes from.

A connector Worker signs its calls with its own role (signed service identity, MR0). The
custom authorizer binds that role to its connector by the role's ``ConnectorId`` tag and
forwards it in the authorizer context as ``callerConnectorId``. A human (JWT) or API-key
caller never has one, and neither does a platform service: only a connector-bound role
can carry it, so it is the proof that "this call is connector X's Worker".

Routes that act for one connector (writing a live-source asset's media timeline,
registering a source location) compare it with the asset's / request's connector and
fail closed when it is absent.
"""

from __future__ import annotations

#: The authorizer-context key carrying the calling role's connector id.
CALLER_CONNECTOR_CLAIM = "callerConnectorId"


def caller_connector_id(ctx) -> str | None:
    """The connector the signed caller belongs to, or ``None`` (not a connector Worker)."""
    if getattr(ctx, "is_service", False) is not True:
        return None
    claims = getattr(ctx, "raw_claims", None)
    if not isinstance(claims, dict):
        return None
    value = claims.get(CALLER_CONNECTOR_CLAIM)
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def is_connector_worker_of(ctx, connector_id: str | None) -> bool:
    """Whether the caller is the Worker of ``connector_id``."""
    caller = caller_connector_id(ctx)
    return bool(connector_id) and caller == connector_id


#: The capability a live-source pipeline node acts with (the ``live-source-node``
#: service identity): the source and derived media timelines, the
#: renditions route and the attach of a derived asset's own store Source. Every route
#: it opens checks the request against the asset's connector with
#: :func:`live_source_node_connector`.
LIVE_SOURCES_WRITE = "assets.live-sources:write"

#: The authorizer-context key carrying the calling connector role's ``ConnectorType``
#: tag (forwarded like ``callerConnectorId``; ``""`` for a role without the tag).
CALLER_CONNECTOR_TYPE_CLAIM = "callerConnectorType"


def caller_connector_type(ctx) -> str | None:
    """The connector type of a connector Worker's signed call, or ``None``."""
    if caller_connector_id(ctx) is None:
        return None
    claims = getattr(ctx, "raw_claims", None)
    value = claims.get(CALLER_CONNECTOR_TYPE_CLAIM) if isinstance(claims, dict) else None
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def is_live_source_node(ctx) -> bool:
    """Whether the caller is a live-source node: a service holding
    :data:`LIVE_SOURCES_WRITE` that is not a connector Worker."""
    return (
        getattr(ctx, "is_service", False) is True
        and caller_connector_id(ctx) is None
        and ctx.has_permission(LIVE_SOURCES_WRITE)
    )


def live_source_node_connector(
    ctx, core: dict | None, connector_id: str | None, *, connector_type: str | None = None
) -> str | None:
    """The connector a live-source node acts for on ``core``'s asset, or ``None``.

    The node names the connector (``connector_id`` from the request); it may act only
    when that is the asset's own connector, the connector has not been deleted, and,
    when ``connector_type`` is given, the asset was registered by a connector of that
    type (the core's ``connector_type``). The role's tenant is the request's, and the
    core was read in it, so the binding never leaves the tenant.
    """
    if not is_live_source_node(ctx) or core is None or not connector_id:
        return None
    if connector_id != core.get("connector_id"):
        return None
    if core.get("connector_deleted_id") == connector_id:
        return None
    if connector_type is not None and core.get("connector_type") != connector_type:
        return None
    return connector_id
