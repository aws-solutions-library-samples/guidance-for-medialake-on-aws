"""The Space sync runs inside the CDK app, before the UI source asset is created.

The UI source asset (``AutomatedUIDeployment``, built by ``UserInterfaceStack``) packages and
hashes ``frontend/`` when it is created. The sync copies ``extensions/spaces/`` into
``frontend/src/spaces/``, so it must run first: that is what makes a changed Space change the
asset hash and trigger the UI build. ``infra/app.py`` is the only place outside tests that
builds ``UserInterfaceStack``, and the sync is called there, directly before it. The stack on
its own does not sync.

Run alone with:  INFRA_K='space_sync' uv run --extra dev python -m pytest tests/ -q -k "$INFRA_K"
"""

from __future__ import annotations

import ast
import json
import os
import shutil
from pathlib import Path

import pytest
from aws_cdk import App, Environment

import space_sync
from repo_paths import REPO_ROOT
from stacks.user_interface_stack import UserInterfaceStack, UserInterfaceStackProps

APP_PY = REPO_ROOT / "infra" / "app.py"

MANIFEST = {
    "id": "demo",
    "name": "Demo",
    "icon": "Sparkles",
    "description": "A demo Space.",
    "version": "1.0.0",
    "entry": "src/index.tsx",
    "scopes": [],
    "handles": [],
    "example": False,
    "accent": "teal",
    "tagline": "A short line",
}

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


# ---------------------------------------------------------------------------
# Order in app.py (static: a full-app synth is not needed to prove the order)
# ---------------------------------------------------------------------------


def _call_lines(tree: ast.AST, name: str) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
    ]


def order_problems(source: str) -> list[str]:
    """What is wrong with the sync's place in ``app.py``; empty when it is right."""
    tree = ast.parse(source)
    syncs = _call_lines(tree, "sync_spaces")
    stacks = _call_lines(tree, "UserInterfaceStack")
    problems = []
    if len(stacks) != 1:
        problems.append(f"expected one UserInterfaceStack(...) call, found {len(stacks)}")
    if len(syncs) != 1:
        problems.append(f"expected one sync_spaces(...) call, found {len(syncs)}")
    if problems:
        return problems
    if syncs[0] > stacks[0]:
        problems.append(
            f"sync_spaces (line {syncs[0]}) runs after UserInterfaceStack (line {stacks[0]})"
        )
    # It syncs the folder the stack packages: the stack's default ``ui_source_path``.
    sync_call = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "sync_spaces"
    )
    if not sync_call.args or '"frontend"' not in ast.unparse(sync_call.args[0]).replace("'", '"'):
        problems.append("sync_spaces must be given the repository's frontend folder")
    return problems


def test_app_syncs_the_spaces_before_it_builds_the_ui_stack():
    assert order_problems(APP_PY.read_text(encoding="utf-8")) == []


def test_the_order_check_fails_when_the_call_is_removed_or_moved():
    source = APP_PY.read_text(encoding="utf-8")
    lines = source.splitlines(keepends=True)
    start = next(i for i, line in enumerate(lines) if line.strip().startswith("sync_spaces("))
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == ")")
    call = "".join(lines[start : end + 1])
    removed = "".join(lines[:start] + lines[end + 1 :])
    assert order_problems(removed) == ["expected one sync_spaces(...) call, found 0"]

    # Moved to just after the UI stack is built: append it after the stack's statement.
    stack_end = removed.index("\n\n", removed.index("ui_stack = UserInterfaceStack("))
    moved = removed[:stack_end] + "\n" + call + removed[stack_end:]
    assert any("runs after" in p for p in order_problems(moved))


def test_the_stack_default_ui_folder_is_the_folder_app_py_syncs():
    source = (REPO_ROOT / "infra/stacks/user_interface_stack.py").read_text(encoding="utf-8")
    assert 'os.path.join(repo_root, "frontend")' in source


# ---------------------------------------------------------------------------
# What the sync does to the asset (real stack, throwaway repo)
# ---------------------------------------------------------------------------


def _make_repo(tmp_path: Path, manifest: dict | None = None, extra: dict | None = None) -> Path:
    """A throwaway repo: ``extensions/spaces`` with one Space, and a ``frontend`` UI folder."""
    spaces = tmp_path / "extensions" / "spaces"
    for space_id, data in {"demo": manifest or MANIFEST, **(extra or {})}.items():
        version_dir = spaces / space_id / "1.0.0"
        (version_dir / "src").mkdir(parents=True)
        (version_dir / "src" / "index.tsx").write_text("export default () => null\n")
        (version_dir / "space-manifest.json").write_text(json.dumps({**data, "id": space_id}))
    shutil.copy(REPO_ROOT / "extensions/spaces/space-manifest.schema.json", spaces)
    (spaces / "first-party.yaml").write_text("first_party:\n  - agents\n")
    ui = tmp_path / "frontend"
    (ui / "scripts").mkdir(parents=True)
    (ui / "src").mkdir()
    shutil.copy(REPO_ROOT / "frontend/scripts/sync-spaces.mjs", ui / "scripts")
    (ui / "index.html").write_text("<html></html>")
    (ui / "package.json").write_text("{}")
    return ui


def _asset_hash(ui: Path) -> str:
    os.environ.setdefault("CDK_DEFAULT_ACCOUNT", "123456789012")
    os.environ.setdefault("CDK_DEFAULT_REGION", "us-east-1")
    stack = UserInterfaceStack(
        App(),
        "TestUI",
        props=UserInterfaceStackProps(
            environment="dev", resource_prefix="medialake", ui_source_path=str(ui)
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return stack.ui_deployment._source_asset.asset_hash


@needs_node
def test_a_changed_space_changes_the_asset_hash_when_synced_first(tmp_path):
    ui = _make_repo(tmp_path)
    space_sync.sync_spaces(str(ui))
    assert (ui / "src/spaces/demo/src/index.tsx").is_file()
    first = _asset_hash(ui)

    (tmp_path / "extensions/spaces/demo/1.0.0/src/index.tsx").write_text("export default 1\n")
    space_sync.sync_spaces(str(ui))
    second = _asset_hash(ui)
    assert first != second


@needs_node
def test_the_same_spaces_give_the_same_asset_hash(tmp_path):
    ui = _make_repo(tmp_path)
    space_sync.sync_spaces(str(ui))
    first = _asset_hash(ui)
    space_sync.sync_spaces(str(ui))
    assert _asset_hash(ui) == first


@needs_node
def test_a_bad_manifest_fails_the_sync(tmp_path):
    ui = _make_repo(tmp_path, manifest={**MANIFEST, "accent": "magenta"})
    with pytest.raises(RuntimeError, match="invalid; nothing was written"):
        space_sync.sync_spaces(str(ui))


BAD_SOURCE = (
    "import { api } from '@/shared/api';\nexport default () => { fetch('/x'); return null; };\n"
)


def _write_source(ui: Path, space_id: str, text: str) -> None:
    (ui.parent / "extensions" / "spaces" / space_id / "1.0.0" / "src" / "index.tsx").write_text(
        text
    )


@needs_node
def test_a_customer_space_with_a_bad_import_or_network_call_fails_the_sync(tmp_path):
    ui = _make_repo(tmp_path)
    _write_source(ui, "demo", BAD_SOURCE)
    with pytest.raises(RuntimeError) as raised:
        space_sync.sync_spaces(str(ui))
    message = str(raised.value)
    assert "demo/1.0.0/src/index.tsx:1:" in message and "'@/shared/api'" in message
    assert "demo/1.0.0/src/index.tsx:2:" in message and "fetch" in message


@needs_node
def test_a_first_party_space_may_hold_the_same_source(tmp_path):
    ui = _make_repo(tmp_path, extra={"agents": MANIFEST})
    _write_source(ui, "agents", BAD_SOURCE)
    # The customer Space "demo" is clean; "agents" is on first-party.yaml and is not scanned.
    assert space_sync.sync_spaces(str(ui)) is True
    copied = ui / "src" / "spaces" / "agents" / "src" / "index.tsx"
    assert copied.read_text() == BAD_SOURCE


@needs_node
def test_examples_are_left_out_when_asked(tmp_path):
    ui = _make_repo(tmp_path, extra={"sample": {**MANIFEST, "example": True}})
    space_sync.sync_spaces(str(ui), exclude_examples=True)
    assert sorted(p.name for p in (ui / "src" / "spaces").iterdir()) == ["demo"]
    space_sync.sync_spaces(str(ui))
    assert sorted(p.name for p in (ui / "src" / "spaces").iterdir()) == ["demo", "sample"]


def test_a_ui_folder_without_the_script_is_left_alone(tmp_path):
    ui = tmp_path / "ui"
    ui.mkdir()
    assert space_sync.sync_spaces(str(ui)) is False
    assert list(ui.iterdir()) == []


@needs_node
def test_no_extensions_folder_leaves_the_copy_alone(tmp_path):
    ui = _make_repo(tmp_path)
    shutil.rmtree(tmp_path / "extensions")
    kept = ui / "src" / "spaces"
    kept.mkdir()
    (kept / "keep.txt").write_text("kept")
    assert space_sync.sync_spaces(str(ui)) is True
    assert (kept / "keep.txt").read_text() == "kept"


def test_node_missing_fails_the_synth_with_a_clear_error(tmp_path, monkeypatch):
    # A deploy host without `node` must fail the synth, never ship a UI with no Spaces.
    ui = _make_repo(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    with pytest.raises(RuntimeError, match="node is required"):
        space_sync.sync_spaces(str(ui))
    assert not (ui / "src" / "spaces").exists()
