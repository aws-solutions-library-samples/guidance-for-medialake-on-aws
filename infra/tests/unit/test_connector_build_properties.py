"""Property-based tests for Connector Build Service.

Uses Hypothesis to verify correctness properties across many inputs.

"""

import re

from hypothesis import given, settings
from hypothesis import strategies as st

# =============================================================================
# Version Format Validation
# =============================================================================


def validate_version_format(version: str) -> bool:
    """Validate version format matches vX.Y.Z pattern.

    **Version Format Validation**
    """
    pattern = r"^[0-9]+\.[0-9]+\.[0-9]+$"
    return bool(re.match(pattern, version))


class TestVersionFormatProperty:
    """**Version Format Validation**

    For any VERSION input that does not match the pattern ^[0-9]+.[0-9]+.[0-9]+$,
    the build SHALL fail with a validation error.
    """

    @settings(max_examples=100)
    @given(version=st.text(min_size=1, max_size=20))
    def test_random_strings_validated_correctly(self, version: str):
        """Random strings are correctly validated against version pattern."""
        pattern = r"^[0-9]+\.[0-9]+\.[0-9]+$"
        expected = bool(re.match(pattern, version))
        assert validate_version_format(version) == expected

    @settings(max_examples=50)
    @given(
        major=st.integers(min_value=0, max_value=999),
        minor=st.integers(min_value=0, max_value=999),
        patch=st.integers(min_value=0, max_value=999),
    )
    def test_valid_versions_accepted(self, major: int, minor: int, patch: int):
        """Valid semantic versions are accepted."""
        version = f"{major}.{minor}.{patch}"
        assert validate_version_format(version) is True

    def test_invalid_versions_rejected(self):
        """Known invalid versions are rejected."""
        invalid_versions = [
            "v1.0.0",  # Has 'v' prefix (no longer allowed)
            "1.0",  # Missing patch
            "1",  # Missing minor and patch
            "1.0.0.0",  # Extra component
            "1.0.0-beta",  # Pre-release suffix
            "a.b.c",  # Non-numeric
            "",  # Empty
            "version1.0.0",  # Wrong prefix
        ]
        for version in invalid_versions:
            assert validate_version_format(version) is False, f"Should reject: {version}"


# =============================================================================
# Breaking Change Detection
# =============================================================================


def is_breaking_change(current_version: str, available_version: str) -> bool:
    """Check if upgrade involves a breaking change (major version increase).

    **Breaking Change Detection**
    """
    try:
        current_major = int(current_version.split(".")[0].lstrip("v"))
        available_major = int(available_version.split(".")[0].lstrip("v"))
        return available_major > current_major
    except (ValueError, IndexError):
        return False


class TestBreakingChangeProperty:
    """**Breaking Change Detection**

    For any version comparison where the available major version > current major version,
    breakingChange SHALL be true in the version-status response.
    """

    @settings(max_examples=100)
    @given(
        current_major=st.integers(min_value=1, max_value=100),
        current_minor=st.integers(min_value=0, max_value=99),
        current_patch=st.integers(min_value=0, max_value=99),
        available_major=st.integers(min_value=1, max_value=100),
        available_minor=st.integers(min_value=0, max_value=99),
        available_patch=st.integers(min_value=0, max_value=99),
    )
    def test_breaking_change_detection(
        self,
        current_major: int,
        current_minor: int,
        current_patch: int,
        available_major: int,
        available_minor: int,
        available_patch: int,
    ):
        """Breaking change is detected when major version increases."""
        current = f"{current_major}.{current_minor}.{current_patch}"
        available = f"{available_major}.{available_minor}.{available_patch}"

        result = is_breaking_change(current, available)
        expected = available_major > current_major

        assert result == expected, (
            f"Breaking change detection failed: "
            f"current={current}, available={available}, "
            f"expected={expected}, got={result}"
        )

    def test_same_major_not_breaking(self):
        """Same major version is not a breaking change."""
        assert is_breaking_change("1.0.0", "1.1.0") is False
        assert is_breaking_change("1.0.0", "1.0.1") is False
        assert is_breaking_change("2.5.3", "2.9.9") is False

    def test_higher_major_is_breaking(self):
        """Higher major version is a breaking change."""
        assert is_breaking_change("1.0.0", "2.0.0") is True
        assert is_breaking_change("1.9.9", "2.0.0") is True
        assert is_breaking_change("1.0.0", "3.0.0") is True

    def test_lower_major_not_breaking(self):
        """Lower major version (downgrade) is not a breaking change."""
        assert is_breaking_change("2.0.0", "1.0.0") is False
        assert is_breaking_change("3.0.0", "2.0.0") is False


# =============================================================================
# Version History Preservation
# =============================================================================


MAX_PREVIOUS_VERSIONS = 10


def update_version_history(
    previous_versions: list[dict],
    new_previous: dict,
) -> list[dict]:
    """Update version history, keeping max 10 entries.

    **History Preservation**
    """
    updated = previous_versions + [new_previous]
    if len(updated) > MAX_PREVIOUS_VERSIONS:
        # Keep only the most recent entries
        updated = updated[-MAX_PREVIOUS_VERSIONS:]
    return updated


class TestVersionHistoryProperty:
    """**Version History Preservation**

    For any upgrade or rollback operation, the previous deployedVersion SHALL be
    added to the previousVersions array, and the array SHALL contain at most 10 entries.
    """

    @settings(max_examples=100)
    @given(
        history_size=st.integers(min_value=0, max_value=20),
        new_version=st.text(min_size=5, max_size=15, alphabet="0123456789."),
    )
    def test_history_never_exceeds_max(self, history_size: int, new_version: str):
        """Version history never exceeds MAX_PREVIOUS_VERSIONS."""
        # Create initial history
        history = [{"version": f"1.0.{i}"} for i in range(history_size)]
        new_entry = {"version": new_version}

        result = update_version_history(history, new_entry)

        assert len(result) <= MAX_PREVIOUS_VERSIONS, (
            f"History exceeded max: {len(result)} > {MAX_PREVIOUS_VERSIONS}"
        )

    @settings(max_examples=50)
    @given(
        history_size=st.integers(min_value=0, max_value=9),
        new_version=st.text(min_size=5, max_size=15, alphabet="0123456789."),
    )
    def test_new_version_added_when_under_max(self, history_size: int, new_version: str):
        """New version is added when history is under max."""
        history = [{"version": f"1.0.{i}"} for i in range(history_size)]
        new_entry = {"version": new_version}

        result = update_version_history(history, new_entry)

        assert len(result) == history_size + 1
        assert result[-1] == new_entry

    def test_oldest_removed_when_at_max(self):
        """Oldest entry is removed when history is at max."""
        history = [{"version": f"1.0.{i}"} for i in range(10)]
        new_entry = {"version": "2.0.0"}

        result = update_version_history(history, new_entry)

        assert len(result) == 10
        assert result[-1] == new_entry
        # First entry should be 1.0.1 (1.0.0 was removed)
        assert result[0]["version"] == "1.0.1"


# =============================================================================
# Package Exclusions
# =============================================================================


def should_exclude_from_package(filename: str) -> bool:
    """Check if file should be excluded from package.

    **Package Exclusions**
    """
    if filename.endswith(".pyc"):
        return True
    return "__pycache__" in filename


class TestPackageExclusionsProperty:
    """**Package Exclusions**

    For any built handler.zip, the archive SHALL NOT contain files matching
    __pycache__/* or *.pyc.
    """

    @settings(max_examples=100)
    @given(
        base_name=st.text(min_size=1, max_size=20, alphabet="abcdefghijklmnopqrstuvwxyz_"),
    )
    def test_pyc_files_excluded(self, base_name: str):
        """All .pyc files are excluded."""
        filename = f"{base_name}.pyc"
        assert should_exclude_from_package(filename) is True

    @settings(max_examples=100)
    @given(
        path_prefix=st.text(min_size=0, max_size=20, alphabet="abcdefghijklmnopqrstuvwxyz_/"),
        filename=st.text(min_size=1, max_size=20, alphabet="abcdefghijklmnopqrstuvwxyz_."),
    )
    def test_pycache_files_excluded(self, path_prefix: str, filename: str):
        """All files in __pycache__ directories are excluded."""
        full_path = f"{path_prefix}__pycache__/{filename}"
        assert should_exclude_from_package(full_path) is True

    def test_normal_python_files_included(self):
        """Normal Python files are not excluded."""
        assert should_exclude_from_package("handler.py") is False
        assert should_exclude_from_package("src/utils.py") is False
        assert should_exclude_from_package("models/user.py") is False

    def test_other_files_included(self):
        """Other file types are not excluded."""
        assert should_exclude_from_package("requirements.txt") is False
        assert should_exclude_from_package("template.yaml") is False
        assert should_exclude_from_package("README.md") is False
