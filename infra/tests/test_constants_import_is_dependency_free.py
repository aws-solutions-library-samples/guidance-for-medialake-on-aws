"""``infra.constants`` must be importable by a BARE interpreter.

Not a style preference: deploy-time builds have read constants on CodeBuild images with
nothing pip-installed (the ONNX artifact build did, until task 4.4 made every model a
runtime model). Keeping ``constants`` importable that way keeps that option open, so
anything it imports at module scope has to be either stdlib or vendored in this tree.

This existed as an implicit contract and was broken by making the invocation mapping
loaders import ``shared_utilities.invocation_index``: that executes the layer's package
``__init__``, which re-exports modules importing ``aws_lambda_powertools`` and ``boto3``.
Infra's own virtualenv has both, so tests and synth passed; the CodeBuild build failed with
``exit status 1`` and no traceback surviving the stack rollback.

Asserted in a SUBPROCESS with a stripped environment, because the failure is invisible from
inside a process that has already imported the packages in question.
"""

from __future__ import annotations

import os
import subprocess
import sys
import venv
from pathlib import Path

import pytest

_INFRA = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def bare_python(tmp_path_factory: pytest.TempPathFactory) -> str:
    """An interpreter with no third-party packages, like the CodeBuild image."""
    env_dir = tmp_path_factory.mktemp("bare-venv") / "venv"
    # Symlink the interpreter, as ``python -m venv`` does on POSIX. A copied binary
    # breaks on a relocatable build (uv's python-build-standalone on macOS), which
    # loads ``@rpath/libpython3.X.dylib`` relative to the binary's own directory.
    venv.create(env_dir, with_pip=False, system_site_packages=False, symlinks=os.name != "nt")
    candidate = env_dir / "bin" / "python"
    if not candidate.exists():  # pragma: no cover - windows
        candidate = env_dir / "Scripts" / "python.exe"
    return str(candidate)


def _run(bare_python: str, code: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PYTHONPATH": str(_INFRA),
        "PATH": os.environ.get("PATH", ""),
        # No AWS or virtualenv leakage.
        "HOME": os.environ.get("HOME", "/tmp"),
    }
    return subprocess.run(
        [bare_python, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
        check=False,
    )


class TestConstantsImportsOnABareInterpreter:
    def test_a_constant_is_readable(self, bare_python: str) -> None:
        result = _run(
            bare_python,
            "from constants import ModelRuntime; print(ModelRuntime.name('images', 'dev', 'ml'))",
        )
        assert result.returncode == 0, f"stderr:\n{result.stderr}"
        assert result.stdout.strip() == "ml-dev-modelctl-images"

    def test_importing_constants_pulls_in_no_third_party_packages(self, bare_python: str) -> None:
        """Names the offender when it regresses, rather than only failing to import.

        A bare ``ModuleNotFoundError`` from inside an ``exec_module`` frame says nothing
        about which constant dragged the dependency in.
        """
        result = _run(
            bare_python,
            "import sys; import constants; "
            "bad = sorted(m for m in sys.modules "
            "if m.split('.')[0] in {'aws_lambda_powertools','boto3','botocore','pydantic','aws_cdk'}); "
            "print('OFFENDERS:' + ','.join(bad))",
        )
        assert result.returncode == 0, f"stderr:\n{result.stderr}"
        offenders = result.stdout.strip().removeprefix("OFFENDERS:")
        assert offenders == "", f"constants must not import: {offenders}"

    def test_the_shared_utilities_package_init_is_not_executed(self, bare_python: str) -> None:
        """The layer's submodules are read via a minimal stand-in package.

        If the real ``__init__`` ran, ``api_helpers`` would be an attribute of it — and
        importing that is what drags in powertools.
        """
        result = _run(
            bare_python,
            "import sys, constants; "
            "m = sys.modules.get('shared_utilities'); "
            "print('REAL' if m is not None and hasattr(m, 'api_helpers') else 'STUB_OR_ABSENT')",
        )
        assert result.returncode == 0, f"stderr:\n{result.stderr}"
        assert result.stdout.strip() == "STUB_OR_ABSENT"

    def test_the_invocation_mappings_are_still_loaded(self, bare_python: str) -> None:
        """The stand-in must not silently skip the thing it exists to enable — the
        mappings have to be genuinely readable, not absent."""
        result = _run(
            bare_python,
            "from constants import OpenSearch as O; "
            "print(O.MODEL_INVOCATIONS_PATTERN, O.AGENT_INVOCATIONS_PATTERN)",
        )
        assert result.returncode == 0, f"stderr:\n{result.stderr}"
        assert result.stdout.split() == ["ml-model-invocations-*", "ml-agent-invocations-*"]

    def test_the_cold_schemas_are_still_loaded(self, bare_python: str) -> None:
        result = _run(
            bare_python,
            "from constants import ColdTier as C; "
            "print(len(C.MODELS_INVOCATIONS_COLUMN_TYPES), len(C.AGENT_INVOCATIONS_COLUMN_TYPES))",
        )
        assert result.returncode == 0, f"stderr:\n{result.stderr}"
        assert result.stdout.split() == ["22", "22"]


def test_the_stand_in_does_not_outlive_the_load() -> None:
    """Leaving it registered poisons every later import of the REAL package.

    `from shared_utilities import get_current_context` fails with "unknown location"
    against the stub, which has no contents. Not hypothetical: it broke
    tests/unit/test_shared_utilities_request_context.py on the first attempt, and only when
    the whole suite ran in one process - alone, that test imports the real package first.
    """
    import constants  # noqa: F401, PLC0415 - the import under test

    module = sys.modules.get("shared_utilities")
    # Either absent, or the real package with contents. Never a contentless stub.
    assert module is None or hasattr(module, "get_current_context")


def test_the_real_package_still_imports_after_constants() -> None:
    """The end state the broken version got wrong."""
    from shared_utilities import get_current_context  # noqa: PLC0415

    import constants  # noqa: F401, PLC0415

    assert callable(get_current_context)
