"""GET /me/active-tenant route — lobby-vs-default contract.

Regression for the bug where the route fabricated ``activeTenant="default"`` on
absence of an ACTIVE_TENANT pointer, contradicting the token layer
(``pre_token_gen`` returns None / lobby, never "default"). The route must:
- return the explicit pointer when present;
- auto-bind a SOLE membership when there is no pointer (AC #2);
- otherwise return the lobby (empty tenantId) — NOT "default".
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

# conftest.py puts backend/src/users/api on sys.path, so the bare
# ``routes.me_tenants`` import resolves the way the handler sees it.
import routes.me_tenants as tenants_route  # noqa: E402


def _ctx(user_id="u-1"):
    c = MagicMock()
    c.user_id = user_id
    c.tenant_id = None
    c.email = "u-1@example.com"
    return c


def _invoke_get_active_tenant(repo: MagicMock):
    """Call the route fn with a mocked repository + context, return parsed body."""
    with (
        patch.object(tenants_route, "_repository", repo),
        patch.object(tenants_route, "get_current_context", return_value=_ctx()),
    ):
        response = tenants_route.get_active_tenant()
    # json_response returns a Powertools Response; body is a JSON string envelope.
    body = json.loads(response.body) if hasattr(response, "body") else response
    return body


def test_explicit_pointer_returned():
    repo = MagicMock()
    repo.get_active_tenant.return_value = {"tenant_id": "tnt_abc"}
    repo.get_tenant.return_value = {"name": "Acme"}
    repo.get_membership.return_value = {"role": "admin"}

    body = _invoke_get_active_tenant(repo)

    assert body["data"]["tenantId"] == "tnt_abc"
    assert body["data"]["name"] == "Acme"


def test_no_pointer_sole_membership_autobinds():
    # No ACTIVE_TENANT pointer, but exactly one membership → auto-bind it (AC #2).
    repo = MagicMock()
    repo.get_active_tenant.return_value = None
    repo.get_user_memberships.return_value = [{"tenant_id": "tnt_sole"}]
    repo.get_tenant.return_value = {"name": "Sole Org"}
    repo.get_membership.return_value = {"role": "viewer"}

    body = _invoke_get_active_tenant(repo)

    assert body["data"]["tenantId"] == "tnt_sole"


def test_no_pointer_no_membership_returns_lobby_not_default():
    # THE BUG: absence must NOT become "default". Zero memberships → lobby.
    repo = MagicMock()
    repo.get_active_tenant.return_value = None
    repo.get_user_memberships.return_value = []

    body = _invoke_get_active_tenant(repo)

    assert body["data"]["tenantId"] == ""
    assert body["data"]["tenantId"] != "default"


def test_no_pointer_multiple_memberships_returns_lobby():
    # 2+ memberships and no pointer → must NOT guess; lobby (matches token layer).
    repo = MagicMock()
    repo.get_active_tenant.return_value = None
    repo.get_user_memberships.return_value = [
        {"tenant_id": "tnt_a"},
        {"tenant_id": "tnt_b"},
    ]

    body = _invoke_get_active_tenant(repo)

    assert body["data"]["tenantId"] == ""
