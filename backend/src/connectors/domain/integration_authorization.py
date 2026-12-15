"""Which connectors must ask for a new sign-in, and when to stop asking.

An integration's OAuth authorization is lost (``IntegrationAuthorizationLost``) or
signed in again (``CredentialRotated`` with reason ``oauth_sign_in``). A connector
whose settings name that integration records the state on itself as
``authorization = {state, integration_id, at}`` so every surface that shows the
connector can show "reconnect". Pure functions: no AWS imports (domain-layer rule).

shortcut: one marker per connector (the latest lost integration). A connector that
names two integrations and loses both shows the later one until it is signed in
again, then the other is shown by its own next event. Upgrade to a map keyed by
integration id if that case turns up.
shortcut: ordering is by the event's ``occurred_at``; a "signed in again" that
arrives before an older "lost" is not undone. Upgrade to a per-integration
sequence number if events are seen out of order.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

__all__ = [
    "AuthorizationChange",
    "SOURCE",
    "STATE_LOST",
    "marker",
    "parse_event",
    "references_integration",
]

SOURCE = "media-lake.integrations"
STATE_LOST = "lost"
_LOST = "IntegrationAuthorizationLost"
_ROTATED = "CredentialRotated"
_SIGN_IN_REASON = "oauth_sign_in"


@dataclass(frozen=True)
class AuthorizationChange:
    tenant_id: str
    integration_id: str
    #: ``True``: the authorization was lost. ``False``: the user signed in again.
    lost: bool
    #: When it happened (ISO 8601, UTC); orders this change against the record's marker.
    at: str
    reason: str
    #: What the loss event carries for the notice an administrator reads. All optional:
    #: the sign-in event has none of them, and an old loss event may lack them.
    event_id: str = ""
    integration_name: str = ""
    provider: str = ""
    account_login: str = ""


def parse_event(event: Mapping[str, Any]) -> AuthorizationChange | None:
    """The change an EventBridge event announces, or ``None`` for any other event."""
    if event.get("source") != SOURCE:
        return None
    detail = event.get("detail")
    if not isinstance(detail, Mapping):
        return None
    tenant_id = detail.get("tenant_id")
    integration_id = detail.get("integration_id")
    at = detail.get("occurred_at") or detail.get("timestamp")
    if not (
        isinstance(tenant_id, str)
        and tenant_id
        and isinstance(integration_id, str)
        and integration_id
        and isinstance(at, str)
        and at
    ):
        return None
    at = _normalized(at)
    if at is None:
        return None
    kind = event.get("detail-type")
    if kind == _LOST:
        return AuthorizationChange(
            tenant_id,
            integration_id,
            True,
            at,
            str(detail.get("reason") or ""),
            event_id=_text(detail.get("event_id")),
            integration_name=_text(detail.get("integration_name")),
            provider=_text(detail.get("provider")),
            account_login=_text(detail.get("account_login")),
        )
    if kind == _ROTATED and detail.get("reason") == _SIGN_IN_REASON:
        return AuthorizationChange(tenant_id, integration_id, False, at, _SIGN_IN_REASON)
    return None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _normalized(moment: str) -> str | None:
    """One sortable UTC spelling, so ``<=`` between two events' times is a time order."""
    try:
        parsed = datetime.fromisoformat(moment)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def references_integration(config: Mapping[str, Any] | None, integration_id: str) -> bool:
    """Does a top-level setting hold ``integration_id`` (alone or in a list)?

    The worker has no connector declaration, so it cannot ask which settings are
    ``integration_reference`` parameters; an integration id is a generated unique
    value, so matching it by value cannot pick up an unrelated setting.
    """
    for value in (config or {}).values():
        values = value if isinstance(value, list) else [value]
        if any(isinstance(v, str) and v.strip() == integration_id for v in values):
            return True
    return False


def marker(change: AuthorizationChange) -> dict[str, str]:
    """The ``authorization`` attribute a lost connector carries (no secret, no reason text)."""
    return {"state": STATE_LOST, "integration_id": change.integration_id, "at": change.at}
