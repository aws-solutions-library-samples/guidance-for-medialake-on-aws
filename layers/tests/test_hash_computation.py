"""Property tests for hash computation.

Tests Properties 4, 5, 6 from the design document.
"""

import sys
import tempfile
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).parent.parent / "build_config"))

from hash_layers import compute_layer_hash, should_rebuild_layer

# Strategy for file content
file_content_strategy = st.binary(min_size=1, max_size=1000)

# Strategy for hash strings (12 hex characters)
hash_strategy = st.text(
    min_size=12,
    max_size=12,
    alphabet="0123456789abcdef",
)


def create_test_layer(
    tmpdir: Path,
    layer_name: str,
    pyproject_content: bytes,
    lock_content: bytes,
) -> tuple[Path, Path]:
    """Create a test layer with specified content."""
    layer_dir = tmpdir / layer_name
    layer_dir.mkdir(parents=True, exist_ok=True)

    pyproject_path = layer_dir / "pyproject.toml"
    pyproject_path.write_bytes(pyproject_content)

    lock_path = tmpdir / "uv.lock"
    lock_path.write_bytes(lock_content)

    return layer_dir, lock_path


class TestHashComputationDeterminism:
    """Tests for Hash Computation Determinism."""

    # **Hash Computation Determinism**
    @settings(max_examples=100, deadline=500)
    @given(
        pyproject_content=file_content_strategy,
        lock_content=file_content_strategy,
    )
    def test_same_content_produces_same_hash(
        self,
        pyproject_content: bytes,
        lock_content: bytes,
    ):
        """Computing hash multiple times with same content produces same result."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)
            layer_dir, lock_path = create_test_layer(
                tmpdir, "test-layer", pyproject_content, lock_content
            )

            hash1 = compute_layer_hash(layer_dir, lock_path)
            hash2 = compute_layer_hash(layer_dir, lock_path)
            hash3 = compute_layer_hash(layer_dir, lock_path)

            assert hash1 == hash2 == hash3

    # **Hash Computation Determinism**
    @settings(max_examples=100)
    @given(
        pyproject_content1=file_content_strategy,
        pyproject_content2=file_content_strategy,
        lock_content=file_content_strategy,
    )
    def test_different_pyproject_produces_different_hash(
        self,
        pyproject_content1: bytes,
        pyproject_content2: bytes,
        lock_content: bytes,
    ):
        """Different pyproject.toml content produces different hash."""
        # Skip if contents happen to be the same
        if pyproject_content1 == pyproject_content2:
            return

        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)

            # Create first layer
            layer_dir1, lock_path = create_test_layer(
                tmpdir, "layer1", pyproject_content1, lock_content
            )
            hash1 = compute_layer_hash(layer_dir1, lock_path)

            # Create second layer with different pyproject
            layer_dir2 = tmpdir / "layer2"
            layer_dir2.mkdir()
            (layer_dir2 / "pyproject.toml").write_bytes(pyproject_content2)
            hash2 = compute_layer_hash(layer_dir2, lock_path)

            assert hash1 != hash2

    # **Hash Computation Determinism**
    @settings(max_examples=100)
    @given(
        pyproject_content=file_content_strategy,
        lock_content1=file_content_strategy,
        lock_content2=file_content_strategy,
    )
    def test_different_lock_produces_different_hash(
        self,
        pyproject_content: bytes,
        lock_content1: bytes,
        lock_content2: bytes,
    ):
        """Different uv.lock content produces different hash."""
        # Skip if contents happen to be the same
        if lock_content1 == lock_content2:
            return

        with tempfile.TemporaryDirectory() as tmpdir1, tempfile.TemporaryDirectory() as tmpdir2:
            tmpdir1 = Path(tmpdir1)
            tmpdir2 = Path(tmpdir2)

            layer_dir1, lock_path1 = create_test_layer(
                tmpdir1, "layer", pyproject_content, lock_content1
            )
            layer_dir2, lock_path2 = create_test_layer(
                tmpdir2, "layer", pyproject_content, lock_content2
            )

            hash1 = compute_layer_hash(layer_dir1, lock_path1)
            hash2 = compute_layer_hash(layer_dir2, lock_path2)

            assert hash1 != hash2

    def test_hash_is_12_characters(self):
        """Hash output is exactly 12 characters."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)
            layer_dir, lock_path = create_test_layer(
                tmpdir, "test-layer", b"test content", b"lock content"
            )

            hash_value = compute_layer_hash(layer_dir, lock_path)

            assert len(hash_value) == 12
            assert all(c in "0123456789abcdef" for c in hash_value)


class TestHashComparisonDeterminesRebuild:
    """Tests for Hash Comparison Determines Rebuild."""

    # **Hash Comparison Determines Rebuild**
    @settings(max_examples=100)
    @given(hash_value=hash_strategy)
    def test_same_hash_no_rebuild(self, hash_value: str):
        """Same hash means no rebuild needed."""
        assert should_rebuild_layer(hash_value, hash_value) is False

    # **Hash Comparison Determines Rebuild**
    @settings(max_examples=100)
    @given(
        computed_hash=hash_strategy,
        stored_hash=hash_strategy,
    )
    def test_different_hash_triggers_rebuild(
        self,
        computed_hash: str,
        stored_hash: str,
    ):
        """Different hash means rebuild needed."""
        if computed_hash == stored_hash:
            return

        assert should_rebuild_layer(computed_hash, stored_hash) is True

    # **Hash Comparison Determines Rebuild**
    @settings(max_examples=100)
    @given(computed_hash=hash_strategy)
    def test_no_stored_hash_triggers_rebuild(self, computed_hash: str):
        """No stored hash (first build) means rebuild needed."""
        assert should_rebuild_layer(computed_hash, None) is True

    # **Hash Comparison Determines Rebuild**
    @settings(max_examples=100)
    @given(
        computed_hash=hash_strategy,
        stored_hash=st.one_of(hash_strategy, st.none()),
    )
    def test_rebuild_decision_is_deterministic(
        self,
        computed_hash: str,
        stored_hash: str | None,
    ):
        """Rebuild decision is deterministic for same inputs."""
        result1 = should_rebuild_layer(computed_hash, stored_hash)
        result2 = should_rebuild_layer(computed_hash, stored_hash)
        result3 = should_rebuild_layer(computed_hash, stored_hash)

        assert result1 == result2 == result3
