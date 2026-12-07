"""Property-based tests for hash determinism.

Same inputs always produce same SHA256 hash.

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
        "node_type": st.from_regex(r"[a-z-]{3,15}", fullmatch=True),
        "timeout": st.integers(min_value=1, max_value=3600),
        "enabled": st.booleans(),
    }
)
dep_hash_strategy = st.lists(
    st.from_regex(r"[a-f0-9]{64}", fullmatch=True),
    min_size=0,
    max_size=5,
)


class TestHashDeterminism:
    """Hash Determinism."""

    @settings(max_examples=100, deadline=None)
    @given(
        version_hash=version_hash_strategy,
        config=config_strategy,
        dep_hashes=dep_hash_strategy,
    )
    def test_same_inputs_produce_same_hash(self, version_hash, config, dep_hashes):
        """

        Same inputs always produce the same SHA256 hash.
        """
        hash1 = compute_step_hash(version_hash, config, dep_hashes)
        hash2 = compute_step_hash(version_hash, config, dep_hashes)
        assert hash1 == hash2

    @settings(max_examples=100, deadline=None)
    @given(
        version_hash=version_hash_strategy,
        config=config_strategy,
        dep_hashes=dep_hash_strategy,
    )
    def test_hash_is_valid_sha256_hex(self, version_hash, config, dep_hashes):
        """

        Hash output is a valid 64-character hex string (SHA256).
        """
        result = compute_step_hash(version_hash, config, dep_hashes)
        assert len(result) == 64
        assert all(c in "0123456789abcdef" for c in result)

    @settings(max_examples=100, deadline=None)
    @given(
        version_hash=version_hash_strategy,
        config_a=config_strategy,
        config_b=config_strategy,
    )
    def test_different_configs_produce_different_hashes(self, version_hash, config_a, config_b):
        """

        Different step configs should (almost always) produce different hashes.
        """
        if config_a == config_b:
            return  # Skip identical configs

        hash_a = compute_step_hash(version_hash, config_a)
        hash_b = compute_step_hash(version_hash, config_b)
        assert hash_a != hash_b
