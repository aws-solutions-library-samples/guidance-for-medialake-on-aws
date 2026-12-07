"""check_prose_refs reads only tracked files.

Walking the filesystem pulled local virtualenvs into the identifier corpus (a 6.5 GB peak on a
machine that had run the tests) and let a doc cite a file that exists only in someone's checkout.
"""

from __future__ import annotations

import importlib.util
import pathlib
import subprocess

import pytest

SRC = pathlib.Path(__file__).resolve().parents[1] / "check_prose_refs.py"


def _git(repo: pathlib.Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def module(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "backend/src/demo").mkdir(parents=True)
    (repo / "backend/src/demo/handler.py").write_text("def tracked_function_name():\n    return 1\n")
    (repo / "infra/.venv/lib").mkdir(parents=True)
    (repo / "infra/.venv/lib/vendor.py").write_text("def only_in_a_virtualenv():\n    pass\n")
    (repo / "backend/src/demo/scratch.py").write_text("def untracked_helper_name():\n    pass\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "backend/src/demo/handler.py")
    spec = importlib.util.spec_from_file_location("check_prose_refs_under_test", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "REPO", repo)
    monkeypatch.setattr(mod, "_TRACKED", None)
    monkeypatch.setattr(mod, "_TRACKED_DIRS", None)
    monkeypatch.setattr(mod, "_SUFFIX_INDEX", None)
    return mod, repo


def test_identifiers_come_from_tracked_code_only(module):
    mod, _ = module
    names = mod._code_identifiers()
    assert "tracked_function_name" in names
    assert "only_in_a_virtualenv" not in names
    assert "untracked_helper_name" not in names


def test_a_path_resolves_only_when_tracked(module):
    mod, repo = module
    md = repo / "openwiki/domains/demo/concept.md"
    assert mod._resolve("backend/src/demo/handler.py", md) is not None
    assert mod._resolve("backend/src/demo", md) is not None  # a tracked directory
    assert mod._resolve("backend/src/demo/scratch.py", md) is None
    assert mod._resolve("infra/.venv/lib/vendor.py", md) is None


def test_a_camel_case_wire_name_matches_its_snake_case_field(module):
    mod, _ = module
    assert mod._snake("rotationType") == "rotation_type"
    assert mod._snake("stateMachineName") == "state_machine_name"
    assert mod._snake("already_snake") == "already_snake"
