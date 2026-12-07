"""Property-based tests for domain layer hash computation and name utilities.

Tests Properties 3, 4, 5, 6, 7, 8 from the domain-layer-packaging design document.
"""

import sys
import tempfile
from pathlib import Path

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

# Shared settings profile for tests that use filesystem I/O (temp directories).
# The Hypothesis deadline is disabled rather than merely raised: each example
# creates a temp directory tree and hashes it, so per-example time tracks host
# load, not the code under test. Measured swing for the two determinism tests
# alone is 1.0s-11.3s for the same 100 examples, which puts the slow tail well
# past any fixed bound (500ms flaked in CI). These are correctness properties;
# layer build performance is not what they are asserting.
_FS_SETTINGS = dict(deadline=None)

sys.path.insert(0, str(Path(__file__).parent.parent / "build_config"))

from hash_layers import (  # noqa: E402
    compute_all_layer_hashes,
    compute_domain_layer_hash,
    compute_layer_hash,
    domain_name_from_layer,
    is_domain_layer,
)

# --- Strategies ---

file_content_strategy = st.binary(min_size=1, max_size=500)

# Strategy for Python file names (simple valid identifiers)
py_filename_strategy = st.from_regex(r"[a-z][a-z0-9_]{0,15}\.py", fullmatch=True)

# Strategy for non-empty strings that don't start with "domain-"
non_domain_name_strategy = st.text(min_size=1, max_size=30).filter(
    lambda s: not s.startswith("domain-")
)

# Strategy for valid domain names (non-empty, no "domain-" prefix, simple identifiers)
domain_name_strategy = st.from_regex(r"[a-z][a-z0-9_-]{0,15}", fullmatch=True)


# --- Helpers ---


def create_domain_layer_fixture(
    tmpdir: Path,
    layer_name: str,
    pyproject_content: bytes,
    lock_content: bytes,
    domain_files: dict[str, bytes] | None = None,
    infra_files: dict[str, bytes] | None = None,
) -> tuple[Path, Path, Path]:
    """Create a domain layer test fixture.

    Returns (layer_path, domain_source_path, lock_file_path).
    """
    # Layer directory with pyproject.toml
    layer_dir = tmpdir / f"domain-{layer_name}"
    layer_dir.mkdir(parents=True, exist_ok=True)
    (layer_dir / "pyproject.toml").write_bytes(pyproject_content)

    # Lock file
    lock_path = tmpdir / "uv.lock"
    lock_path.write_bytes(lock_content)

    # Domain source path
    domain_source = tmpdir / "backend" / "src" / layer_name
    domain_source.mkdir(parents=True, exist_ok=True)

    if domain_files:
        domain_dir = domain_source / "domain"
        domain_dir.mkdir(exist_ok=True)
        for fname, content in domain_files.items():
            (domain_dir / fname).write_bytes(content)

    if infra_files:
        infra_dir = domain_source / "infra"
        infra_dir.mkdir(exist_ok=True)
        for fname, content in infra_files.items():
            (infra_dir / fname).write_bytes(content)

    return layer_dir, domain_source, lock_path


# --- Hash Computation Determinism ---


class TestDomainHashDeterminism:
    """For any valid inputs, calling compute_domain_layer_hash()
    twice produces identical 12-character hex strings.

    """

    @settings(max_examples=50, **_FS_SETTINGS)
    @given(
        pyproject_content=file_content_strategy,
        lock_content=file_content_strategy,
        domain_file_content=file_content_strategy,
        infra_file_content=file_content_strategy,
    )
    def test_determinism_with_source_files(
        self,
        pyproject_content: bytes,
        lock_content: bytes,
        domain_file_content: bytes,
        infra_file_content: bytes,
    ):
        """Same inputs always produce the same hash."""
        with tempfile.TemporaryDirectory() as tmpdir:
            layer_dir, domain_source, lock_path = create_domain_layer_fixture(
                Path(tmpdir),
                "testdomain",
                pyproject_content,
                lock_content,
                domain_files={"models.py": domain_file_content},
                infra_files={"repositories.py": infra_file_content},
            )

            hash1 = compute_domain_layer_hash(layer_dir, domain_source, lock_path)
            hash2 = compute_domain_layer_hash(layer_dir, domain_source, lock_path)

            assert hash1 == hash2

    @settings(max_examples=50, **_FS_SETTINGS)
    @given(
        pyproject_content=file_content_strategy,
        lock_content=file_content_strategy,
    )
    def test_determinism_without_source_dirs(
        self,
        pyproject_content: bytes,
        lock_content: bytes,
    ):
        """Deterministic even when neither domain/ nor infra/ exist."""
        with tempfile.TemporaryDirectory() as tmpdir:
            layer_dir, domain_source, lock_path = create_domain_layer_fixture(
                Path(tmpdir),
                "testdomain",
                pyproject_content,
                lock_content,
            )

            hash1 = compute_domain_layer_hash(layer_dir, domain_source, lock_path)
            hash2 = compute_domain_layer_hash(layer_dir, domain_source, lock_path)

            assert hash1 == hash2


# --- Hash Sensitivity to Input Changes ---


class TestDomainHashSensitivity:
    """Modifying any single .py file, pyproject.toml, or uv.lock
    produces a different hash.

    """

    @settings(max_examples=50, **_FS_SETTINGS)
    @given(
        pyproject1=file_content_strategy,
        pyproject2=file_content_strategy,
        lock_content=file_content_strategy,
        domain_content=file_content_strategy,
    )
    def test_pyproject_change_changes_hash(
        self,
        pyproject1: bytes,
        pyproject2: bytes,
        lock_content: bytes,
        domain_content: bytes,
    ):
        """Changing pyproject.toml produces a different hash."""
        assume(pyproject1 != pyproject2)

        with tempfile.TemporaryDirectory() as t1, tempfile.TemporaryDirectory() as t2:
            ld1, ds1, lp1 = create_domain_layer_fixture(
                Path(t1),
                "test",
                pyproject1,
                lock_content,
                domain_files={"models.py": domain_content},
            )
            ld2, ds2, lp2 = create_domain_layer_fixture(
                Path(t2),
                "test",
                pyproject2,
                lock_content,
                domain_files={"models.py": domain_content},
            )

            h1 = compute_domain_layer_hash(ld1, ds1, lp1)
            h2 = compute_domain_layer_hash(ld2, ds2, lp2)
            assert h1 != h2

    @settings(max_examples=50, **_FS_SETTINGS)
    @given(
        pyproject=file_content_strategy,
        lock1=file_content_strategy,
        lock2=file_content_strategy,
        domain_content=file_content_strategy,
    )
    def test_lock_change_changes_hash(
        self,
        pyproject: bytes,
        lock1: bytes,
        lock2: bytes,
        domain_content: bytes,
    ):
        """Changing uv.lock produces a different hash."""
        assume(lock1 != lock2)

        with tempfile.TemporaryDirectory() as t1, tempfile.TemporaryDirectory() as t2:
            ld1, ds1, lp1 = create_domain_layer_fixture(
                Path(t1),
                "test",
                pyproject,
                lock1,
                domain_files={"models.py": domain_content},
            )
            ld2, ds2, lp2 = create_domain_layer_fixture(
                Path(t2),
                "test",
                pyproject,
                lock2,
                domain_files={"models.py": domain_content},
            )

            h1 = compute_domain_layer_hash(ld1, ds1, lp1)
            h2 = compute_domain_layer_hash(ld2, ds2, lp2)
            assert h1 != h2

    @settings(max_examples=50, **_FS_SETTINGS)
    @given(
        pyproject=file_content_strategy,
        lock_content=file_content_strategy,
        domain_content1=file_content_strategy,
        domain_content2=file_content_strategy,
    )
    def test_domain_py_change_changes_hash(
        self,
        pyproject: bytes,
        lock_content: bytes,
        domain_content1: bytes,
        domain_content2: bytes,
    ):
        """Changing a .py file in domain/ produces a different hash."""
        assume(domain_content1 != domain_content2)

        with tempfile.TemporaryDirectory() as t1, tempfile.TemporaryDirectory() as t2:
            ld1, ds1, lp1 = create_domain_layer_fixture(
                Path(t1),
                "test",
                pyproject,
                lock_content,
                domain_files={"models.py": domain_content1},
            )
            ld2, ds2, lp2 = create_domain_layer_fixture(
                Path(t2),
                "test",
                pyproject,
                lock_content,
                domain_files={"models.py": domain_content2},
            )

            h1 = compute_domain_layer_hash(ld1, ds1, lp1)
            h2 = compute_domain_layer_hash(ld2, ds2, lp2)
            assert h1 != h2

    @settings(max_examples=50, **_FS_SETTINGS)
    @given(
        pyproject=file_content_strategy,
        lock_content=file_content_strategy,
        infra_content1=file_content_strategy,
        infra_content2=file_content_strategy,
    )
    def test_infra_py_change_changes_hash(
        self,
        pyproject: bytes,
        lock_content: bytes,
        infra_content1: bytes,
        infra_content2: bytes,
    ):
        """Changing a .py file in infra/ produces a different hash."""
        assume(infra_content1 != infra_content2)

        with tempfile.TemporaryDirectory() as t1, tempfile.TemporaryDirectory() as t2:
            ld1, ds1, lp1 = create_domain_layer_fixture(
                Path(t1),
                "test",
                pyproject,
                lock_content,
                infra_files={"repositories.py": infra_content1},
            )
            ld2, ds2, lp2 = create_domain_layer_fixture(
                Path(t2),
                "test",
                pyproject,
                lock_content,
                infra_files={"repositories.py": infra_content2},
            )

            h1 = compute_domain_layer_hash(ld1, ds1, lp1)
            h2 = compute_domain_layer_hash(ld2, ds2, lp2)
            assert h1 != h2

    def test_renaming_file_changes_hash(self, tmp_path: Path):
        """Renaming a source file (without changing content) produces a different hash."""
        pyproject = b"[project]\nname = 'test'"
        lock = b"lock content"
        content = b"class Model: pass"

        # Setup with models.py
        ld1, ds1, lp1 = create_domain_layer_fixture(
            tmp_path / "a",
            "test",
            pyproject,
            lock,
            domain_files={"models.py": content},
        )
        h1 = compute_domain_layer_hash(ld1, ds1, lp1)

        # Setup with entities.py (same content, different name)
        ld2, ds2, lp2 = create_domain_layer_fixture(
            tmp_path / "b",
            "test",
            pyproject,
            lock,
            domain_files={"entities.py": content},
        )
        h2 = compute_domain_layer_hash(ld2, ds2, lp2)

        assert h1 != h2


# --- Hash Output Format ---


class TestDomainHashOutputFormat:
    """All returned hashes are exactly 12 characters of hexadecimal."""

    @settings(max_examples=50, **_FS_SETTINGS)
    @given(
        pyproject=file_content_strategy,
        lock_content=file_content_strategy,
        domain_content=file_content_strategy,
    )
    def test_hash_format_12_hex_chars(
        self,
        pyproject: bytes,
        lock_content: bytes,
        domain_content: bytes,
    ):
        """Hash is exactly 12 lowercase hex characters."""
        with tempfile.TemporaryDirectory() as tmpdir:
            ld, ds, lp = create_domain_layer_fixture(
                Path(tmpdir),
                "test",
                pyproject,
                lock_content,
                domain_files={"models.py": domain_content},
            )

            h = compute_domain_layer_hash(ld, ds, lp)

            assert len(h) == 12
            assert all(c in "0123456789abcdef" for c in h)

    @settings(max_examples=50, **_FS_SETTINGS)
    @given(
        pyproject=file_content_strategy,
        lock_content=file_content_strategy,
    )
    def test_hash_format_without_source_dirs(
        self,
        pyproject: bytes,
        lock_content: bytes,
    ):
        """Hash format is correct even without domain/ or infra/ dirs."""
        with tempfile.TemporaryDirectory() as tmpdir:
            ld, ds, lp = create_domain_layer_fixture(
                Path(tmpdir),
                "test",
                pyproject,
                lock_content,
            )

            h = compute_domain_layer_hash(ld, ds, lp)

            assert len(h) == 12
            assert all(c in "0123456789abcdef" for c in h)


# --- Domain Layer Name Classification ---


class TestDomainLayerNameClassification:
    """is_domain_layer(s) returns True iff s starts with 'domain-'."""

    @settings(max_examples=100, **_FS_SETTINGS)
    @given(name=domain_name_strategy)
    def test_domain_prefixed_returns_true(self, name: str):
        """Names starting with 'domain-' are classified as domain layers."""
        assert is_domain_layer(f"domain-{name}") is True

    @settings(max_examples=100, **_FS_SETTINGS)
    @given(name=non_domain_name_strategy)
    def test_non_domain_returns_false(self, name: str):
        """Names not starting with 'domain-' are not domain layers."""
        assert is_domain_layer(name) is False

    def test_empty_string(self):
        """Empty string is not a domain layer."""
        assert is_domain_layer("") is False

    def test_just_prefix(self):
        """'domain-' alone is a domain layer."""
        assert is_domain_layer("domain-") is True


# --- Domain Layer Name Round-Trip ---


class TestDomainLayerNameRoundTrip:
    """domain_name_from_layer(f'domain-{name}') returns name;
    non-domain names raise ValueError.

    """

    @settings(max_examples=100, **_FS_SETTINGS)
    @given(name=domain_name_strategy)
    def test_round_trip(self, name: str):
        """Extracting domain name from 'domain-{name}' returns name."""
        result = domain_name_from_layer(f"domain-{name}")
        assert result == name

    @settings(max_examples=100, **_FS_SETTINGS)
    @given(name=non_domain_name_strategy)
    def test_non_domain_raises_value_error(self, name: str):
        """Non-domain layer names raise ValueError."""
        with pytest.raises(ValueError, match="Not a domain layer"):
            domain_name_from_layer(name)


# --- Hash Dispatch Correctness ---


class TestHashDispatchCorrectness:
    """compute_all_layer_hashes() produces same hash per layer
    as calling the individual hash function directly.

    """

    @settings(max_examples=30, **_FS_SETTINGS)
    @given(
        pyproject_shared=file_content_strategy,
        pyproject_domain=file_content_strategy,
        lock_content=file_content_strategy,
        domain_content=file_content_strategy,
    )
    def test_dispatch_matches_direct_calls(
        self,
        pyproject_shared: bytes,
        pyproject_domain: bytes,
        lock_content: bytes,
        domain_content: bytes,
    ):
        """compute_all_layer_hashes() matches individual function calls."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)

            # Create shared layer
            shared_dir = root / "shared-utils"
            shared_dir.mkdir()
            (shared_dir / "pyproject.toml").write_bytes(pyproject_shared)

            # Create domain layer
            domain_layer_dir = root / "domain-testdomain"
            domain_layer_dir.mkdir()
            (domain_layer_dir / "pyproject.toml").write_bytes(pyproject_domain)

            # Create domain source
            domain_src = root / "backend" / "src" / "testdomain" / "domain"
            domain_src.mkdir(parents=True)
            (domain_src / "models.py").write_bytes(domain_content)

            # Create lock file
            (root / "uv.lock").write_bytes(lock_content)

            layer_names = ["shared-utils", "domain-testdomain"]
            all_hashes = compute_all_layer_hashes(root, layer_names)

            # Verify shared layer hash matches direct call
            direct_shared = compute_layer_hash(shared_dir, root / "uv.lock")
            assert all_hashes["shared-utils"] == direct_shared

            # Verify domain layer hash matches direct call
            direct_domain = compute_domain_layer_hash(
                domain_layer_dir,
                root / "backend" / "src" / "testdomain",
                root / "uv.lock",
            )
            assert all_hashes["domain-testdomain"] == direct_domain
