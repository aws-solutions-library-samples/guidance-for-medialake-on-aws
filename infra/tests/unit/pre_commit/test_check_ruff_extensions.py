"""The extensions/ ruff gate fails on NEW findings only.

The script derives its repo root from its own location, so each test copies it into a
throwaway tree (``<tmp>/scripts/pre-commit/check-ruff-extensions.py``) with a pinned
``backend/pyproject.toml``, the real ``extensions/ruff.toml`` and a small extension, and
runs the pinned ruff from this venv against it.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "scripts" / "pre-commit" / "check-ruff-extensions.py"
RUFF = Path(sys.executable).parent / "ruff"
PIN = re.search(r"ruff==([0-9.]+)", (REPO / "infra" / "pyproject.toml").read_text()).group(1)

pytestmark = pytest.mark.skipif(not RUFF.exists(), reason="pinned ruff not in this venv")

_ONE_FINDING = "import os\n"  # F401
_CLEAN = "VALUE = 1\n"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "scripts" / "pre-commit").mkdir(parents=True)
    shutil.copy(SCRIPT, tmp_path / "scripts" / "pre-commit" / SCRIPT.name)
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "pyproject.toml").write_text(f'dev = ["ruff=={PIN}"]\n')
    (tmp_path / "extensions" / "nodes" / "n" / "1.0.0").mkdir(parents=True)
    shutil.copy(REPO / "extensions" / "ruff.toml", tmp_path / "extensions" / "ruff.toml")
    _node(tmp_path).write_text(_ONE_FINDING)
    return tmp_path


def _node(tree: Path, name: str = "handler.py") -> Path:
    return tree / "extensions" / "nodes" / "n" / "1.0.0" / name


def _run(tree: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(tree / "scripts" / "pre-commit" / SCRIPT.name), *args],
        cwd=tree,
        env={**os.environ, "RUFF": str(RUFF)},
        capture_output=True,
        text=True,
    )


def test_baselined_findings_pass(tree):
    assert _run(tree, "--update").returncode == 0
    proc = _run(tree)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "OK" in proc.stdout


def test_a_new_finding_fails(tree):
    _run(tree, "--update")
    _node(tree).write_text(_ONE_FINDING + "import sys\n")
    proc = _run(tree)
    assert proc.returncode == 1
    assert "NEW" in proc.stdout and "F401 x2 (baseline 1)" in proc.stdout


def test_a_new_file_with_a_finding_fails(tree):
    _run(tree, "--update")
    _node(tree, "other.py").write_text(_ONE_FINDING)
    assert _run(tree).returncode == 1


def test_a_fixed_finding_passes_and_says_the_baseline_can_shrink(tree):
    _run(tree, "--update")
    _node(tree).write_text(_CLEAN)
    proc = _run(tree)
    assert proc.returncode == 0
    assert "can shrink" in proc.stdout


def test_file_mode_checks_only_the_given_files(tree):
    _run(tree, "--update")
    _node(tree, "other.py").write_text(_ONE_FINDING)
    assert _run(tree, str(_node(tree))).returncode == 0
    assert _run(tree, str(_node(tree, "other.py"))).returncode == 1


def test_a_ruff_other_than_the_pin_is_refused(tree):
    (tree / "backend" / "pyproject.toml").write_text('dev = ["ruff==0.0.1"]\n')
    proc = _run(tree)
    assert proc.returncode == 2
    assert "pins 0.0.1" in proc.stderr


def test_compare_counts_per_file_and_rule():
    spec = importlib.util.spec_from_file_location("ruff_ext_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    current = Counter({("a.py", "F401"): 2, ("b.py", "E402"): 1})
    baseline = Counter({("a.py", "F401"): 1, ("c.py", "B007"): 1})
    new, shrinkable = module.compare(current, baseline, None)
    assert new == ["a.py: F401 x2 (baseline 1)", "b.py: E402 x1 (baseline 0)"]
    assert shrinkable == ["c.py: B007 x0 (baseline 1)"]
    new, _ = module.compare(current, baseline, {"b.py"})
    assert new == ["b.py: E402 x1 (baseline 0)"]
