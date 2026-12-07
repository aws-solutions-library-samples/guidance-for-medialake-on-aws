"""The CDK app must not depend on the working directory (repo_paths).

Why this file exists: ~40 Lambda definitions name their source relative to the
REPO ROOT (``entry="backend/src/assets/api"``), and CDK resolves those against
the process working directory. That dependency was invisible because
``cdk.json`` sits at the root, so the app is normally invoked from there — until
someone ran a command elsewhere and worked around the failure with alias
symlinks (``infra/layers -> ../layers``, ``backend/backend -> ../backend``,
``layers/layers -> ../layers``, the last recursing into itself). Each symlink
fixed one path and left the rest broken.

These tests pin the real fix: the anchor is correct, the app normalizes onto it,
every asset path referenced by the stacks exists relative to it, and the
symlinks stay gone.
"""

from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

import pytest

from repo_paths import REPO_ROOT, normalize_cwd, repo_path

#: Directories whose ``*.py`` files declare Lambda asset paths.
_SOURCE_DIRS = ("stacks", "constructs")

#: Keywords / calls whose string argument is a repo-root-relative asset path.
_ASSET_KEYWORDS = frozenset({"entry", "code_path"})
_ASSET_CALLS = frozenset({"from_asset", "from_asset_image"})

#: Only the real top-level source trees, so an S3 key or a CodeBuild
#: source-bundle path (``BuildSpec.from_source_filename``, resolved inside the
#: uploaded bundle, NOT locally) is never mistaken for a local path.
_SOURCE_TREES = ("backend/", "layers/", "extensions/", "infra/")


class TestAnchor:
    """REPO_ROOT is derived from this package's location, not the cwd."""

    def test_points_at_the_repo_root(self):
        for entry in ("cdk.json", "backend", "infra", "layers", "extensions"):
            assert (REPO_ROOT / entry).exists(), f"REPO_ROOT is missing {entry}"

    def test_is_unaffected_by_the_working_directory(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        import importlib

        import repo_paths

        importlib.reload(repo_paths)
        assert repo_paths.REPO_ROOT == REPO_ROOT

    def test_repo_path_is_absolute_and_real(self):
        p = Path(repo_path("backend", "src", "assets", "api"))
        assert p.is_absolute()
        assert p.is_dir(), "the assets API handler dir should exist"


class TestNormalizeCwd:
    """The app anchors the process before building any stack."""

    # ``monkeypatch.chdir`` (not a manual os.chdir) because it records the cwd
    # at call time and restores it at teardown even though normalize_cwd()
    # changes the cwd afterwards. The suite runs under pytest-xdist, where a
    # test that leaks its working directory breaks whichever unrelated test the
    # same worker picks up next — a genuinely nasty way to spend an afternoon.
    def test_moves_a_foreign_cwd_onto_the_repo_root(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert Path.cwd().resolve() != REPO_ROOT
        assert normalize_cwd() == REPO_ROOT
        assert Path.cwd().resolve() == REPO_ROOT

    def test_is_a_noop_at_the_repo_root(self, monkeypatch):
        monkeypatch.chdir(REPO_ROOT)
        assert normalize_cwd() == REPO_ROOT
        assert Path.cwd().resolve() == REPO_ROOT

    def test_app_anchors_before_importing_aws_cdk(self):
        """The ordering is load-bearing, so it is pinned.

        Importing ``aws_cdk`` spawns the jsii Node kernel as a child process,
        and asset staging happens THERE, against the cwd the child inherited at
        spawn time. Anchoring after that import fixes Python's cwd only and
        leaves every repo-root-relative asset path resolving against the
        invocation directory ("Cannot find asset at <cwd>/layers"). An innocent
        import re-sort would reintroduce that, silently, for anyone not running
        from the repo root — hence this test.
        """
        source = (REPO_ROOT / "infra" / "app.py").read_text(encoding="utf-8")
        assert "\nnormalize_cwd()\n" in source, "infra/app.py must anchor the process"
        anchor = source.index("\nnormalize_cwd()\n")
        cdk_import = source.index("import aws_cdk as cdk")
        assert anchor < cdk_import, (
            "normalize_cwd() must run BEFORE `import aws_cdk as cdk` — the jsii "
            "Node kernel inherits its cwd when that import spawns it"
        )


class TestAssetPathsResolveFromTheRoot:
    """Every asset path literal in the stacks must exist under REPO_ROOT."""

    @staticmethod
    def _literals() -> list[tuple[Path, str]]:
        """Real asset paths only — parsed from the AST, so the illustrative
        paths in docstrings (``backend/src/my-function``) are not mistaken for
        code, which a text scan does do."""
        found: list[tuple[Path, str]] = []
        for d in _SOURCE_DIRS:
            for py in sorted((REPO_ROOT / "infra" / d).rglob("*.py")):
                if "__pycache__" in py.parts:
                    continue
                tree = ast.parse(py.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    values: list[ast.expr] = []
                    for kw in node.keywords:
                        if kw.arg in _ASSET_KEYWORDS:
                            values.append(kw.value)
                    fn = node.func
                    if isinstance(fn, ast.Attribute) and fn.attr in _ASSET_CALLS:
                        values.extend(node.args[:1])
                    for v in values:
                        if isinstance(v, ast.Constant) and isinstance(v.value, str):
                            if v.value.startswith(_SOURCE_TREES):
                                found.append((py, v.value))
        return found

    def test_the_scan_finds_the_known_asset_paths(self):
        """Guard the guard: a regex that silently matches nothing proves nothing."""
        assert len(self._literals()) >= 30, (
            "expected the stacks' repo-root-relative asset paths to be found; "
            "if they moved to repo_path(), lower this floor deliberately"
        )

    def test_every_asset_path_exists_relative_to_the_repo_root(self):
        missing = [
            f"{py.relative_to(REPO_ROOT)}: {rel}"
            for py, rel in self._literals()
            if not (REPO_ROOT / rel).exists()
        ]
        assert not missing, (
            "asset paths that do not resolve under the repo root (a typo, or a "
            "moved handler — CDK would fail at synth with 'cannot find asset "
            "path'):\n  " + "\n  ".join(missing)
        )


class TestNoAliasSymlinks:
    """The workaround must not come back."""

    # <dir>/<same name> aliases that were created by hand to satisfy a
    # cwd-relative path from the wrong directory.
    _KNOWN_ALIASES = ("backend/backend", "infra/layers", "layers/layers")

    @pytest.mark.parametrize("alias", _KNOWN_ALIASES)
    def test_alias_symlink_is_absent(self, alias):
        p = REPO_ROOT / alias
        assert not p.is_symlink() and not p.exists(), (
            f"{alias} is back. It aliases a top-level directory into a "
            "subdirectory to satisfy a cwd-relative path — normalize_cwd() in "
            "infra/app.py removes the need, and layers/layers recurses into "
            "itself, which can hang any tool that walks the tree. Delete it and "
            "fix the path that wanted it (use repo_paths.repo_path())."
        )

    #: ``infra/backend -> ../backend`` is TRACKED in git (mode 120000) — it is
    #: intentional, committed content, not a local workaround, so it is not a
    #: finding. Nothing in the test suite depends on it any more
    #: (``infra/tests/conftest.py`` now anchors on the real repo-root path), so
    #: it can be retired separately; removing committed content is not this
    #: guard's job.
    _TRACKED_EXCEPTION = "infra/backend"

    def test_no_new_untracked_directory_aliases(self):
        """Catches the same trick under a different name.

        Scoped to UNTRACKED symlinks, because that is the signature of the
        workaround: created by hand to satisfy a cwd-relative path, never
        committed, invisible to code review, and gone on a fresh clone — so the
        build works on one machine and fails on every other.
        """
        tops = ("backend", "infra", "layers", "extensions", "frontend")
        offenders = []
        for top in tops:
            d = REPO_ROOT / top
            if not d.is_dir():
                continue
            for child in d.iterdir():
                if not child.is_symlink() or child.name not in tops:
                    continue
                rel = f"{top}/{child.name}"
                if rel == self._TRACKED_EXCEPTION:
                    continue
                tracked = (
                    subprocess.run(
                        ["git", "ls-files", "--error-unmatch", rel],
                        cwd=REPO_ROOT,
                        capture_output=True,
                    ).returncode
                    == 0
                )
                if not tracked:
                    offenders.append(f"{rel} -> {os.readlink(child)}")
        assert not offenders, (
            "untracked directory-alias symlinks found. These make the build "
            "work on one machine only. normalize_cwd() in infra/app.py removes "
            "the need for them — delete these and use repo_paths.repo_path() "
            "for any new asset path:\n  " + "\n  ".join(offenders)
        )
