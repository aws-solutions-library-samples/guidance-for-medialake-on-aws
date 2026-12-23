"""Gate G28 fails when two node folders ship the same handler.

Two copies of one handler drift: a fix lands in one and the other keeps the bug. A node
that runs the same code on another compute (audio-normalize on Lambda, audio-normalize-
fargate on ECS) copies the other node's ``src/`` in its Dockerfile instead of holding a
copy. Versions of ONE node may repeat a handler byte for byte (a version that changes
only its manifest), so only different node folders are compared.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
_scripts = str(REPO_ROOT / "scripts")
if _scripts not in sys.path:
    sys.path.append(_scripts)

from extlint import g_shared_node_source as g28  # noqa: E402
from extlint.cli import GATES, ORDER  # noqa: E402
from extlint.gates_release import Context  # noqa: E402


def _handler(nodes: Path, node: str, version: str, body: str, name: str = "handler.py") -> Path:
    path = nodes / node / version / "src" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def test_two_node_folders_with_the_same_handler_are_a_finding(tmp_path):
    a = _handler(tmp_path, "audio-normalize", "1.0.0", "def handler(): ...\n")
    b = _handler(tmp_path, "audio-normalize-fargate", "1.0.0", "def handler(): ...\n")
    pairs = g28.find_shared_handlers(tmp_path)
    assert pairs == [(a, b)]


def test_a_handler_that_differs_by_one_byte_is_not_a_finding(tmp_path):
    _handler(tmp_path, "a-node", "1.0.0", "x = 1\n")
    _handler(tmp_path, "b-node", "1.0.0", "x = 2\n")
    assert g28.find_shared_handlers(tmp_path) == []


def test_versions_of_one_node_may_repeat_a_handler(tmp_path):
    _handler(tmp_path, "reconcile", "1.0.0", "same\n")
    _handler(tmp_path, "reconcile", "1.0.1", "same\n")
    assert g28.find_shared_handlers(tmp_path) == []


def test_a_duplicate_in_another_language_is_a_finding_too(tmp_path):
    a = _handler(tmp_path, "a-node", "1.0.0", "export const handler = 1;\n", "handler.ts")
    b = _handler(tmp_path, "b-node", "2.0.0", "export const handler = 1;\n", "handler.ts")
    assert g28.find_shared_handlers(tmp_path) == [(a, b)]


def test_the_gate_names_both_folders(tmp_path):
    nodes = tmp_path / "nodes"
    _handler(nodes, "a-node", "1.0.0", "same\n")
    _handler(nodes, "b-node", "1.0.0", "same\n")
    result = g28.gate_g28_shared_source(Context(extensions_root=tmp_path))
    assert not result.ok
    (finding,) = result.findings
    assert finding.gate == "G28"
    assert "a-node/1.0.0" in finding.message
    assert "Dockerfile" in finding.message


def test_g28_is_registered_and_runs():
    assert GATES["G28"] is g28.gate_g28_shared_source
    assert "G28" in ORDER


def test_the_shipped_tree_is_clean():
    result = g28.gate_g28_shared_source(Context.build(REPO_ROOT / "extensions"))
    assert result.checked > 0, "guard is vacuous: no handler found"
    assert result.ok, [str(f) for f in result.findings]
