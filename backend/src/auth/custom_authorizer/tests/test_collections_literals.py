"""Literal sub-paths under /collections must not be resolved as collection ids.

The authorizer derives a resource id from the path to point-read the resource's
access level. For a route like ``GET /collections/favorites`` the
segment after ``collections`` is a **literal**, not an id — so without declaring
it the authorizer reads the projection row of a collection named ``favorites``,
misses, and fail-closed DENYs a perfectly valid route.

``GET /collections/favorites``, behind the dashboard's favourites widget, was
denied this way. The assets spec carries the same declaration for the same
reason.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from collection_authz import COLLECTION_PATH_LITERALS, resolve_collection_access
from models import AuthStrategy, Principal, PrincipalType
from resource_attributes import _FETCH_SPECS, FetchStatus  # type: ignore[attr-defined]

_ROUTE_PERMISSIONS = Path(__file__).resolve().parents[1] / "route_permissions.py"


def _declared_literals() -> frozenset[str]:
    return COLLECTION_PATH_LITERALS


def _principal() -> Principal:
    return Principal(
        principalType=PrincipalType.USER,
        principalId="user-1",
        tenantId="tenant-1",
        authStrategy=AuthStrategy.JWT,
    )


class TestCollectionLiteralsAreDeclared:
    def test_favorites_is_a_literal(self):
        assert "favorites" in _declared_literals(), (
            "GET /collections/favorites would be denied: the resolver would try to "
            "read a collection whose id is 'favorites'"
        )

    @pytest.mark.parametrize(
        "literal", ["favorites", "shareable-principals", "by-item", "orphaned", "health"]
    )
    def test_a_literal_skips_the_read(self, literal, monkeypatch):
        """No table is configured here: a read attempt would deny, a skip does not."""
        monkeypatch.delenv("AUTHZ_PROJECTION_TABLE_NAME", raising=False)
        outcome = resolve_collection_access(_principal(), literal)
        assert outcome.status == FetchStatus.NO_FETCH

    def test_health_is_covered_universally_not_per_spec(self):
        """``health`` must come from the universal set, not be duplicated here."""
        from resource_attributes import _UNIVERSAL_COLLECTION_LITERALS

        assert "health" in _UNIVERSAL_COLLECTION_LITERALS
        assert "health" not in _declared_literals(), (
            "health is covered for every spec by the universal set; duplicating it "
            "per-spec is what the repo's own test forbids"
        )


class TestEveryLiteralRouteSegmentIsDeclared:
    """Derive the expected set from the route table so the two cannot drift."""

    def test_no_literal_route_segment_is_missing(self):
        text = _ROUTE_PERMISSIONS.read_text(encoding="utf-8")
        # Route keys look like ("GET", "collections/favorites").
        segments = {m.group(1) for m in re.finditer(r'"collections/([a-z][a-z0-9-]*)"', text)}
        # '*' entries are ids, not literals, and are not matched by the pattern.
        from resource_attributes import _UNIVERSAL_COLLECTION_LITERALS

        declared = set(_declared_literals()) | set(_UNIVERSAL_COLLECTION_LITERALS)
        missing = sorted(segments - declared)
        assert missing == [], (
            "these literal sub-paths are routed but not declared as literals, so "
            f"the authorizer will treat them as collection ids and deny them: {missing}"
        )

    def test_declared_literals_are_actually_routed(self):
        """A stale declaration is dead weight and misleading."""
        text = _ROUTE_PERMISSIONS.read_text(encoding="utf-8")
        for literal in _declared_literals():
            assert f'"collections/{literal}"' in text, (
                f"'{literal}' is declared a literal but no route uses it"
            )


@pytest.mark.parametrize("scope", ["assets", "asset"])
def test_every_literal_assets_route_segment_is_declared(scope):
    """Same trap under /assets: a literal second segment (``POST /assets/previews``,
    ``POST /assets/resolve``) must be declared, or the resolver point-reads
    ``ASSET#<literal>``, misses, and fail-closed denies the route. ``previews`` shipped
    without it and was denied on its first live call in a test deployment; nothing pinned this for
    assets before."""
    text = _ROUTE_PERMISSIONS.read_text(encoding="utf-8")
    segments = {m.group(1) for m in re.finditer(r'"assets/([a-z][a-z0-9-]*)(?:/[^"]*)?"\)', text)}
    from resource_attributes import _UNIVERSAL_COLLECTION_LITERALS

    declared = set(_FETCH_SPECS[scope].collection_literals) | set(_UNIVERSAL_COLLECTION_LITERALS)
    # Route-table entries no handler serves (only examples and doc comments mention
    # them); they would be denied, but there is nothing to reach. Listed so this test
    # catches the next real one; remove an entry when its stale route is deleted.
    stale = {"batch", "search"}
    assert "previews" in segments, "the pattern must see the route table"
    assert segments - stale <= declared, sorted(segments - stale - declared)
