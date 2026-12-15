"""Guardrail: the collection access module and the projection reader each have one source
and one byte-identical copy.

The custom authorizer is bundled with ``Code.from_asset()`` and cannot import the
shared-utilities layer, so ``backend/src/auth/custom_authorizer/collection_access.py``
is a copy of ``layers/shared-utilities/python/shared_utilities/collection_access.py``.
Unlike ``permissions.py``, whose docstrings differ, this module is copied whole: the
decision rule is the thing that must not drift. Edit the layer file, then copy it.

The tenant settings reader (``tenant_settings.py``) is copied the same way.

The projection reader (``authz_projection_reader.py`` and the authorizer's
``projection_reader.py``) follows the same rule: the WebSocket subscribe check and the
access-drop worker import the layer's copy, the authorizer bundles its own, and what both
read and how they order the rows must not differ.
"""

from __future__ import annotations

import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_SHARED = REPO_ROOT / "layers/shared-utilities/python/shared_utilities/collection_access.py"
_AUTHORIZER = REPO_ROOT / "backend/src/auth/custom_authorizer/collection_access.py"
_FIXTURES = REPO_ROOT / "contracts/auth/collection-access.cases.json"


def test_both_copies_and_the_fixture_file_exist() -> None:
    for path in (_SHARED, _AUTHORIZER, _FIXTURES):
        assert path.is_file(), f"missing: {path}"


def test_copies_are_byte_identical() -> None:
    assert _SHARED.read_bytes() == _AUTHORIZER.read_bytes(), (
        "collection_access.py drifted. Edit the layer file and copy it over:\n"
        f"  cp {_SHARED.relative_to(REPO_ROOT)} {_AUTHORIZER.relative_to(REPO_ROOT)}"
    )


_READER_SHARED = (
    REPO_ROOT / "layers/shared-utilities/python/shared_utilities/authz_projection_reader.py"
)
_READER_AUTHORIZER = REPO_ROOT / "backend/src/auth/custom_authorizer/projection_reader.py"


def test_both_reader_copies_exist() -> None:
    for path in (_READER_SHARED, _READER_AUTHORIZER):
        assert path.is_file(), f"missing: {path}"


def test_reader_copies_are_byte_identical() -> None:
    assert _READER_SHARED.read_bytes() == _READER_AUTHORIZER.read_bytes(), (
        "the projection reader drifted. Edit the layer file and copy it over:\n"
        f"  cp {_READER_SHARED.relative_to(REPO_ROOT)} {_READER_AUTHORIZER.relative_to(REPO_ROOT)}"
    )


_SETTINGS_SHARED = REPO_ROOT / "layers/shared-utilities/python/shared_utilities/tenant_settings.py"
_SETTINGS_AUTHORIZER = REPO_ROOT / "backend/src/auth/custom_authorizer/tenant_settings.py"


def test_tenant_settings_copies_exist_and_are_byte_identical() -> None:
    """The authorizer, the WebSocket check and Collections read the setting the same way."""
    for path in (_SETTINGS_SHARED, _SETTINGS_AUTHORIZER):
        assert path.is_file(), f"missing: {path}"
    assert _SETTINGS_SHARED.read_bytes() == _SETTINGS_AUTHORIZER.read_bytes(), (
        "tenant_settings.py drifted. Edit the layer file and copy it over:\n"
        f"  cp {_SETTINGS_SHARED.relative_to(REPO_ROOT)} "
        f"{_SETTINGS_AUTHORIZER.relative_to(REPO_ROOT)}"
    )
