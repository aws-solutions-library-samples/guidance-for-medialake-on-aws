"""Release bundles must synthesize without the repository's ``docs/`` tree.

The release packaging removes ``docs/`` from what ships. The model-runtime driver
registry used to live under ``docs/api/model-runtime-drivers/``, so every release bundle
failed at synth with ``FileNotFoundError: refusing to stage the runtime asset``. It now
lives in ``extensions/model-runtime-drivers/``.

Two checks keep that from coming back:

1. No non-test code in ``infra/`` or ``backend/src/`` names a path under ``docs/``.
   String literals are read from the AST, so a docstring or comment that mentions
   ``docs/api/schema.yaml`` is fine; ``REPO_ROOT / "docs" / ...`` is not.
2. The model-runtime asset stages from a tree with ``docs/`` removed, the same way the
   release packagers build it.
"""

from __future__ import annotations

import ast
import shutil
import subprocess
from pathlib import Path

import pytest

from constructs.compute.model_runtime_asset import stage_model_runtime_asset
from repo_paths import REPO_ROOT

#: Source trees whose code runs at synth time or inside a deployed Lambda.
_CODE_ROOTS = (REPO_ROOT / "infra", REPO_ROOT / "backend" / "src")
_SKIP_PARTS = {".venv", "tests", "node_modules", "cdk.out", "__pycache__"}


def _code_files() -> list[Path]:
    files: list[Path] = []
    for root in _CODE_ROOTS:
        for path in root.rglob("*.py"):
            parts = set(path.relative_to(root).parts)
            if parts & _SKIP_PARTS or path.name.startswith("test_"):
                continue
            files.append(path)
    return files


def _docstring_nodes(tree: ast.AST) -> set[int]:
    """ids of the string constants that are docstrings or bare string statements."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            ids.add(id(node.value))
    return ids


_PATH_CALLS = {"Path", "PurePath", "repo_path", "joinpath"}


def _is_path_context(node: ast.Constant, parents: dict[int, ast.AST]) -> bool:
    """True when a bare ``"docs"`` segment is joined into a filesystem path.

    ``REPO_ROOT / "docs"`` and ``repo_path("docs", ...)`` are paths; ``hit["docs"]`` (an
    OpenSearch response key) is not.
    """
    parent = parents.get(id(node))
    if isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Div):
        return True
    if isinstance(parent, ast.Call):
        func = parent.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        return name in _PATH_CALLS
    return False


def _docs_path_literals(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    skip = _docstring_nodes(tree)
    parents = {id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in skip:
            continue
        value = node.value
        if value.startswith("docs/") or (value == "docs" and _is_path_context(node, parents)):
            found.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}: {value!r}")
    return found


def test_the_scan_sees_code():
    """Guard the guard: a refactor that moves the code roots must not empty the scan."""
    assert len(_code_files()) > 100


def test_no_runtime_or_synth_code_reads_from_docs():
    offenders = [hit for path in _code_files() for hit in _docs_path_literals(path)]
    assert not offenders, (
        "Release bundles remove docs/, so code must not read from it. Move the file into "
        "the tree that owns it (for example extensions/):\n  " + "\n  ".join(offenders)
    )


@pytest.fixture(scope="module")
def bundle_tree(tmp_path_factory) -> Path:
    """The tracked tree with docs/ removed, as the release packagers build it.

    Copies the tracked files from the working tree (not ``git archive HEAD``), so the test
    checks the change under review rather than the last commit.
    """
    if shutil.which("git") is None or not (REPO_ROOT / ".git").exists():
        pytest.skip("needs a git checkout")
    dest = tmp_path_factory.mktemp("bundle")
    # Everything the image-source hashes can COPY from, so the staging below derives the
    # same hashes it does from a full checkout. About 36 MB of tracked files.
    trees = ["backend", "extensions", "layers", "contracts"]
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", *trees],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode()
    for rel in filter(None, listed.split("\0")):
        src = REPO_ROOT / rel
        if not src.is_file():
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
    shutil.rmtree(dest / "docs", ignore_errors=True)
    return dest


def test_model_runtime_asset_stages_without_docs(bundle_tree, tmp_path):
    staged = stage_model_runtime_asset(
        tmp_path / "asset",
        runtime_src=bundle_tree / "backend" / "src" / "models" / "runtime",
        registry_dir=bundle_tree / "extensions" / "model-runtime-drivers",
        packages_dir=bundle_tree / "extensions" / "models",
        images_dir=bundle_tree / "extensions" / "images",
    )
    assert (staged / "runtime" / "_registry" / "registry.yaml").is_file()
