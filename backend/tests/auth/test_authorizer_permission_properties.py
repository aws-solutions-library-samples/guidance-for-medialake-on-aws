"""Property-based tests for Custom Authorizer permission evaluation.

Custom Authorizer permission evaluation
— Grants access iff required permission is satisfied by exact match, action
wildcard, resource hierarchy wildcard, or global wildcard. Otherwise denies.

"""

from __future__ import annotations

import os
import sys
import types
from unittest.mock import MagicMock

from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Ensure the custom_authorizer directory is first in sys.path so that bare
# imports (handler, permissions, models, etc.) resolve to the correct modules.
# ---------------------------------------------------------------------------
_CUSTOM_AUTH_DIR = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "src", "auth", "custom_authorizer")
)
if _CUSTOM_AUTH_DIR in sys.path:
    sys.path.remove(_CUSTOM_AUTH_DIR)
sys.path.insert(0, _CUSTOM_AUTH_DIR)

from permissions import ACTIONS, RESOURCES, matches_resource, parse_permission

# ---------------------------------------------------------------------------
# Import the function under test from the custom authorizer handler.
# handler.py has heavy AWS SDK imports so we stub them out first.
# ---------------------------------------------------------------------------

_STUBS = [
    "aws_lambda_powertools",
    "aws_lambda_powertools.utilities",
    "aws_lambda_powertools.utilities.typing",
    "avp_client",
    "models",
    "policy_generator",
    "route_permissions",
    "strategies",
    "strategies.api_key_strategy",
    "strategies.base",
    "strategies.iam_strategy",
    "strategies.jwt_strategy",
]

_saved: dict[str, types.ModuleType | None] = {}
for _mod_name in _STUBS:
    _saved[_mod_name] = sys.modules.get(_mod_name)
    stub = types.ModuleType(_mod_name)
    stub.__dict__.setdefault("__getattr__", lambda name: MagicMock())
    sys.modules[_mod_name] = stub

try:
    # Force a fresh import of the handler module from custom_authorizer
    if "handler" in sys.modules:
        del sys.modules["handler"]
    import handler as _authorizer_handler

    _evaluate_permission = _authorizer_handler._evaluate_permission
finally:
    # Restore original module state
    for _mod_name, _original in _saved.items():
        if _original is None:
            sys.modules.pop(_mod_name, None)
        else:
            sys.modules[_mod_name] = _original


# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Pick from the real resource registry (excluding "*" for targeted tests)
_concrete_resources = sorted(r for r in RESOURCES if r != "*" and ".*" not in r)
_concrete_actions = sorted(a for a in ACTIONS if a != "*")

resource_strategy = st.sampled_from(_concrete_resources)
action_strategy = st.sampled_from(_concrete_actions)

# A permission string built from known resources and actions
permission_strategy = st.builds(lambda r, a: f"{r}:{a}", resource_strategy, action_strategy)

# A set of permission strings (the user's permissions)
permission_set_strategy = st.frozensets(permission_strategy, min_size=0, max_size=15)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestExactMatch:
    """If the required permission is literally in the user's set, access is granted."""

    @settings(max_examples=100, deadline=None)
    @given(
        required=permission_strategy,
        extras=permission_set_strategy,
    )
    def test_exact_match_grants_access(self, required: str, extras: frozenset[str]):
        """When required permission is in user_permissions, _evaluate_permission returns True."""
        user_permissions = set(extras) | {required}
        assert _evaluate_permission(user_permissions, required) is True


class TestAdminWildcard:
    """A tenant ``*:*`` grants any **non-platform** required scope, but the
    platform carve-out denies every ``platform.*`` scope to a bare
    ``*:*`` — platform authority requires an explicit platform grant.

    This encodes the two-plane separation. It replaces the pre-carve-out
    assumption ("``*:*`` … access is always granted"), which was a landmine:
    the strategy samples the ``platform``/``platform.tenants``/``platform.members``
    resources, and the (correct) matcher denies them for a bare ``*:*``.

    Covers: the platform carve-out
    """

    @staticmethod
    def _is_platform(required: str) -> bool:
        """Whether *required* names a platform-plane resource."""
        resource = required.split(":", 1)[0]
        return resource == "platform" or resource.startswith("platform.")

    @settings(max_examples=100, deadline=None)
    @given(required=permission_strategy)
    def test_admin_wildcard_grants_any(self, required: str):
        """``*:*`` grants any non-platform scope; the carve-out denies platform scopes."""
        user_permissions = {"*:*"}
        if self._is_platform(required):
            # Platform carve-out: a tenant wildcard never reaches platform authority.
            assert _evaluate_permission(user_permissions, required) is False
        else:
            assert _evaluate_permission(user_permissions, required) is True

    @settings(max_examples=100, deadline=None)
    @given(required=permission_strategy)
    def test_explicit_platform_grant_permits_platform_scope(self, required: str):
        """An explicit ``platform.*:*`` (alongside ``*:*``) permits platform scopes."""
        user_permissions = {"*:*", "platform.*:*"}
        # With the explicit platform grant every sampled scope is satisfied:
        # non-platform via ``*:*``, platform via ``platform.*``.
        assert _evaluate_permission(user_permissions, required) is True


class TestActionWildcard:
    """If ``{resource}:*`` is in the user's permissions, any action on that
    exact resource is granted.

    """

    @settings(max_examples=100, deadline=None)
    @given(
        resource=resource_strategy,
        action=action_strategy,
    )
    def test_action_wildcard_grants_any_action_on_resource(self, resource: str, action: str):
        """``{resource}:*`` grants ``{resource}:{any_action}``."""
        user_permissions = {f"{resource}:*"}
        required = f"{resource}:{action}"
        assert _evaluate_permission(user_permissions, required) is True


class TestHierarchyWildcard:
    """If ``{resource}.*:*`` is in the user's permissions, any action on that
    resource and its sub-resources is granted.

    """

    @settings(max_examples=100, deadline=None)
    @given(action=action_strategy)
    def test_hierarchy_wildcard_grants_sub_resource(self, action: str):
        """``teams.*:*`` grants ``teams.members:{any_action}``."""
        user_permissions = {"teams.*:*"}
        required = f"teams.members:{action}"
        assert _evaluate_permission(user_permissions, required) is True

    @settings(max_examples=100, deadline=None)
    @given(action=action_strategy)
    def test_hierarchy_wildcard_grants_parent_resource(self, action: str):
        """``teams.*:*`` also grants ``teams:{any_action}``."""
        user_permissions = {"teams.*:*"}
        required = f"teams:{action}"
        assert _evaluate_permission(user_permissions, required) is True


class TestNoMatch:
    """If none of the wildcard or exact-match rules apply, access is denied."""

    @settings(max_examples=100, deadline=None)
    @given(
        resource=resource_strategy,
        action=action_strategy,
    )
    def test_empty_permissions_denies(self, resource: str, action: str):
        """An empty permission set denies any required permission."""
        required = f"{resource}:{action}"
        assert _evaluate_permission(set(), required) is False

    @settings(max_examples=100, deadline=None)
    @given(
        required_resource=resource_strategy,
        required_action=action_strategy,
        other_resource=resource_strategy,
        other_action=action_strategy,
    )
    def test_unrelated_permission_denies(
        self,
        required_resource: str,
        required_action: str,
        other_resource: str,
        other_action: str,
    ):
        """A permission on a different resource+action does not grant access
        (unless it happens to match via wildcard rules)."""
        required = f"{required_resource}:{required_action}"
        other = f"{other_resource}:{other_action}"

        # Skip if the other permission would actually satisfy the requirement
        # through exact match, action wildcard, or hierarchy wildcard
        if other == required:
            return
        other_res, other_act = parse_permission(other)
        req_res, req_act = parse_permission(required)

        # Skip if action wildcard would match
        if other_res == req_res and other_act == "*":
            return
        # Skip if hierarchy wildcard would match
        if matches_resource(other_res, req_res) and other_act in (req_act, "*"):
            return

        user_permissions = {other}
        assert _evaluate_permission(user_permissions, required) is False
