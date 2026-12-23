"""Tests for the Lambda packaging lint's two import checks.

The script derives its repo root from its own location, so each test copies it into a
throwaway tree (``<tmp>/scripts/lint-lambda-packaging.py``) and runs it against that tree.
"""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "lint-lambda-packaging.py"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / SCRIPT.name)
    (tmp_path / "infra" / "constructs").mkdir(parents=True)
    (tmp_path / "backend" / "src").mkdir(parents=True)
    return tmp_path


def _lint(tree: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "lint_pkg_under_test", tree / "scripts" / SCRIPT.name
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _package(tree: Path, *parts: str) -> Path:
    directory = tree / "backend" / "src"
    for part in parts:
        directory = directory / part
        _write(directory / "__init__.py")
    return directory


def _deploy(tree: Path, handler: str) -> None:
    _write(tree / "infra" / "constructs" / "deploy.py", f'HANDLER = "{handler}"\n')


class TestRelativeHandlerImports:
    def test_flags_a_top_level_handler_with_a_bare_relative_import(self, tree: Path) -> None:
        directory = _package(tree, "dom", "api")
        _write(directory / "handler.py", "from .logic import run\n")
        _deploy(tree, "handler.handler")

        violations = _lint(tree).check_handler_relative_imports()

        assert len(violations) == 1
        assert "dom/api/handler.py:1" in violations[0]

    def test_accepts_the_absolute_import_with_a_relative_fallback(self, tree: Path) -> None:
        directory = _package(tree, "dom", "api")
        _write(
            directory / "handler.py",
            "try:\n    from logic import run\nexcept ImportError:\n    from .logic import run\n",
        )

        assert _lint(tree).check_handler_relative_imports() == []

    def test_accepts_a_handler_deployed_through_a_unique_package_path(self, tree: Path) -> None:
        directory = _package(tree, "dom", "runtime", "api")
        _write(directory / "handler.py", "from .deps import TABLE\nfrom ...errors import Boom\n")
        _deploy(tree, "runtime.api.handler.handler")

        assert _lint(tree).check_handler_relative_imports() == []

    def test_a_package_path_that_matches_two_handlers_exempts_neither(self, tree: Path) -> None:
        for domain in ("one", "two"):
            directory = _package(tree, domain, "api")
            _write(directory / "handler.py", "from .logic import run\n")
        _deploy(tree, "api.handler.handler")

        assert len(_lint(tree).check_handler_relative_imports()) == 2

    def test_a_package_path_through_a_directory_without_init_exempts_nothing(
        self, tree: Path
    ) -> None:
        directory = _package(tree, "dom", "runtime", "api")
        (directory.parent / "__init__.py").unlink()
        _write(directory / "handler.py", "from .deps import TABLE\n")
        _deploy(tree, "runtime.api.handler.handler")

        assert len(_lint(tree).check_handler_relative_imports()) == 1

    def test_a_flat_deploy_string_does_not_exempt_a_relative_import(self, tree: Path) -> None:
        directory = _package(tree, "dom", "runtime", "api")
        _write(directory / "handler.py", "from .deps import TABLE\n")
        _deploy(tree, "handler.handler")

        assert len(_lint(tree).check_handler_relative_imports()) == 1


class TestAncestorPackageImports:
    @staticmethod
    def _asset(tree: Path, body: str) -> Path:
        _write(
            tree / "infra" / "constructs" / "fn.py", 'ENTRY = dict(entry="backend/src/dom/api")\n'
        )
        directory = _package(tree, "dom", "api")
        return _write(directory / "handler.py", body)

    def test_flags_a_bare_import_through_an_ancestor_package(self, tree: Path) -> None:
        self._asset(tree, "from dom.api.routes import register\n")

        assert len(_lint(tree).check_ancestor_package_imports()) == 1

    def test_accepts_the_flat_import_with_a_package_fallback(self, tree: Path) -> None:
        self._asset(
            tree,
            "try:\n    from routes import register\nexcept ImportError:\n    from dom.api.routes import register\n",
        )

        assert _lint(tree).check_ancestor_package_imports() == []

    def test_accepts_the_package_import_with_a_flat_fallback(self, tree: Path) -> None:
        self._asset(
            tree,
            "try:\n    from dom.api.routes import register\nexcept ImportError:\n    from routes import register\n",
        )

        assert _lint(tree).check_ancestor_package_imports() == []

    def test_flags_a_try_body_whose_except_arm_imports_nothing(self, tree: Path) -> None:
        self._asset(
            tree,
            "try:\n    from dom.api.routes import register\nexcept ImportError:\n    register = None\n",
        )

        assert len(_lint(tree).check_ancestor_package_imports()) == 1
