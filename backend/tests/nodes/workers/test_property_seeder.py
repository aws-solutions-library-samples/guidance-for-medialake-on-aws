"""Property-based tests for catalog seeder idempotency.

Seeder idempotency — Running seed_catalog twice with same
manifests produces identical DynamoDB state.

For any set of valid node-manifest.json files, running seed_catalog() twice
SHALL produce identical DynamoDB state — the same NodeVersion records and
NodeDefinition latest pointers.

"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.models import (
    ExecutionPattern,
    NodeCategory,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Strategy: generate a valid kebab-case node_id
_node_id = st.from_regex(r"[a-z][a-z0-9-]{1,12}[a-z0-9]", fullmatch=True)

# Strategy: generate a valid semver version
_semver = st.tuples(
    st.integers(min_value=0, max_value=9),
    st.integers(min_value=0, max_value=9),
    st.integers(min_value=0, max_value=9),
).map(lambda t: f"{t[0]}.{t[1]}.{t[2]}")

_category = st.sampled_from(list(NodeCategory))
_execution_pattern = st.sampled_from(list(ExecutionPattern))


# Strategy: generate a valid NodeVersionDefinition as a dict (for JSON manifest)
_manifest_data = st.fixed_dictionaries(
    {
        "node_id": _node_id,
        "version": _semver,
        "runtime": st.just("python3.13"),
        "category": _category.map(lambda c: c.value),
        "title": st.text(
            min_size=1, max_size=30, alphabet=st.characters(whitelist_categories=("L", "N", "Zs"))
        ),
        "description": st.text(
            min_size=0, max_size=50, alphabet=st.characters(whitelist_categories=("L", "N", "Zs"))
        ),
        "icon": st.just("icon-default"),
        "execution_pattern": _execution_pattern.map(lambda e: e.value),
        "max_retries": st.integers(min_value=0, max_value=5),
        "artifact_path": st.just("s3://bucket/path.zip"),
        "connections": st.just({"inputs": [], "outputs": []}),
        "parameters": st.just([]),
        "tags": st.lists(
            st.text(min_size=1, max_size=10, alphabet=st.characters(whitelist_categories=("L",))),
            max_size=3,
        ),
    }
)

# Strategy: generate 1-5 manifests
_manifests = st.lists(_manifest_data, min_size=1, max_size=5)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_manifests(tmp_path: Path, manifests: list[dict]) -> Path:
    """Write manifest dicts as node-manifest.json files in a temp dir."""
    for manifest in manifests:
        node_dir = tmp_path / manifest["node_id"] / manifest["version"]
        node_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = node_dir / "node-manifest.json"
        (node_dir / "release.json").write_text(
            json.dumps(
                {
                    "api_version": "medialake.release/v1",
                    "released_at": "2026-09-06",
                    "change_kind": "feature",
                    "notes": "test",
                }
            )
        )  # R2: every version dir carries a release record
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return tmp_path


def _capture_upsert_calls(mock_repo: MagicMock) -> dict:
    """Extract upsert call args from a mocked NodeRepository."""
    version_calls = [
        call.args[0] if call.args else call.kwargs.get("definition")
        for call in mock_repo.seed_version.call_args_list
    ]
    definition_calls = [
        call.args[0] if call.args else call.kwargs.get("definition")
        for call in mock_repo.upsert_definition.call_args_list
    ]
    return {
        "seed_version": version_calls,
        "upsert_definition": definition_calls,
        "seed_version_count": mock_repo.seed_version.call_count,
        "upsert_definition_count": mock_repo.upsert_definition.call_count,
    }


# ---------------------------------------------------------------------------
# Seeder idempotency
# ---------------------------------------------------------------------------


class TestSeederIdempotency:
    """Running seed_catalog() twice with the same manifests produces
    identical DynamoDB state — same upsert calls with same data.

    """

    @settings(max_examples=50, deadline=None)
    @given(manifests=_manifests)
    def test_seed_catalog_twice_produces_identical_upsert_calls(
        self, manifests: list[dict], tmp_path_factory
    ):
        """

        Given a set of valid node-manifest.json files, calling
        seed_catalog() twice with the same directory SHALL produce
        the same number of seed_version and upsert_definition calls,
        and the arguments to those calls SHALL be identical between runs.
        """
        # Create a unique temp dir for this hypothesis example
        tmp_dir = tmp_path_factory.mktemp("manifests")
        _write_manifests(tmp_dir, manifests)

        # Mock dependencies
        mock_repo_class = MagicMock()
        mock_search_class = MagicMock()

        # --- Run 1 ---
        mock_repo_1 = MagicMock()
        mock_repo_1.get_node.return_value = None  # treat all as new
        mock_search_1 = MagicMock()
        mock_repo_class.return_value = mock_repo_1
        mock_search_class.return_value = mock_search_1

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", mock_repo_class),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", mock_search_class),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            result_1 = seed_catalog(definitions_dir=str(tmp_dir))

        run1 = _capture_upsert_calls(mock_repo_1)

        # --- Run 2 ---
        mock_repo_2 = MagicMock()
        mock_repo_2.get_node.return_value = None  # same state
        mock_search_2 = MagicMock()
        mock_repo_class.return_value = mock_repo_2
        mock_search_class.return_value = mock_search_2

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", mock_repo_class),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", mock_search_class),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            result_2 = seed_catalog(definitions_dir=str(tmp_dir))

        run2 = _capture_upsert_calls(mock_repo_2)

        # Property: same number of upsert calls
        assert run1["seed_version_count"] == run2["seed_version_count"], (
            f"seed_version call count differs: {run1['seed_version_count']} vs {run2['seed_version_count']}"
        )
        assert run1["upsert_definition_count"] == run2["upsert_definition_count"], (
            f"upsert_definition call count differs: {run1['upsert_definition_count']} vs {run2['upsert_definition_count']}"
        )

        # Property: same seed_version arguments (by node_id + version)
        run1_versions = {(d.node_id, d.version) for d in run1["seed_version"]}
        run2_versions = {(d.node_id, d.version) for d in run2["seed_version"]}
        assert run1_versions == run2_versions, (
            f"seed_version node_id/version sets differ:\n"
            f"  run1: {run1_versions}\n  run2: {run2_versions}"
        )

        # Property: same upsert_definition arguments (by node_id)
        run1_defs = {d.node_id for d in run1["upsert_definition"]}
        run2_defs = {d.node_id for d in run2["upsert_definition"]}
        assert run1_defs == run2_defs, (
            f"upsert_definition node_id sets differ:\n  run1: {run1_defs}\n  run2: {run2_defs}"
        )

        # Property: same result counts
        assert result_1 == result_2, f"seed_catalog results differ: {result_1} vs {result_2}"
