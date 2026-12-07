"""System-set ``metadata_grants`` defaults.

Pins the seeded defaults from ``shared_utilities.system_permission_sets``:

* ``tenant-administrators`` ⇒ all three metadata actions on ``["*"]`` (all
  scopes, within its own tenant — enforced by the matcher's tenant binding);
* ``system-editor`` ⇒ write + promote + rollback on ``["*"]``;
* ``system-viewer`` ⇒ none.

Also asserts every seeded grant is author-valid against the shared validator, so
a seed can never carry an un-authorable grant.
"""

from __future__ import annotations

from shared_utilities.metadata_grants import validate_metadata_grants
from shared_utilities.system_permission_sets import (
    SYSTEM_EDITOR_ID,
    SYSTEM_VIEWER_ID,
    TENANT_ADMINISTRATORS_ID,
    build_system_permission_sets,
)

_ALL_ACTIONS = ["write", "promote", "rollback"]


def _sets(is_default: bool) -> dict:
    return build_system_permission_sets(is_default=is_default)


class TestSystemSetDefaults:
    def test_viewer_has_no_metadata_grants(self) -> None:
        for is_default in (True, False):
            assert _sets(is_default)[SYSTEM_VIEWER_ID]["metadata_grants"] == []

    def test_editor_write_promote_rollback_on_wildcard(self) -> None:
        for is_default in (True, False):
            grants = _sets(is_default)[SYSTEM_EDITOR_ID]["metadata_grants"]
            assert grants == [{"actions": _ALL_ACTIONS, "namespaces": ["*"]}]

    def test_editor_holds_the_edge_capabilities_its_grants_name(self) -> None:
        """The edge gate for promote and rollback must open for the actions the grants give."""
        for is_default in (True, False):
            permissions = _sets(is_default)[SYSTEM_EDITOR_ID]["permissions"]
            assert permissions.get("assets.metadata:promote") is True
            assert permissions.get("assets.metadata:rollback") is True

    def test_viewer_cannot_publish_metadata(self) -> None:
        for is_default in (True, False):
            permissions = _sets(is_default)[SYSTEM_VIEWER_ID]["permissions"]
            assert "assets.metadata:promote" not in permissions
            assert "assets.metadata:rollback" not in permissions

    def test_admin_all_actions_on_wildcard(self) -> None:
        for is_default in (True, False):
            grants = _sets(is_default)[TENANT_ADMINISTRATORS_ID]["metadata_grants"]
            assert grants == [{"actions": _ALL_ACTIONS, "namespaces": ["*"]}]

    def test_admin_shape_identical_across_tenants(self) -> None:
        # Tenant scoping is enforced by the matcher (strict tenant binding), not
        # by the grant contents — so the shape is identical default vs. non-default.
        assert (
            _sets(True)[TENANT_ADMINISTRATORS_ID]["metadata_grants"]
            == _sets(False)[TENANT_ADMINISTRATORS_ID]["metadata_grants"]
        )

    def test_every_seeded_grant_is_author_valid(self) -> None:
        for is_default in (True, False):
            for definition in _sets(is_default).values():
                validate_metadata_grants(definition.get("metadata_grants", []))
