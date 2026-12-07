"""Tests for deployed-source provenance resolution.

Covers the resolution order in ``config.source_info`` — explicit env override,
CI variables, local git, and the no-information fallback — plus the
detached-HEAD case that makes CI variables necessary in the first place.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from config.source_info import UNKNOWN, SourceInfo, resolve_source_info

# Every environment variable the resolver consults; cleared before each test so
# a developer's real CI/shell environment cannot leak in and flip an assertion.
_SOURCE_ENV_VARS = (
    "MEDIALAKE_SOURCE_BRANCH",
    "MEDIALAKE_SOURCE_COMMIT",
    "CI_COMMIT_REF_NAME",
    "CI_COMMIT_SHA",
)


@pytest.fixture(autouse=True)
def _clear_source_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in _SOURCE_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A real single-commit git repo on branch ``test-branch``."""

    def git(*args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        )

    git("init", "--initial-branch", "test-branch")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (tmp_path / "file.txt").write_text("content\n")
    git("add", "file.txt")
    git("commit", "-m", "initial")
    return tmp_path


class TestEnvironmentOverride:
    """MEDIALAKE_SOURCE_* wins over everything, including a real git repo."""

    def test_explicit_override_beats_git(
        self, git_repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("MEDIALAKE_SOURCE_BRANCH", "feat/from-bundle")
        monkeypatch.setenv("MEDIALAKE_SOURCE_COMMIT", "a" * 40)

        info = resolve_source_info(git_repo)

        assert info.branch == "feat/from-bundle"
        assert info.commit == "a" * 40
        assert info.source == "env"

    def test_partial_override_leaves_other_field_unknown(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("MEDIALAKE_SOURCE_BRANCH", "feat/only-branch")

        info = resolve_source_info(tmp_path)

        assert info.branch == "feat/only-branch"
        assert info.commit == UNKNOWN
        assert info.source == "env"

    def test_blank_override_is_ignored(
        self, git_repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An empty variable must not shadow git (CI often exports empties)."""
        monkeypatch.setenv("MEDIALAKE_SOURCE_BRANCH", "   ")

        info = resolve_source_info(git_repo)

        assert info.source == "git"
        assert info.branch == "test-branch"


class TestCiVariables:
    """CI variables are trusted over git because CI checks out detached HEAD."""

    def test_ci_variables_used(self, git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CI_COMMIT_REF_NAME", "alpha")
        monkeypatch.setenv("CI_COMMIT_SHA", "b" * 40)

        info = resolve_source_info(git_repo)

        assert info.branch == "alpha"
        assert info.commit == "b" * 40
        assert info.source == "ci"

    def test_detached_head_would_lose_branch_without_ci_vars(self, git_repo: Path) -> None:
        """Without CI vars a detached HEAD yields unknown branch, not "HEAD"."""
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=git_repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        subprocess.run(
            ["git", "checkout", sha],
            cwd=git_repo,
            check=True,
            capture_output=True,
            text=True,
        )

        info = resolve_source_info(git_repo)

        assert info.branch == UNKNOWN
        assert info.commit == sha
        assert info.source == "git"


class TestLocalGit:
    def test_branch_and_commit_from_repo(self, git_repo: Path) -> None:
        info = resolve_source_info(git_repo)

        assert info.branch == "test-branch"
        assert len(info.commit) == 40
        assert info.dirty is False
        assert info.source == "git"

    def test_uncommitted_changes_marked_dirty(self, git_repo: Path) -> None:
        (git_repo / "file.txt").write_text("modified\n")

        assert resolve_source_info(git_repo).dirty is True

    def test_untracked_file_marked_dirty(self, git_repo: Path) -> None:
        (git_repo / "new.txt").write_text("new\n")

        assert resolve_source_info(git_repo).dirty is True


class TestBuildInfoBundle:
    """build-info.json is how .git-less release bundles keep their provenance."""

    @staticmethod
    def _write(path: Path, payload: object) -> None:
        (path / "build-info.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_bundle_stamp_used_when_no_git(self, tmp_path: Path) -> None:
        self._write(tmp_path, {"ref": "alpha", "commit": "e" * 40, "version": "2.0.0"})

        info = resolve_source_info(tmp_path)

        assert info.branch == "alpha"
        assert info.commit == "e" * 40
        assert info.source == "build-info"

    def test_ci_variables_beat_bundle_stamp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A CI job deploying a bundle describes reality better than the stamp."""
        self._write(tmp_path, {"ref": "stale", "commit": "f" * 40})
        monkeypatch.setenv("CI_COMMIT_REF_NAME", "main")
        monkeypatch.setenv("CI_COMMIT_SHA", "a" * 40)

        assert resolve_source_info(tmp_path).source == "ci"
        assert resolve_source_info(tmp_path).branch == "main"

    def test_bundle_stamp_beats_git(self, git_repo: Path) -> None:
        """The stamp describes the packaged tree; a stray .git may not."""
        self._write(git_repo, {"ref": "packaged", "commit": "1" * 40})

        assert resolve_source_info(git_repo).source == "build-info"
        assert resolve_source_info(git_repo).branch == "packaged"

    def test_stamp_dirty_flag_is_recorded(self, tmp_path: Path) -> None:
        """A bundle packaged from a dirty tree is marked dirty."""
        self._write(tmp_path, {"ref": "feat/x", "commit": "c" * 40, "dirty": True})

        info = resolve_source_info(tmp_path)
        assert info.dirty is True
        assert info.revision == "feat/x@cccccccc-dirty"

    def test_stamp_without_dirty_flag_is_clean(self, tmp_path: Path) -> None:
        """Release-job stamps carry no dirty field; they come from a clean checkout."""
        self._write(tmp_path, {"ref": "main", "commit": "d" * 40, "dirty": "yes"})

        assert resolve_source_info(tmp_path).dirty is False

    @pytest.mark.parametrize(
        "payload",
        [
            {},  # no useful fields
            {"version": "2.0.0"},  # version only — no ref/commit
            {"ref": "", "commit": ""},  # blank fields
            [1, 2, 3],  # not an object
        ],
    )
    def test_unusable_stamp_falls_through_to_git(self, git_repo: Path, payload: object) -> None:
        self._write(git_repo, payload)

        assert resolve_source_info(git_repo).source == "git"

    def test_malformed_json_falls_through(self, git_repo: Path) -> None:
        (git_repo / "build-info.json").write_text("{not json", encoding="utf-8")

        assert resolve_source_info(git_repo).source == "git"

    def test_partial_stamp_marks_other_field_unknown(self, tmp_path: Path) -> None:
        self._write(tmp_path, {"commit": "b" * 40})

        info = resolve_source_info(tmp_path)

        assert info.branch == UNKNOWN
        assert info.commit == "b" * 40


class TestNoInformation:
    def test_non_repo_directory_is_unknown(self, tmp_path: Path) -> None:
        """A .git-less, unstamped tree resolves to unknown."""
        info = resolve_source_info(tmp_path)

        assert info.branch == UNKNOWN
        assert info.commit == UNKNOWN
        assert info.source == UNKNOWN
        assert info.dirty is False


class TestRevisionFormatting:
    @pytest.mark.parametrize(
        ("info", "expected"),
        [
            (SourceInfo(branch="main", commit="c" * 40, source="git"), "main@cccccccc"),
            (
                SourceInfo(branch="main", commit="c" * 40, dirty=True, source="git"),
                "main@cccccccc-dirty",
            ),
            (SourceInfo(), f"{UNKNOWN}@{UNKNOWN}"),
        ],
    )
    def test_revision_string(self, info: SourceInfo, expected: str) -> None:
        assert info.revision == expected

    def test_short_commit_truncates(self) -> None:
        assert SourceInfo(commit="0123456789abcdef").short_commit == "01234567"
