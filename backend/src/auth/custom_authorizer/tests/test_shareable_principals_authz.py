"""The share picker must not require administrative directory authority.

``GET /collections/shareable-principals`` backs the share dialog's people/team
picker. The whole reason it exists is that ``GET /users`` and ``GET /teams`` are
gated on ``users:list`` / ``teams:list`` — tenant **administrative** capabilities —
while sharing a collection is gated on ``collections.grants:add``. Those are
unrelated, so a browser calling the directory routes directly leaves a legitimate
collection owner who is not a user administrator able to share and unable to see
anyone to share with.

These tests pin that intent, because the failure mode is silent: gating this route
on ``users:list`` would still work perfectly for an administrator (the only kind of
account a developer usually tests with) and 403 for everybody else.
"""

from __future__ import annotations

import re
from pathlib import Path

from route_permissions import ROUTE_PERMISSIONS

_API_STACK = Path(__file__).resolve().parents[4].parent / "infra" / "stacks" / "api_stack.py"

_ROUTE = ("GET", "collections/shareable-principals")


class TestPickerIsGatedOnSharing:
    def test_route_is_mapped(self):
        # An unmapped route fails closed, so the picker would 403 for everyone.
        assert _ROUTE in ROUTE_PERMISSIONS

    def test_gated_on_the_sharing_capability(self):
        assert ROUTE_PERMISSIONS[_ROUTE] == "collections.grants:add"

    def test_not_gated_on_directory_administration(self):
        """The regression this endpoint exists to prevent."""
        assert ROUTE_PERMISSIONS[_ROUTE] not in {
            "users:list",
            "users:read",
            "teams:list",
            "teams:read",
        }, (
            "gating the picker on a directory capability defeats its purpose: a "
            "collection owner who is not a user administrator could share but could "
            "not see anyone to share with"
        )

    def test_more_specific_than_the_collection_id_route(self):
        """A literal path must not be shadowed by the ``collections/*`` wildcard."""
        assert ("GET", "collections/*") in ROUTE_PERMISSIONS
        # Specificity is by segment literalness, so both entries must coexist; the
        # literal is only reachable because it is declared separately.
        assert ROUTE_PERMISSIONS[("GET", "collections/*")] != ROUTE_PERMISSIONS[_ROUTE]


class TestServiceRegistryCeiling:
    """The privileged read is the SERVICE's authority, and must stay minimal."""

    def _registry_block(self) -> str:
        text = _API_STACK.read_text(encoding="utf-8")
        start = text.index("def _seed_service_registry")
        return text[start : start + 8000]

    def test_collections_service_has_an_identity(self):
        assert '"collections-service"' in self._registry_block(), (
            "without a registry identity the service resolves to allowed_actions=[] "
            "and its own directory read is denied — the picker returns empty with no "
            "error visible to the caller"
        )

    def test_granted_list_capabilities(self):
        block = self._registry_block()
        entry = re.search(r'"collections-service":\s*\[(.*?)\]', block, re.S)
        assert entry is not None
        body = "\n".join(
            line for line in entry.group(1).splitlines() if not line.lstrip().startswith("#")
        )
        granted = {v.strip().strip('"') for v in body.split(",") if v.strip()}
        assert granted == {
            "users:list",
            "teams:list",
            # The caller's team role: GET /teams/{id}/admin-check, the one teams:read route.
            "teams:read",
            "search.saved-matches:write",
            # Types: the Schema block of a type, and the asset type of an added item and of a cover.
            "schemas:read",
            "assets:read",
            # An added entity item must exist: POST /entities/existence.
            "entities:read",
            # The tenant's collection settings (GET /tenants/{id}/settings), not the platform
            # tenant plane.
            "tenants.settings:read",
            # A type's pipeline action runs as the caller (X-On-Behalf-Of-User), so the
            # effective set is this ceiling intersected with the caller's.
            "pipelines:execute",
        }, (
            "the picker reads only the two list routes, the team role check, the rules register "
            "saved matches, types and covers read Schemas and Assets, added entities are "
            "checked, and the tenant settings are read; granting more "
            f"capabilities would hand this service more than it needs: {granted}"
        )
