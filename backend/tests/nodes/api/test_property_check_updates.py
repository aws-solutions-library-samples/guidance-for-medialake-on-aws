"""Property-based tests for check-updates endpoint.

Check-updates returns only outdated nodes — Response includes
only nodes where current_version != latest_version. Nodes already at the
latest version SHALL be omitted.

Breaking changes detection — has_breaking_changes is true iff
the major version component differs between current_version and latest_version.

"""

from __future__ import annotations

import json
from dataclasses import dataclass
from unittest.mock import MagicMock, patch

from domain.models import NodeDefinition
from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Semver version strategy: MAJOR.MINOR.PATCH
_major = st.integers(min_value=0, max_value=20)
_minor = st.integers(min_value=0, max_value=50)
_patch = st.integers(min_value=0, max_value=50)

_semver = st.builds(lambda ma, mi, pa: f"{ma}.{mi}.{pa}", _major, _minor, _patch)

# Node ID strategy: kebab-case
_node_id = st.from_regex(r"[a-z][a-z0-9-]{0,14}[a-z0-9]", fullmatch=True)


@dataclass
class CatalogEntry:
    """A node in the catalog with its latest version."""

    node_id: str
    latest_version: str


@dataclass
class RequestEntry:
    """A node_id + version pair in the check-updates request."""

    node_id: str
    version: str


# Strategy: a catalog entry (node_id + latest_version)
_catalog_entry = st.builds(CatalogEntry, node_id=_node_id, latest_version=_semver)

# Strategy: list of catalog entries with unique node_ids
_catalog = st.lists(
    _catalog_entry,
    min_size=1,
    max_size=10,
    unique_by=lambda e: e.node_id,
)


def _build_request_entries(catalog: list[CatalogEntry], data):
    """Build request entries: some matching latest, some outdated, some unknown."""
    entries = []
    for cat_entry in catalog:
        # Randomly choose: use latest version (up-to-date) or a different version (outdated)
        use_latest = data.draw(st.booleans())
        if use_latest:
            entries.append(
                RequestEntry(node_id=cat_entry.node_id, version=cat_entry.latest_version)
            )
        else:
            # Draw a different version
            different_version = data.draw(
                _semver.filter(lambda v, lv=cat_entry.latest_version: v != lv)
            )
            entries.append(RequestEntry(node_id=cat_entry.node_id, version=different_version))

    # Optionally add some unknown node_ids
    num_unknown = data.draw(st.integers(min_value=0, max_value=3))
    known_ids = {e.node_id for e in catalog}
    for _ in range(num_unknown):
        unknown_id = data.draw(_node_id.filter(lambda nid: nid not in known_ids))
        entries.append(RequestEntry(node_id=unknown_id, version="1.0.0"))
        known_ids.add(unknown_id)

    return entries


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_node_definition(node_id: str, latest_version: str) -> NodeDefinition:
    """Create a minimal NodeDefinition with the given latest_version."""
    return NodeDefinition(
        node_id=node_id,
        category="media_processing",
        title=f"Node {node_id}",
        latest_version=latest_version,
    )


def _parse_major(version: str) -> int | None:
    """Mirror of the route's _parse_major for independent verification."""
    if not version:
        return None
    try:
        return int(version.split(".")[0])
    except (ValueError, IndexError):
        return None


def _call_check_updates(catalog: dict[str, NodeDefinition], request_entries: list[RequestEntry]):
    """Call the check_updates route with mocked repo and request body."""
    import api.routes.check_updates as route_mod

    mock_repo = MagicMock()

    def mock_get_node(node_id: str):
        return catalog.get(node_id)

    mock_repo.get_node = MagicMock(side_effect=mock_get_node)

    # Build the request body
    request_body = MagicMock()
    request_body.nodes = [{"node_id": e.node_id, "version": e.version} for e in request_entries]

    with (
        patch.object(route_mod, "_repo", mock_repo),
        patch.object(route_mod, "parse_request_body", return_value=request_body),
    ):
        response = route_mod.check_updates()

    body = json.loads(response.body)
    # json_response wraps lists as {"data": {"items": [...]}}
    items = body["data"]["items"]
    return items


# ---------------------------------------------------------------------------
# Check-updates returns only outdated nodes
# ---------------------------------------------------------------------------


class TestCheckUpdatesReturnsOnlyOutdated:
    """For any set of node_id/version pairs submitted to
    check-updates, the response SHALL include only nodes where
    current_version != latest_version. Nodes already at the latest
    version SHALL be omitted.

    """

    @settings(max_examples=50, deadline=None)
    @given(catalog=_catalog, data=st.data())
    def test_only_outdated_nodes_in_response(self, catalog: list[CatalogEntry], data):
        """

        Response includes only nodes where current_version != latest_version.
        """
        request_entries = _build_request_entries(catalog, data)

        # Build catalog lookup
        catalog_dict = {
            e.node_id: _make_node_definition(e.node_id, e.latest_version) for e in catalog
        }

        items = _call_check_updates(catalog_dict, request_entries)

        # Compute expected outdated set
        expected_outdated_ids = set()
        for req in request_entries:
            if req.node_id in catalog_dict:
                node_def = catalog_dict[req.node_id]
                if node_def.latest_version != req.version:
                    expected_outdated_ids.add(req.node_id)

        actual_ids = {item["nodeId"] for item in items}

        # Property: response contains exactly the outdated nodes (not unknown, not up-to-date)
        assert actual_ids == expected_outdated_ids, (
            f"Expected outdated: {expected_outdated_ids}, got: {actual_ids}"
        )

    @settings(max_examples=50, deadline=None)
    @given(catalog=_catalog)
    def test_up_to_date_nodes_excluded(self, catalog: list[CatalogEntry]):
        """

        When all requested nodes are at their latest version, the response
        is empty.
        """
        # All entries use the latest version
        request_entries = [
            RequestEntry(node_id=e.node_id, version=e.latest_version) for e in catalog
        ]

        catalog_dict = {
            e.node_id: _make_node_definition(e.node_id, e.latest_version) for e in catalog
        }

        items = _call_check_updates(catalog_dict, request_entries)

        assert len(items) == 0, (
            f"Expected empty response for up-to-date nodes, got {len(items)} items"
        )


# ---------------------------------------------------------------------------
# Breaking changes detection
# ---------------------------------------------------------------------------


class TestBreakingChangesDetection:
    """For any two semver versions, has_breaking_changes SHALL
    be true if and only if the major version component differs between
    current_version and latest_version.

    """

    @settings(max_examples=50, deadline=None)
    @given(
        node_id=_node_id,
        current_major=_major,
        current_minor=_minor,
        current_patch=_patch,
        latest_major=_major,
        latest_minor=_minor,
        latest_patch=_patch,
    )
    def test_breaking_changes_iff_major_differs(
        self,
        node_id: str,
        current_major: int,
        current_minor: int,
        current_patch: int,
        latest_major: int,
        latest_minor: int,
        latest_patch: int,
    ):
        """

        has_breaking_changes is true iff major version differs.
        """
        current_version = f"{current_major}.{current_minor}.{current_patch}"
        latest_version = f"{latest_major}.{latest_minor}.{latest_patch}"

        # Skip if versions are the same (not outdated, won't appear in response)
        if current_version == latest_version:
            return

        catalog_dict = {
            node_id: _make_node_definition(node_id, latest_version),
        }
        request_entries = [RequestEntry(node_id=node_id, version=current_version)]

        items = _call_check_updates(catalog_dict, request_entries)

        assert len(items) == 1, f"Expected 1 outdated node, got {len(items)}"

        item = items[0]
        expected_breaking = current_major != latest_major

        assert item["hasBreakingChanges"] == expected_breaking, (
            f"current={current_version}, latest={latest_version}: "
            f"expected hasBreakingChanges={expected_breaking}, "
            f"got {item['hasBreakingChanges']}"
        )

    @settings(max_examples=50, deadline=None)
    @given(
        node_id=_node_id,
        major=_major,
        minor_a=_minor,
        patch_a=_patch,
        minor_b=_minor,
        patch_b=_patch,
    )
    def test_same_major_no_breaking_changes(
        self,
        node_id: str,
        major: int,
        minor_a: int,
        patch_a: int,
        minor_b: int,
        patch_b: int,
    ):
        """

        When major versions are the same but minor/patch differ,
        has_breaking_changes is always false.
        """
        current_version = f"{major}.{minor_a}.{patch_a}"
        latest_version = f"{major}.{minor_b}.{patch_b}"

        if current_version == latest_version:
            return

        catalog_dict = {
            node_id: _make_node_definition(node_id, latest_version),
        }
        request_entries = [RequestEntry(node_id=node_id, version=current_version)]

        items = _call_check_updates(catalog_dict, request_entries)

        assert len(items) == 1, f"Expected 1 outdated node, got {len(items)}"
        assert items[0]["hasBreakingChanges"] is False, (
            f"Same major ({major}): expected hasBreakingChanges=False, "
            f"got {items[0]['hasBreakingChanges']}"
        )
