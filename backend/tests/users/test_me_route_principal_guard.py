"""The /me guard in the Users Lambda: who may call the /me routes.

The ``get_context`` tool reaches ``GET /me/assistant-context`` through the AgentCore
Gateway, as the gateway client (a service principal) acting for the run's user. That
one route must answer it; every other /me route stays for signed-in people only.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import handler  # noqa: E402  (conftest puts users/api on sys.path)
import pytest

from shared_utilities.exceptions import ForbiddenError


def _ctx(**over):
    base = {"principal_type": "user", "user_id": "sub-1", "acting_service": ""}
    base.update(over)
    return SimpleNamespace(**base)


def _run(path: str, ctx) -> bool:
    app = SimpleNamespace(current_event=SimpleNamespace(path=path))
    called = []
    with patch("shared_utilities.get_current_context", return_value=ctx):
        handler._require_user_principal(app, lambda a: called.append(a) or "ok")
    return bool(called)


GATEWAY = {"principal_type": "service", "user_id": "sub-1", "acting_service": "gateway-client"}


def test_a_signed_in_user_reaches_every_me_route():
    assert _run("/me/assistant-context", _ctx())
    assert _run("/me/account", _ctx())


def test_the_gateway_acting_for_its_user_reaches_assistant_context():
    assert _run("/me/assistant-context", _ctx(**GATEWAY))


@pytest.mark.parametrize("path", ["/me", "/me/account", "/me/tenants", "/me/active-tenant"])
def test_the_gateway_is_refused_on_the_other_me_routes(path):
    with pytest.raises(ForbiddenError):
        _run(path, _ctx(**GATEWAY))


def test_a_service_that_is_not_the_gateway_is_refused():
    with pytest.raises(ForbiddenError):
        _run("/me/assistant-context", _ctx(principal_type="service", acting_service=""))


def test_the_gateway_with_no_user_is_refused():
    with pytest.raises(ForbiddenError):
        _run("/me/assistant-context", _ctx(**{**GATEWAY, "user_id": ""}))


def test_an_api_key_is_refused():
    with pytest.raises(ForbiddenError):
        _run("/me/assistant-context", _ctx(principal_type="api_key"))


def test_the_users_admin_routes_are_not_guarded():
    assert _run("/users", _ctx(principal_type="service", user_id=""))
