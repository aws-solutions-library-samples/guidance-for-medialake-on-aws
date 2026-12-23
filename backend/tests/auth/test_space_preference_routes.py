"""The four Space preference routes resolve to "any signed-in user" like the other /me routes."""

import sys
from pathlib import Path

_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

import pytest  # noqa: E402
from route_permissions import (  # noqa: E402
    ROUTE_PERMISSIONS,
    get_required_permission,
    is_self_profile_route,
)

_ROWS = [
    ("GET", "me/spaces/*/prefs"),
    ("GET", "me/spaces/*/prefs/*"),
    ("PUT", "me/spaces/*/prefs/*"),
    ("DELETE", "me/spaces/*/prefs/*"),
]


@pytest.mark.parametrize(("method", "pattern"), _ROWS)
def test_each_row_needs_no_permission(method, pattern):
    assert ROUTE_PERMISSIONS[(method, pattern)] is None


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "me/spaces/agents/prefs"),
        ("GET", "me/spaces/shell/prefs/last-space"),
        ("PUT", "me/spaces/agents/prefs/tab.1:x"),
        ("DELETE", "me/spaces/agents-two/prefs/k"),
    ],
)
def test_a_concrete_path_resolves_to_any_signed_in_user(method, path):
    assert get_required_permission(method, path) is None
    assert is_self_profile_route(method, path)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "me/spaces/agents/prefs"),
        ("PUT", "me/spaces/agents/prefs"),
        ("PATCH", "me/spaces/agents/prefs/k"),
        ("POST", "me/spaces/agents/prefs/k"),
        ("GET", "me/spaces"),
        ("GET", "me/spaces/agents"),
        ("GET", "me/spaces/agents/prefs/k/extra"),
    ],
)
def test_nothing_else_under_me_spaces_is_open(method, path):
    assert get_required_permission(method, path) == "NOT_FOUND"
