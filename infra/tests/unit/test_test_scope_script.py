"""scripts/test-scope.sh must survive paths a shell would otherwise reinterpret.

Every plan line the script prints is later run through ``eval``. TanStack file
routes contain a literal ``$`` (``assets/$assetId.tsx``), so an unquoted path
aborts the run with ``assetId: unbound variable`` under ``set -u``; spaces split a
path and glob characters expand it. These tests take each planned command, swap
its runner for ``printf``, ``eval`` it under ``set -u`` the way the script does,
and check the original paths come back intact.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "test-scope.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _plan(*paths: str, lint: bool = False) -> list[str]:
    args = ["bash", str(_SCRIPT), "--list"]
    if lint:
        args.append("--lint")
    args += ["--paths", *paths]
    out = subprocess.run(args, cwd=_REPO, capture_output=True, text=True, check=True).stdout
    # A plan entry prints as "  N. <label>" then "       <command>".
    lines = out.splitlines()
    return [
        lines[i + 1].strip()
        for i, line in enumerate(lines[:-1])
        if line[:5].strip().rstrip(".").isdigit()
    ]


def _eval_words(command: str, runner: str) -> list[str]:
    """Eval ``command`` the way the script does, with its runner swapped for printf."""
    assert runner in command, command
    result = subprocess.run(
        ["bash", "-c", "set -u; eval \"printf '%s\\n' $ARGS\""],
        cwd=_REPO,
        env={"PATH": "/usr/bin:/bin", "ARGS": command.split(runner, 1)[1]},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def _command(plan: list[str], runner: str) -> str:
    matches = [c for c in plan if runner in c]
    assert len(matches) == 1, plan
    return matches[0]


_ROUTE = "frontend/src/routes/_layout/assets/$assetId.tsx"
_SPACE = "frontend/src/routes/a b/c d.tsx"
_GLOB = "frontend/src/routes/[x]*.tsx"
_SHELL = "frontend/src/$main.tsx"  # app-shell file: forces the import-graph path


def test_import_graph_plan_keeps_dollar_space_and_glob_paths():
    command = _command(
        _plan(_SHELL, _ROUTE, _SPACE, _GLOB), "vitest related --run --config vitest.config.ts "
    )
    words = _eval_words(command, "vitest related --run --config vitest.config.ts ")
    assert sorted(words) == sorted(
        p.removeprefix("frontend/") for p in (_SHELL, _ROUTE, _SPACE, _GLOB)
    )


def test_path_filter_plan_keeps_a_directory_with_a_space():
    path = "frontend/src/features/a b/x.tsx"
    command = _command(_plan(path), "--maxWorkers=35% ")
    assert _eval_words(command, "--maxWorkers=35% ") == ["src/features/a b"]


def test_eslint_plan_quotes_existing_dollar_route():
    route = Path(_REPO, _ROUTE)
    if not route.exists():
        pytest.skip(f"{_ROUTE} is not in this checkout")
    command = _command(_plan(_ROUTE, lint=True), "eslint --cache ")
    assert _eval_words(command, "eslint --cache ") == [_ROUTE.removeprefix("frontend/")]
