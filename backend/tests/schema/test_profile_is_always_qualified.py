"""The word "profile" is never bare, and the rule is enforceable.

Media Lake had **two** unrelated things called a profile: a **SchemaProfile** (since removed
with the composition model) and a **SearchProfile** (which fields a surface enables, with what
weights). The qualifier rule stays so a bare profile type cannot come back unqualified.

The design rejected renaming either one and chose to **qualify everywhere** instead. This
file is why that choice is enforceable rather than aspirational: it pins the current
state *and* proves the checker fires, because a lint rule that cannot fail reads as
coverage while protecting nothing.

The failure being prevented is not a crash. It is a reviewer approving a change to the
wrong profile because the identifier did not say which — and the two are close enough
in shape (both carry an id, a tenant, a revision and a status) that the diff looks
right either way.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_CHECKER = _REPO / "scripts/pre-commit/check-profile-qualified.py"


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_profile_qualified", _CHECKER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Registered before exec so the module can reference itself during import.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def checker():
    return _load_checker()


class TestTheCheckerExists:
    def test_the_script_is_present_and_executable(self) -> None:
        assert _CHECKER.is_file()
        assert _CHECKER.stat().st_mode & 0o111, "not executable; pre-commit runs it directly"

    def test_it_is_registered_as_a_pre_commit_hook(self) -> None:
        """Otherwise the rule only holds for whoever remembers to run it."""
        config = (_REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        assert "check-profile-qualified.py" in config


class TestTheRuleHoldsToday:
    def test_the_backend_has_no_bare_profile_type(self) -> None:
        result = subprocess.run(
            [sys.executable, str(_CHECKER)],
            capture_output=True,
            text=True,
            cwd=_REPO,
        )
        assert result.returncode == 0, result.stderr

    def test_the_search_profile_exists_and_the_schema_profile_is_gone(self) -> None:
        """The rule would be trivially satisfiable if no type were there. The schema service
        no longer has profiles, so only the search one is left to qualify."""
        search = (_REPO / "backend/src/search/domain/profile.py").read_text(encoding="utf-8")
        schema = (_REPO / "backend/src/schema/domain/records.py").read_text(encoding="utf-8")
        assert "class SearchProfile" in search
        assert "class SchemaProfile" not in schema


class TestTheCheckerWouldActuallyFire:
    """A rule that cannot fail is worse than no rule — it reads as coverage."""

    @pytest.mark.parametrize(
        "source",
        [
            "class Profile:\n    pass\n",
            "class ProfileRecord:\n    pass\n",
            "from domain.thing import Profile\n",
            "def f(p: Profile) -> None: ...\n",
            "def f() -> Profile: ...\n",
            'def f() -> "Profile": ...\n',
            "x: Profile = None\n",
            "def f(p: list[Profile]) -> None: ...\n",
        ],
        ids=[
            "class",
            "class-suffixed",
            "import",
            "parameter",
            "return",
            "string-return",
            "annotated-assign",
            "inside-subscript",
        ],
    )
    def test_a_bare_profile_is_caught(self, checker, tmp_path: Path, source: str) -> None:
        offender = tmp_path / "offender.py"
        offender.write_text(source, encoding="utf-8")
        assert checker.check_file(offender), f"not caught: {source!r}"

    @pytest.mark.parametrize(
        "source",
        [
            "class SearchProfile:\n    pass\n",
            "class SchemaProfile:\n    pass\n",
            "from domain.records import SchemaProfile\n",
            "def f(p: SearchProfile) -> None: ...\n",
            "def f() -> SchemaProfile: ...\n",
            "class TenantSearchProfile:\n    pass\n",
            "profile = build()\n",
            "def f(profile) -> None: ...\n",
        ],
        ids=[
            "search",
            "schema",
            "import",
            "parameter",
            "return",
            "prefixed",
            "local-variable",
            "unannotated-parameter",
        ],
    )
    def test_a_qualified_or_irrelevant_name_is_allowed(
        self, checker, tmp_path: Path, source: str
    ) -> None:
        allowed = tmp_path / "allowed.py"
        allowed.write_text(source, encoding="utf-8")
        assert checker.check_file(allowed) == [], f"false positive: {source!r}"

    def test_an_aliased_import_is_allowed_because_the_bound_name_is_clear(
        self, checker, tmp_path: Path
    ) -> None:
        """`import Profile as SearchProfile` — the rest of the file reads the alias."""
        path = tmp_path / "aliased.py"
        path.write_text("from x import Profile as SearchProfile\n", encoding="utf-8")
        assert checker.check_file(path) == []

    def test_local_names_are_deliberately_not_flagged(self, checker, tmp_path: Path) -> None:
        """A variable called `profile` inside `search/domain/profile.py` is unambiguous
        from its module, and flagging it would make the rule noisy enough to disable —
        which costs more than it saves."""
        path = tmp_path / "locals.py"
        path.write_text(
            'def build():\n    profile = {"id": 1}\n    return profile["id"]\n',
            encoding="utf-8",
        )
        assert checker.check_file(path) == []

    def test_the_message_names_both_alternatives(self, checker, tmp_path: Path) -> None:
        """So the fix is in the error, not in a doc the author has to go find."""
        path = tmp_path / "offender.py"
        path.write_text("class Profile:\n    pass\n", encoding="utf-8")
        message = checker.check_file(path)[0]
        assert "SchemaProfile" in message
        assert "SearchProfile" in message

    def test_third_party_trees_are_skipped(self, checker) -> None:
        """A vendored `werkzeug` imports `cProfile.Profile`. A third party's naming is
        not ours to fix, and a rule that fails on it would be turned off."""
        assert {".venv", "site-packages", "node_modules"} <= checker._EXCLUDED_PARTS

    def test_a_syntax_error_is_not_reported_as_a_violation(self, checker, tmp_path: Path) -> None:
        """Otherwise the rule blames itself for an unrelated broken file."""
        path = tmp_path / "broken.py"
        path.write_text("def (:\n", encoding="utf-8")
        assert checker.check_file(path) == []
