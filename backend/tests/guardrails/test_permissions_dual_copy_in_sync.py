"""Guardrail: the capability grammar has ONE canonical
source, even though it lives in two physical files.

The custom authorizer is bundled via ``Code.from_asset()`` and cannot import the
shared-utilities Lambda layer, so it carries a **standalone copy** of the
grammar at ``backend/src/auth/custom_authorizer/permissions.py``. That copy MUST
stay byte-for-byte identical to the shared source
(``layers/shared-utilities/python/shared_utilities/permissions.py``) on the parts
that define the grammar — the ``SCHEMA_VERSION`` and the ``ACTIONS`` / ``RESOURCES``
catalogs — or the two will silently drift and a capability accepted by one plane
(pre-token minting) could be rejected by the other (route enforcement). That
class of drift is exactly the retro A-5 rationale: a single denied/over-granted
route across every service.

This test loads both modules and asserts the catalog content is identical. It
does NOT require the module docstrings to match (they intentionally differ — the
authorizer copy explains why it exists), only the security-relevant data +
version. If you register a new capability, add it to BOTH files; this guardrail
fails until you do.
"""

from __future__ import annotations

import importlib.util
import pathlib
from types import ModuleType

# This file lives at backend/tests/guardrails/test_permissions_dual_copy_in_sync.py,
# so parents[3] is the repository root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

_SHARED_COPY = REPO_ROOT / "layers/shared-utilities/python/shared_utilities/permissions.py"
_AUTHORIZER_COPY = REPO_ROOT / "backend/src/auth/custom_authorizer/permissions.py"

# Catalog symbols that constitute the canonical grammar. Every one of these must
# be identical across the two copies.
_CATALOG_NAMES: tuple[str, ...] = (
    "SCHEMA_VERSION",
    "CRUD_ACTIONS",
    "LIFECYCLE_ACTIONS",
    "EXECUTION_ACTIONS",
    "MEMBERSHIP_ACTIONS",
    "ADMIN_ACTIONS",
    "CONTENT_ACTIONS",
    "CONNECTOR_ACTIONS",
    "AUDIT_ACTIONS",
    "MODEL_ACTIONS",
    # REVIEW_ACTIONS and PRIVACY_ACTIONS were missing from this tuple while being
    # present in both copies — the ``ACTIONS`` union check caught any net drift,
    # but a compensating edit (a verb moved from one group to the other) would
    # have passed. Every group that feeds ``ACTIONS`` belongs here.
    "REVIEW_ACTIONS",
    "PRIVACY_ACTIONS",
    "REGISTRATION_ACTIONS",
    "WILDCARD_ACTIONS",
    "ACTIONS",
    "RESOURCES",
)


def _load(name: str, path: pathlib.Path) -> ModuleType:
    """Import a permissions module directly from its file path (no sys.path)."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_both_copies_exist() -> None:
    """Catch a rename/move that would void the guardrail."""
    assert _SHARED_COPY.is_file(), f"shared grammar source missing: {_SHARED_COPY}"
    assert _AUTHORIZER_COPY.is_file(), f"authorizer grammar copy missing: {_AUTHORIZER_COPY}"


def test_catalog_content_is_byte_identical() -> None:
    """The canonical catalog + SCHEMA_VERSION must match across both copies.

    Validates: a single shared, versioned schema, and that the
    two grammar copies MUST agree (a guardrail MUST fail on drift).
    """
    shared = _load("shared_permissions_copy", _SHARED_COPY)
    authorizer = _load("authorizer_permissions_copy", _AUTHORIZER_COPY)

    mismatches: list[str] = []
    for symbol in _CATALOG_NAMES:
        shared_val = getattr(shared, symbol, "<missing>")
        authorizer_val = getattr(authorizer, symbol, "<missing>")
        if shared_val != authorizer_val:
            mismatches.append(f"  {symbol}: shared={shared_val!r} authorizer={authorizer_val!r}")

    assert not mismatches, (
        "Capability grammar drift between the shared layer and the authorizer "
        "copy. Register the change in BOTH files:\n"
        f"  shared:     {_SHARED_COPY.relative_to(REPO_ROOT)}\n"
        f"  authorizer: {_AUTHORIZER_COPY.relative_to(REPO_ROOT)}\n" + "\n".join(mismatches)
    )


def test_grammar_functions_present_in_both() -> None:
    """Both copies must expose the same grammar functions (shape parity).

    Validates: a single canonical grammar. Guards against one
    copy gaining/losing a helper that changes matching behaviour on one plane.
    """
    shared = _load("shared_permissions_copy_fns", _SHARED_COPY)
    authorizer = _load("authorizer_permissions_copy_fns", _AUTHORIZER_COPY)

    for fn_name in (
        "parse_permission",
        "matches_resource",
        "permission_granted",
        "normalize_scopes",
    ):
        assert callable(getattr(shared, fn_name, None)), f"shared missing {fn_name}"
        assert callable(getattr(authorizer, fn_name, None)), f"authorizer missing {fn_name}"
