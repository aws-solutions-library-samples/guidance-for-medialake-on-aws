"""Direct route→permission pins for the segment plane (timeline-metadata-model).

Why direct pins: unmapped routes resolve to the fail-closed NOT_FOUND sentinel
(403 for every caller), and the general completeness guardrail
(``test_route_table_covers_all_app_routes``) is RED on pre-existing gaps, so it
cannot be relied on to catch a new omission. Every new segment route is pinned
here by hand.

The namespace rides the BODY or query string — never the path — so each route
is a fixed-arity pattern the equal-segment-count matcher can hold exactly.

Also pins the DELETIONS: the old per-segment boundary edits, layer
versions/restore, the 5-part per-segment metadata family, and the schema
service's resolve-by-layer are gone WITH their table entries — a deleted route
must not stay mapped (that would silently re-authorize it if a handler ever
reappeared).

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

from route_permissions import get_required_permission  # noqa: E402

#: The fail-closed sentinel for unmapped routes.
_NOT_FOUND = get_required_permission("GET", "no/such/route/anywhere")


class TestSegmentPlaneRoutePermissions:
    """Every new segment plane route maps to its capability."""

    @pytest.mark.parametrize(
        "method,path,expected",
        [
            ("GET", "assets/a1/segments", "assets:read"),
            ("GET", "assets/a1/segments/versions", "assets:read"),
            ("GET", "assets/a1/segments/diff", "assets:read"),
            ("GET", "assets/a1/segments/compare", "assets:read"),
            ("POST", "assets/a1/segments", "assets:update"),
            ("POST", "assets/a1/segments/edit", "assets:update"),
            ("POST", "assets/a1/segments/commit", "assets:update"),
            # Alias moves — the curator capability, distinct from assets:update,
            # exactly as on the asset-whole plane.
            ("POST", "assets/a1/segments/promote", "assets.metadata:promote"),
            ("POST", "assets/a1/segments/reject", "assets.metadata:promote"),
            ("POST", "assets/a1/segments/revert", "assets.metadata:rollback"),
            ("POST", "assets/a1/segments/restore", "assets.metadata:rollback"),
            ("GET", "assets/a1/segments/pending", "assets:read"),
        ],
    )
    def test_route_resolves_to_expected_permission(
        self, method: str, path: str, expected: str
    ) -> None:
        assert get_required_permission(method, path) == expected

    def test_no_segment_plane_route_is_unmapped(self) -> None:
        """The actual failure mode: NOT_FOUND is a fail-closed 403 at the edge."""
        routes = [
            ("GET", "assets/a1/segments"),
            ("POST", "assets/a1/segments"),
            ("POST", "assets/a1/segments/edit"),
            ("POST", "assets/a1/segments/commit"),
            ("GET", "assets/a1/segments/versions"),
            ("GET", "assets/a1/segments/diff"),
            ("GET", "assets/a1/segments/compare"),
            ("POST", "assets/a1/segments/promote"),
            ("POST", "assets/a1/segments/reject"),
            ("POST", "assets/a1/segments/revert"),
            ("POST", "assets/a1/segments/restore"),
            ("GET", "assets/a1/segments/pending"),
        ]
        for method, path in routes:
            assert get_required_permission(method, path) != _NOT_FOUND, (
                f"{method} {path} is unmapped — fail-closed 403 at the edge"
            )


class TestDeletedRoutesAreUnmapped:
    """A deleted route's mapping goes with it — the table describes what exists."""

    @pytest.mark.parametrize(
        "method,path",
        [
            # The unranged rollback (live-source-read-efficiency): on a live lane it
            # erased every window written since; `restore {range}` replaces it.
            ("POST", "assets/a1/segments/rollback"),
            # Old per-segment boundary edits (rows are immutable now).
            ("PATCH", "assets/a1/segments/s1"),
            ("DELETE", "assets/a1/segments/s1"),
            # Old SEGLAYER version family.
            ("GET", "assets/a1/segments/layers/l1/versions"),
            ("POST", "assets/a1/segments/layers/l1/versions/2/restore"),
            # Old nested per-segment metadata family.
            ("GET", "assets/a1/segments/s1/metadata"),
            ("PATCH", "assets/a1/segments/s1/metadata"),
            ("GET", "assets/a1/segments/s1/metadata/ns/versions"),
            ("GET", "assets/a1/segments/s1/metadata/ns/diff"),
            ("POST", "assets/a1/segments/s1/metadata/ns/versions/1/promote"),
            ("POST", "assets/a1/segments/s1/metadata/ns/versions/1/rollback"),
            # (The deleted GET /schemas/segment-schemas/resolve-by-layer is NOT
            # asserted here: the generic typed-schema wildcard ("GET",
            # "schemas/*/*") legitimately matches its arity — that entry serves
            # GET /schemas/{typed}/{id} and must stay. The deleted route 404s
            # at the Lambda, whose literal entry was removed above.)
        ],
    )
    def test_deleted_route_is_unmapped(self, method: str, path: str) -> None:
        assert get_required_permission(method, path) == _NOT_FOUND, (
            f"{method} {path} was deleted but is still mapped"
        )
