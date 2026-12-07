"""The dedicated ``config.themes`` capability — grant shape and blast radius.

``GET /config/theme-runtime`` is read by every user's app shell on every page
load, so its capability is granted to every role. That makes it worth pinning
two properties explicitly:

1. holding it does NOT confer any ``config`` authority (theme administration
   must stay with the Admin wildcard set), and
2. every default role actually holds it — otherwise the route 403s at the edge
   for that role, which is the exact failure mode this endpoint was created to
   fix.
"""

from __future__ import annotations

from shared_utilities.permissions import (
    ACTIONS,
    RESOURCES,
    parse_permission,
    permission_granted,
)
from shared_utilities.system_permission_sets import (
    SYSTEM_EDITOR_ID,
    SYSTEM_VIEWER_ID,
    TENANT_ADMINISTRATORS_ID,
    build_system_permission_sets,
)

THEME_READ = "config.themes:read"


class TestCapabilityIsRegistered:
    def test_resource_and_action_are_in_the_catalog(self):
        resource, action = parse_permission(THEME_READ)
        assert resource == "config.themes"
        assert action == "read"
        assert resource in RESOURCES
        assert action in ACTIONS

    def test_it_is_a_dedicated_resource_not_plain_config(self):
        resource, _ = parse_permission(THEME_READ)
        assert resource != "config"


class TestBlastRadius:
    def test_holding_theme_read_confers_no_config_authority(self):
        """The whole point of the dedicated subresource."""
        held = [THEME_READ]
        assert permission_granted(held, THEME_READ) is True
        assert permission_granted(held, "config:read") is False
        assert permission_granted(held, "config:update") is False

    def test_admin_wildcard_covers_it(self):
        assert permission_granted(["*:*"], THEME_READ) is True


class TestEveryDefaultRoleHoldsIt:
    def test_viewer_and_editor_are_granted_it_explicitly(self):
        definitions = build_system_permission_sets(is_default=True)
        for set_id in (SYSTEM_VIEWER_ID, SYSTEM_EDITOR_ID):
            permissions = definitions[set_id]["permissions"]
            assert permissions.get(THEME_READ) is True, (
                f"{set_id} must hold {THEME_READ} — the app shell resolves a theme on "
                "every page load, so a role without it gets a 403 at the edge."
            )

    def test_viewer_and_editor_do_not_gain_config_authority(self):
        definitions = build_system_permission_sets(is_default=True)
        for set_id in (SYSTEM_VIEWER_ID, SYSTEM_EDITOR_ID):
            held = sorted(k for k, v in definitions[set_id]["permissions"].items() if v)
            assert permission_granted(held, THEME_READ) is True
            assert permission_granted(held, "config:read") is False
            assert permission_granted(held, "config:update") is False

    def test_admin_holds_it_via_wildcard_in_both_tenant_shapes(self):
        for is_default in (True, False):
            definitions = build_system_permission_sets(is_default=is_default)
            held = sorted(
                k for k, v in definitions[TENANT_ADMINISTRATORS_ID]["permissions"].items() if v
            )
            assert permission_granted(held, THEME_READ) is True
            # Admins DO get config authority — they administer themes.
            assert permission_granted(held, "config:update") is True
