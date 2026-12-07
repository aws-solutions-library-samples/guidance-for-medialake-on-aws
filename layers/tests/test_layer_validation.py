"""Property tests for layer validation.

Tests Properties 1, 2, 21, 22 from the design document.
"""

import sys
import tempfile
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).parent.parent / "build_config"))

from layer_validation import (
    discover_workspace_members,
    validate_layer_directory,
    validate_layer_source_structure,
    validate_layer_test_structure,
)

# Strategy for valid layer names (alphanumeric with hyphens)
layer_name_strategy = st.text(
    min_size=1,
    max_size=30,
    alphabet=st.characters(
        whitelist_categories=("Ll", "Lu", "Nd"),
        whitelist_characters="-_",
    ),
).filter(lambda x: x[0].isalpha() and not x.endswith("-") and "--" not in x)

# Every property here creates real directories and files. Their timing follows disk
# and machine load, not the code under test, so a 200 ms Hypothesis deadline turns a
# busy machine into a FlakyFailure (DeadlineExceeded on first run, fine on replay).
# The properties are about structure, so each test runs with deadline=None.

# Strategy for valid version strings
version_strategy = st.from_regex(r"[0-9]+\.[0-9]+\.[0-9]+", fullmatch=True)


def create_pyproject_toml(
    name: str,
    version: str,
    include_dependencies: bool = True,
) -> str:
    """Create pyproject.toml content."""
    deps = 'dependencies = ["pydantic>=2.0.0"]' if include_dependencies else ""
    return f"""[project]
name = "{name}"
version = "{version}"
description = "Test layer"
requires-python = ">=3.11"
{deps}

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
"""


class TestLayerValidation:
    """Tests for Layer Validation."""

    # **Layer Validation**
    @settings(max_examples=100, deadline=None)
    @given(name=layer_name_strategy, version=version_strategy)
    def test_valid_layer_directory_returns_true(self, name: str, version: str):
        """Valid layer directories with all required fields return True."""
        with tempfile.TemporaryDirectory() as tmpdir:
            layer_dir = Path(tmpdir) / name
            layer_dir.mkdir()

            # Create valid pyproject.toml
            content = create_pyproject_toml(name, version, include_dependencies=True)
            (layer_dir / "pyproject.toml").write_text(content)

            assert validate_layer_directory(layer_dir) is True

    # **Layer Validation**
    @settings(max_examples=100, deadline=None)
    @given(name=layer_name_strategy, version=version_strategy)
    def test_missing_pyproject_returns_false(self, name: str, version: str):
        """Layer directories without pyproject.toml return False."""
        with tempfile.TemporaryDirectory() as tmpdir:
            layer_dir = Path(tmpdir) / name
            layer_dir.mkdir()

            # No pyproject.toml
            assert validate_layer_directory(layer_dir) is False

    # **Layer Validation**
    @settings(max_examples=100, deadline=None)
    @given(name=layer_name_strategy, version=version_strategy)
    def test_missing_dependencies_returns_false(self, name: str, version: str):
        """Layer directories without dependencies field return False."""
        with tempfile.TemporaryDirectory() as tmpdir:
            layer_dir = Path(tmpdir) / name
            layer_dir.mkdir()

            # Create pyproject.toml without dependencies
            content = create_pyproject_toml(name, version, include_dependencies=False)
            (layer_dir / "pyproject.toml").write_text(content)

            assert validate_layer_directory(layer_dir) is False


class TestWorkspaceMemberDiscovery:
    """Tests for Workspace Member Discovery."""

    # **Workspace Member Discovery**
    @settings(max_examples=50, deadline=None)
    @given(
        layer_names=st.lists(
            layer_name_strategy,
            min_size=1,
            max_size=5,
            # unique_by=str.lower, not unique=True: these names become REAL
            # directories, and a case-insensitive filesystem (macOS APFS, the
            # default) treats 'Î' and 'î' as one path. unique=True admits that
            # pair, so the second mkdir raised FileExistsError — a test defect
            # that passes on Linux CI and fails locally. The property is about
            # pyproject.toml presence; name collisions are incidental to it.
            unique_by=str.lower,
        )
    )
    def test_discovers_all_layers_with_pyproject(self, layer_names: list[str]):
        """All subdirectories with pyproject.toml are discovered."""
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace_root = Path(tmpdir)

            # Create layer directories with pyproject.toml
            for name in layer_names:
                layer_dir = workspace_root / name
                layer_dir.mkdir()
                content = create_pyproject_toml(name, "0.1.0")
                (layer_dir / "pyproject.toml").write_text(content)

            discovered = discover_workspace_members(workspace_root)

            # All created layers should be discovered
            assert set(discovered) == set(layer_names)

    # **Workspace Member Discovery**
    @settings(max_examples=50, deadline=None)
    @given(
        layer_names=st.lists(
            layer_name_strategy,
            min_size=1,
            max_size=5,
            # unique_by=str.lower, not unique=True: these names become REAL
            # directories, and a case-insensitive filesystem (macOS APFS, the
            # default) treats 'Î' and 'î' as one path. unique=True admits that
            # pair, so the second mkdir raised FileExistsError — a test defect
            # that passes on Linux CI and fails locally. The property is about
            # pyproject.toml presence; name collisions are incidental to it.
            unique_by=str.lower,
        )
    )
    def test_ignores_directories_without_pyproject(self, layer_names: list[str]):
        """Directories without pyproject.toml are not discovered."""
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace_root = Path(tmpdir)

            # Create directories without pyproject.toml
            for name in layer_names:
                layer_dir = workspace_root / name
                layer_dir.mkdir()
                # No pyproject.toml

            discovered = discover_workspace_members(workspace_root)

            # No layers should be discovered
            assert discovered == []


class TestLayerSourceStructure:
    """Tests for Layer Source Directory Structure."""

    # **Layer Source Directory Structure**
    @settings(max_examples=100, deadline=None)
    @given(name=layer_name_strategy, version=version_strategy)
    def test_valid_source_structure_returns_true(self, name: str, version: str):
        """Valid source structure with src/{snake_case}/__init__.py returns True."""
        with tempfile.TemporaryDirectory() as tmpdir:
            layer_dir = Path(tmpdir) / name
            layer_dir.mkdir()

            # Create pyproject.toml
            content = create_pyproject_toml(name, version)
            (layer_dir / "pyproject.toml").write_text(content)

            # Create src structure with snake_case name
            snake_case_name = name.replace("-", "_")
            src_dir = layer_dir / "src" / snake_case_name
            src_dir.mkdir(parents=True)
            (src_dir / "__init__.py").write_text('"""Module."""')

            assert validate_layer_source_structure(layer_dir) is True

    # **Layer Source Directory Structure**
    @settings(max_examples=100, deadline=None)
    @given(name=layer_name_strategy, version=version_strategy)
    def test_missing_init_returns_false(self, name: str, version: str):
        """Missing __init__.py returns False."""
        with tempfile.TemporaryDirectory() as tmpdir:
            layer_dir = Path(tmpdir) / name
            layer_dir.mkdir()

            # Create pyproject.toml
            content = create_pyproject_toml(name, version)
            (layer_dir / "pyproject.toml").write_text(content)

            # Create src structure without __init__.py
            snake_case_name = name.replace("-", "_")
            src_dir = layer_dir / "src" / snake_case_name
            src_dir.mkdir(parents=True)
            # No __init__.py

            assert validate_layer_source_structure(layer_dir) is False


class TestLayerTestStructure:
    """Tests for Layer Test Directory Structure."""

    # **Layer Test Directory Structure**
    @settings(max_examples=100, deadline=None)
    @given(name=layer_name_strategy)
    def test_valid_test_structure_returns_true(self, name: str):
        """Valid test structure with tests/ directory returns True."""
        with tempfile.TemporaryDirectory() as tmpdir:
            layer_dir = Path(tmpdir) / name
            layer_dir.mkdir()

            # Create tests directory
            tests_dir = layer_dir / "tests"
            tests_dir.mkdir()

            assert validate_layer_test_structure(layer_dir) is True

    # **Layer Test Directory Structure**
    @settings(max_examples=100, deadline=None)
    @given(name=layer_name_strategy)
    def test_missing_tests_dir_returns_false(self, name: str):
        """Missing tests/ directory returns False."""
        with tempfile.TemporaryDirectory() as tmpdir:
            layer_dir = Path(tmpdir) / name
            layer_dir.mkdir()

            # No tests directory
            assert validate_layer_test_structure(layer_dir) is False
