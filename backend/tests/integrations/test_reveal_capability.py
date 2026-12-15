"""The reveal capability is separate from read/resolve, and audited.

``reveal`` is the only path that hands out plaintext credentials, so the tests
here pin the properties that keep it from becoming a quiet exfiltration route:

* it has its OWN capability, which neither ``integrations:read`` nor
  ``integrations.credentials:resolve`` implies;
* it is a dedicated resource, never a query parameter (query strings are logged);
* ``resolve`` returns an ARN and never the secret value.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

from route_permissions import get_required_permission  # noqa: E402

from permissions import ACTIONS, RESOURCES, permission_granted  # noqa: E402

REVEAL = "integrations.credentials:reveal"
RESOLVE = "integrations.credentials:resolve"


class TestCapabilityRegistration:
    def test_credentials_subresource_registered(self):
        assert "integrations.credentials" in RESOURCES

    @pytest.mark.parametrize("action", ["resolve", "reveal"])
    def test_actions_registered(self, action):
        assert action in ACTIONS


class TestRouteGating:
    def test_reveal_route_requires_reveal_capability(self):
        assert get_required_permission("POST", "integrations/int-1/reveal") == REVEAL

    def test_resolve_by_id_requires_resolve_capability(self):
        assert get_required_permission("POST", "integrations/int-1/resolve") == RESOLVE

    def test_resolve_by_name_requires_resolve_capability(self):
        assert get_required_permission("POST", "integrations/resolve") == RESOLVE

    def test_no_permissionless_internal_routes_remain(self):
        """The old SigV4-only surface is gone — nothing there is open any more.

        ``integrations/internal/resolve`` still *matches* a pattern, because
        ``integrations/*/resolve`` treats ``internal`` as an integration id. That is
        harmless: it demands ``integrations.credentials:resolve`` and then 404s at
        the handler because no integration is named ``internal``. What matters is
        that none of these paths resolves to ``None`` (permission-less) any more.
        """
        for path in (
            "integrations/internal/credentials",
            "integrations/internal/resolve",
            "integrations/internal/record-access",
        ):
            assert get_required_permission("POST", path) is not None

    def test_old_internal_credentials_path_is_unmapped(self):
        assert get_required_permission("POST", "integrations/internal/credentials") == "NOT_FOUND"
        assert get_required_permission("POST", "integrations/internal/record-access") == "NOT_FOUND"


class TestRevealIsNotImpliedByWeakerGrants:
    """The whole point of a separate capability."""

    def test_read_does_not_grant_reveal(self):
        assert permission_granted(["integrations:read"], REVEAL) is False

    def test_resolve_does_not_grant_reveal(self):
        assert permission_granted([RESOLVE], REVEAL) is False

    def test_list_does_not_grant_reveal(self):
        assert permission_granted(["integrations:list"], REVEAL) is False

    def test_reveal_does_not_grant_write_actions(self):
        assert permission_granted([REVEAL], "integrations:delete") is False

    def test_explicit_reveal_grant_works(self):
        assert permission_granted([REVEAL], REVEAL) is True

    def test_integrations_wildcard_holder_governs_reveal(self):
        """An ``integrations.*`` holder is meant to govern its sub-resources."""
        assert permission_granted(["integrations.credentials:*"], REVEAL) is True
