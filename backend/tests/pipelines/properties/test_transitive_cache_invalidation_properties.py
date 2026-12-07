"""Property-based tests for transitive cache invalidation.

Upstream hash change → all downstream hashes change automatically.

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.variable_resolver import compute_step_hash

version_hash_strategy = st.from_regex(r"[a-f0-9]{64}", fullmatch=True)
config_strategy = st.fixed_dictionaries(
    {
        "node_type": st.from_regex(r"[a-z-]{3,10}", fullmatch=True),
        "timeout": st.integers(min_value=1, max_value=3600),
    }
)


class TestTransitiveCacheInvalidation:
    """Transitive Cache Invalidation."""

    @settings(max_examples=100, deadline=None)
    @given(
        version_hash=version_hash_strategy,
        step_a_config=config_strategy,
        step_b_config=config_strategy,
        step_c_config=config_strategy,
    )
    def test_upstream_change_invalidates_downstream(
        self, version_hash, step_a_config, step_b_config, step_c_config
    ):
        """

        When step A's hash changes, step B (depends on A) and step C
        (depends on B) both get new hashes automatically.
        """
        # Original chain: A → B → C
        hash_a = compute_step_hash(version_hash, step_a_config)
        hash_b = compute_step_hash(version_hash, step_b_config, [hash_a])
        hash_c = compute_step_hash(version_hash, step_c_config, [hash_b])

        # Modify step A's config
        modified_a_config = dict(step_a_config)
        modified_a_config["timeout"] = step_a_config["timeout"] + 1

        # Recompute chain
        new_hash_a = compute_step_hash(version_hash, modified_a_config)
        new_hash_b = compute_step_hash(version_hash, step_b_config, [new_hash_a])
        new_hash_c = compute_step_hash(version_hash, step_c_config, [new_hash_b])

        # A changed → B changed → C changed
        assert new_hash_a != hash_a
        assert new_hash_b != hash_b
        assert new_hash_c != hash_c

    @settings(max_examples=100, deadline=None)
    @given(
        version_hash=version_hash_strategy,
        step_a_config=config_strategy,
        step_b_config=config_strategy,
    )
    def test_unchanged_upstream_preserves_downstream(
        self, version_hash, step_a_config, step_b_config
    ):
        """

        When upstream is unchanged, downstream hash stays the same.
        """
        hash_a = compute_step_hash(version_hash, step_a_config)
        hash_b = compute_step_hash(version_hash, step_b_config, [hash_a])

        # Recompute with same inputs
        hash_a_again = compute_step_hash(version_hash, step_a_config)
        hash_b_again = compute_step_hash(version_hash, step_b_config, [hash_a_again])

        assert hash_a == hash_a_again
        assert hash_b == hash_b_again
