"""The tenant settings a node obeys, read through the Tenants API.

``GET /tenants/{tenantId}/settings`` (permission ``tenants.settings:read``, in the
``pipeline-node`` ceiling). Wire contract C2: the answer always carries
``pipelines: {maxItemsPerStateChange, maxNotificationRecipients}``.

Phase 3 adds four guards to the same section (``shareLinksEnabled``, ``maxShareLinkHours``,
``maxGenerationsPerRun``, ``maxVisionItemsPerStep``), read by :func:`read_pipeline_guards`.
A guard key that is absent gets its documented default (:data:`GUARD_DEFAULTS`); one that is
present with the wrong type fails the step.

A failed read fails the step. There is no fallback default: a node that cannot learn the
limit must not guess one. Nothing is cached, because a node runs once per step.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from medialake_node_core.errors import NodeContractError, NodePermanentError
from medialake_node_core.service_errors import error_for_response
from medialake_node_core.service_urls import ServicePaths, service_url

__all__ = [
    "GUARD_DEFAULTS",
    "PipelineGuards",
    "PipelineLimits",
    "item_cap",
    "read_pipeline_guards",
    "read_pipeline_limits",
    "read_tenant_settings",
]

_SERVICE = "Tenants Service"


@dataclass(frozen=True)
class PipelineLimits:
    """The tenant's ``pipelines`` limits (wire contract C2)."""

    max_items_per_state_change: int
    max_notification_recipients: int


@dataclass(frozen=True)
class PipelineGuards:
    """The tenant's phase 3 ``pipelines`` guards: the share link switch and three caps."""

    share_links_enabled: bool
    max_share_link_hours: int
    max_generations_per_run: int
    max_vision_items_per_step: int


#: The documented default of each guard, used when the key is absent from ``pipelines``.
GUARD_DEFAULTS: dict[str, bool | int] = {
    "shareLinksEnabled": False,
    "maxShareLinkHours": 168,
    "maxGenerationsPerRun": 5,
    "maxVisionItemsPerStep": 100,
}


def read_tenant_settings(http: Any, tenant_id: str) -> dict[str, Any]:
    """``GET /tenants/{tenant_id}/settings``: the ``data`` object.

    Raises:
        NodePermanentError: ``http`` or ``tenant_id`` is missing.
        ServiceCallError: a non-2xx answer (see :mod:`medialake_node_core.service_errors`).
        NodeContractError: the answer is not a JSON object.
    """
    if http is None:
        raise NodePermanentError("Reading tenant settings needs ctx.http; none is configured.")
    if not tenant_id:
        raise NodePermanentError("Reading tenant settings needs a tenant id.")
    url = service_url(ServicePaths.TENANTS, f"/{quote(tenant_id, safe='')}/settings")
    response = http.get(url)
    status = int(getattr(response, "status_code", 0) or 0)
    if not 200 <= status < 300:
        raise error_for_response(response, service=_SERVICE, action="reading tenant settings")
    payload = response.json()
    data = payload.get("data", payload) if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise NodeContractError("Tenants Service answered tenant settings that are not an object.")
    return data


def read_pipeline_limits(http: Any, tenant_id: str) -> PipelineLimits:
    """The tenant's two pipeline limits; any failure to read or parse them fails the step.

    Raises:
        ServiceCallError: the read was refused or failed.
        NodeContractError: ``pipelines`` or a limit is missing, not an integer, or below 1.
    """
    section = read_tenant_settings(http, tenant_id).get("pipelines")
    if not isinstance(section, dict):
        raise NodeContractError("Tenant settings carry no 'pipelines' section.")
    values: dict[str, int] = {}
    for name in ("maxItemsPerStateChange", "maxNotificationRecipients"):
        value = section.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise NodeContractError(
                f"Tenant setting pipelines.{name} must be an integer of at least 1; got {value!r}."
            )
        values[name] = value
    return PipelineLimits(
        max_items_per_state_change=values["maxItemsPerStateChange"],
        max_notification_recipients=values["maxNotificationRecipients"],
    )


def read_pipeline_guards(http: Any, tenant_id: str) -> PipelineGuards:
    """The tenant's four phase 3 guards; an absent key gets its default from
    :data:`GUARD_DEFAULTS`.

    Raises:
        ServiceCallError: the read was refused or failed.
        NodeContractError: ``pipelines`` is missing, the switch is present and not a boolean,
            or a cap is present and not an integer of at least 1.
    """
    section = read_tenant_settings(http, tenant_id).get("pipelines")
    if not isinstance(section, dict):
        raise NodeContractError("Tenant settings carry no 'pipelines' section.")
    values = {name: section.get(name, default) for name, default in GUARD_DEFAULTS.items()}
    if not isinstance(values["shareLinksEnabled"], bool):
        raise NodeContractError(
            "Tenant setting pipelines.shareLinksEnabled must be true or false; "
            f"got {values['shareLinksEnabled']!r}."
        )
    for name in ("maxShareLinkHours", "maxGenerationsPerRun", "maxVisionItemsPerStep"):
        value = values[name]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise NodeContractError(
                f"Tenant setting pipelines.{name} must be an integer of at least 1; got {value!r}."
            )
    return PipelineGuards(
        share_links_enabled=bool(values["shareLinksEnabled"]),
        max_share_link_hours=int(values["maxShareLinkHours"]),
        max_generations_per_run=int(values["maxGenerationsPerRun"]),
        max_vision_items_per_step=int(values["maxVisionItemsPerStep"]),
    )


def item_cap(own: Any, limit: int) -> int:
    """The most items one step may change: the node's own ``max_items``, never above ``limit``.

    ``own`` empty (``None`` or ``""``) means the tenant limit. A node setting can only lower
    the tenant limit, never raise it.

    Raises:
        NodePermanentError: ``own`` is not a whole number of at least 1.
    """
    if own in (None, ""):
        return limit
    try:
        value = int(own)
    except (TypeError, ValueError):
        raise NodePermanentError("max_items must be a whole number.") from None
    if value < 1:
        raise NodePermanentError("max_items must be at least 1.")
    return min(value, limit)
