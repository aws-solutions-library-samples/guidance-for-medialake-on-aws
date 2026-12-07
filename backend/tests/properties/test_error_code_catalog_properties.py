"""Property-based tests for Error Code Catalog Completeness.

Error Code Catalog Completeness — for any exception class
inheriting ``MediaLakeError``, its ``error_code`` attribute SHALL be a member
of the ErrorCodeCatalog, and a corresponding entry SHALL exist in the
TypeScript ``ErrorCode`` const.

"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Resolve repo root and key file paths
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_SCRIPTS_DIR = _REPO_ROOT / "scripts"

_TS_ERROR_CODES_FILE = _REPO_ROOT / "frontend/src/shared/api/errorCodes.ts"


# ---------------------------------------------------------------------------
# Import extract_error_codes from the generation script
# ---------------------------------------------------------------------------


def _load_generate_module():
    """Dynamically load ``scripts/generate-error-codes.py`` as a module."""
    script_path = _SCRIPTS_DIR / "generate-error-codes.py"
    if not script_path.exists():
        pytest.skip(f"Script not found: {script_path}")

    spec = importlib.util.spec_from_file_location(
        "generate_error_codes",
        str(script_path),
        submodule_search_locations=[],
    )
    module = importlib.util.module_from_spec(spec)
    # Register the module so dataclass decorator can resolve __module__
    sys.modules["generate_error_codes"] = module
    spec.loader.exec_module(module)
    return module


_gen_module = _load_generate_module()
extract_error_codes = _gen_module.extract_error_codes
extract_constant_codes = _gen_module.extract_constant_codes
#: The files the generator scans, read from the generator itself so a source it gains
#: (the pipeline state routes' PIPE_STATE_* codes) is checked here too. The constants
#: catalog is read from the first, shared_utilities/exceptions.py.
_EXCEPTION_FILES: list[tuple[Path, str]] = list(_gen_module.EXCEPTION_FILES)


# ---------------------------------------------------------------------------
# Collect all Python error codes via the generation script's AST extractor
# ---------------------------------------------------------------------------


def _collect_python_error_codes() -> dict[str, str]:
    """Return ``{error_code: class_name}`` for every code Python declares.

    Reads **both** sources the generator reads: the exception classes, and the
    ``ErrorCodes`` constant catalog. The catalog holds 26 codes no class declares — among
    them ``INVALID_TOKEN``, ``INVALID_API_KEY`` and ``CIRCUIT_BREAKER_OPEN`` — and any of
    them can reach an error envelope by being passed to ``MediaLakeError(error_code=...)``.
    Asserting parity against classes alone declared the TypeScript catalog complete while
    it was missing a quarter of the vocabulary, which is how a hand-maintained duplicate
    came to exist in the frontend and then drift.
    """
    codes: dict[str, str] = {}
    for file_path, source_label in _EXCEPTION_FILES:
        if not file_path.exists():
            continue
        entries = extract_error_codes(file_path, source_label)
        for entry in entries:
            if entry.error_code not in codes:
                codes[entry.error_code] = entry.class_name

    # After the classes, so a code declared both ways keeps its class name.
    constants_file, constants_label = _EXCEPTION_FILES[0]
    if constants_file.exists():
        for entry in extract_constant_codes(constants_file, constants_label):
            if entry.error_code not in codes:
                codes[entry.error_code] = entry.class_name
    return codes


# ---------------------------------------------------------------------------
# Parse TypeScript ErrorCode const to extract defined codes
# ---------------------------------------------------------------------------


def _parse_typescript_error_codes() -> set[str]:
    """Parse ``errorCodes.ts`` and return the set of error code keys."""
    if not _TS_ERROR_CODES_FILE.exists():
        pytest.skip(f"TypeScript file not found: {_TS_ERROR_CODES_FILE}")

    content = _TS_ERROR_CODES_FILE.read_text(encoding="utf-8")
    # Match lines like:  VALIDATION_ERROR: 'VALIDATION_ERROR',
    pattern = re.compile(r"^\s+([A-Z][A-Z0-9_]+)\s*:\s*'([A-Z][A-Z0-9_]+)'", re.MULTILINE)
    codes: set[str] = set()
    for match in pattern.finditer(content):
        key, _value = match.group(1), match.group(2)
        # The key and value should match (self-referencing const)
        codes.add(key)
    return codes


# ---------------------------------------------------------------------------
# Fixtures — computed once per session
# ---------------------------------------------------------------------------

_PYTHON_ERROR_CODES: dict[str, str] = _collect_python_error_codes()
_TS_ERROR_CODES: set[str] = _parse_typescript_error_codes()


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestErrorCodeCatalogCompleteness:
    """Error Code Catalog Completeness."""

    def test_python_error_codes_are_non_empty(self):
        """Sanity check: the extractor found error codes in Python sources."""
        assert len(_PYTHON_ERROR_CODES) > 0, "No error codes extracted from Python exception files"

    def test_typescript_error_codes_are_non_empty(self):
        """Sanity check: the TypeScript file contains error codes."""
        assert len(_TS_ERROR_CODES) > 0, "No error codes parsed from TypeScript errorCodes.ts"

    @pytest.mark.parametrize(
        "error_code,class_name",
        list(_PYTHON_ERROR_CODES.items()),
        ids=list(_PYTHON_ERROR_CODES.keys()),
    )
    def test_every_python_error_code_exists_in_typescript(self, error_code: str, class_name: str):
        """

        Every Python exception error_code has a corresponding entry in the
        TypeScript ``ErrorCode`` const.
        """
        assert error_code in _TS_ERROR_CODES, (
            f"Python exception {class_name} has error_code='{error_code}' "
            f"but no matching entry exists in frontend/src/shared/api/errorCodes.ts. "
            f"Run 'python scripts/generate-error-codes.py' to regenerate."
        )

    @pytest.mark.parametrize(
        "ts_code",
        sorted(_TS_ERROR_CODES),
        ids=sorted(_TS_ERROR_CODES),
    )
    def test_every_typescript_error_code_exists_in_python(self, ts_code: str):
        """

        Every TypeScript ErrorCode entry has a corresponding Python exception
        class with that error_code.
        """
        assert ts_code in _PYTHON_ERROR_CODES, (
            f"TypeScript ErrorCode contains '{ts_code}' but no Python exception "
            f"class defines error_code='{ts_code}'. The TypeScript file may be "
            f"out of sync — run 'python scripts/generate-error-codes.py' to regenerate."
        )

    @settings(max_examples=50, deadline=None)
    @given(
        subset_indices=st.lists(st.integers(min_value=0, max_value=100), min_size=1, max_size=10)
    )
    def test_arbitrary_subset_of_catalog_has_typescript_entries(self, subset_indices: list[int]):
        """

        For any arbitrary subset of the Python error code catalog, every code
        in the subset has a corresponding TypeScript entry.
        """
        all_codes = list(_PYTHON_ERROR_CODES.keys())
        if not all_codes:
            return

        # Map arbitrary indices to valid catalog positions
        selected = {all_codes[idx % len(all_codes)] for idx in subset_indices}

        for code in selected:
            assert code in _TS_ERROR_CODES, (
                f"Error code '{code}' from Python catalog missing in TypeScript ErrorCode const"
            )
