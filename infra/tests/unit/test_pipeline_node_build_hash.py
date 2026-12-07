"""Unit tests for :func:`compute_pipeline_node_hash`.

Covers determinism, change detection, and cross-platform stability.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Make ``layers/build_config`` importable for these tests.
_REPO_ROOT = Path(__file__).resolve().parents[3]
_BUILD_CONFIG = _REPO_ROOT / "layers" / "build_config"
if str(_BUILD_CONFIG) not in sys.path:
    sys.path.insert(0, str(_BUILD_CONFIG))

import pytest  # noqa: E402
from hash_layers import compute_pipeline_node_hash  # noqa: E402


def _write(path: Path, content: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        path.write_text(content, encoding="utf-8")
    else:
        path.write_bytes(content)


class TestDeterminism:
    """Identical directory contents → identical hash."""

    def test_same_input_produces_same_hash(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        _write(src / "handler.py", "def handler(event, ctx): return {}\n")
        _write(src / "requirements.txt", "boto3==1.34.0\n")

        a = compute_pipeline_node_hash(src)
        b = compute_pipeline_node_hash(src)
        assert a == b
        assert len(a) == 12


class TestChangeDetection:
    """Adding or editing a file changes the hash; reordering does not."""

    def test_adding_file_changes_hash(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        _write(src / "handler.py", "x = 1\n")
        before = compute_pipeline_node_hash(src)

        _write(src / "helper.py", "y = 2\n")
        after = compute_pipeline_node_hash(src)

        assert before != after

    def test_editing_file_changes_hash(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        handler = src / "handler.py"
        _write(handler, "x = 1\n")
        before = compute_pipeline_node_hash(src)

        handler.write_text("x = 2\n", encoding="utf-8")
        after = compute_pipeline_node_hash(src)

        assert before != after

    def test_reordering_directory_entries_does_not_change_hash(self, tmp_path: Path) -> None:
        """Because we sort the rglob output, the on-disk creation order is irrelevant."""
        src_a = tmp_path / "a_first" / "src"
        _write(src_a / "a.py", "x = 1\n")
        _write(src_a / "b.py", "y = 2\n")

        src_b = tmp_path / "b_first" / "src"
        # Create files in the reverse order; sorted rglob keeps hashing stable.
        _write(src_b / "b.py", "y = 2\n")
        _write(src_b / "a.py", "x = 1\n")

        assert compute_pipeline_node_hash(src_a) == compute_pipeline_node_hash(src_b)


class TestCrossPlatformStability:
    """Nested subdirectories hash via POSIX-normalised paths."""

    def test_nested_directory_hash_stable(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        _write(src / "sub" / "deep" / "module.py", "def f(): return 1\n")
        _write(src / "handler.py", "import sub.deep.module\n")

        hash1 = compute_pipeline_node_hash(src)
        hash2 = compute_pipeline_node_hash(src)
        assert hash1 == hash2

    def test_missing_directory_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            compute_pipeline_node_hash(tmp_path / "does-not-exist")

    def test_binary_files_hashed(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        _write(src / "handler.py", "x = 1\n")
        _write(src / "bundle.zip", b"\x00\x01\x02\x03")
        hash_a = compute_pipeline_node_hash(src)

        (src / "bundle.zip").write_bytes(b"\x00\x01\x02\x04")
        hash_b = compute_pipeline_node_hash(src)
        assert hash_a != hash_b


class TestExtraPaths:
    """Shared sources baked into container images participate in the hash."""

    def test_no_extra_paths_matches_historical_hash(self, tmp_path: Path) -> None:
        """The single-path form must stay byte-identical so zip nodes keep
        their stored SSM hashes (no rebuild storm)."""
        src = tmp_path / "src"
        _write(src / "handler.py", "x = 1\n")
        assert compute_pipeline_node_hash(src) == compute_pipeline_node_hash(src, extra_paths=[])

    def test_extra_path_changes_hash(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        _write(src / "handler.py", "x = 1\n")
        middleware = tmp_path / "node_middleware"
        _write(middleware / "s3_helpers.py", "v = 1\n")

        base = compute_pipeline_node_hash(src)
        with_extra = compute_pipeline_node_hash(src, extra_paths=[middleware])
        assert base != with_extra

    def test_extra_path_edit_invalidates_hash(self, tmp_path: Path) -> None:
        """Regression: a middleware-only change must rebuild container nodes."""
        src = tmp_path / "src"
        _write(src / "handler.py", "x = 1\n")
        middleware = tmp_path / "node_middleware"
        helper = middleware / "s3_helpers.py"
        _write(helper, "v = 1\n")

        before = compute_pipeline_node_hash(src, extra_paths=[middleware])
        helper.write_text("v = 2\n", encoding="utf-8")
        after = compute_pipeline_node_hash(src, extra_paths=[middleware])
        assert before != after

    def test_missing_extra_path_raises(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        _write(src / "handler.py", "x = 1\n")
        with pytest.raises(FileNotFoundError):
            compute_pipeline_node_hash(src, extra_paths=[tmp_path / "missing"])
