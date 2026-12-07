"""Guardrail: no ``*:*`` shortcut, no ``is_admin`` as a
platform grant.

The platform carve-out lives in exactly ONE place — the
``permission_granted`` matcher. Every permission-check consumer must route
through it; none may keep a private ``if "*:*" in perms: return True`` shortcut
(which would grant a tenant super-admin platform authority), and no platform-plane
gate may admit a caller off the retired ``is_admin`` flag.

    "None of them may keep a private ``if "*:*" in perms: return True`` shortcut."
    "Retired: the ``is_admin`` flag on ``RequestContext`` … replaced by explicit
     ``permission_granted`` scope checks."
    "the carve-out holds inside the engine and cannot be bypassed by any
     principal attribute"

This is an AST source-scan (mirroring ``test_no_unscoped_tenant_scan.py`` /
``test_no_allow_by_default_authz.py``) with an explicit allowlist and a
test-of-the-test so it cannot pass vacuously.

Two detectors:

1. **No ``*:*`` return-true shortcut** — in the shared-utilities permission
   surfaces (``request_context.py``, ``jwt_claims.py``, ``auth_utils.py``): a
   function that returns ``True`` gated on a ``"*:*"`` literal test (e.g.
   ``if "*:*" in perms: return True`` or ``return "*:*" in perms``) is FAILED.
   The carve-out must not be re-bypassed by a hand-rolled admin shortcut.

2. **No ``is_admin`` as a platform grant** — under ``backend/src/platform_ops/``:
   a real ``<...>.is_admin`` attribute READ in code (not comments/docstrings) is
   FAILED unless it is on :data:`_ALLOWED_IS_ADMIN_USES`. Platform-plane access
   must be decided by ``has_any_permission`` / ``can_mutate`` (which route through
   the matcher), never by the tenant-derived ``is_admin`` flag. The allowlist
   exists for legitimate non-authorization ``is_admin`` reads (tenant-admin UI
   gating that is NOT a platform check); it is empty today because the platform
   console gate was migrated to explicit scope checks.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

# This file lives at backend/tests/guardrails/… so parents[3] is the repo root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

# The shared-utilities permission surfaces that must NOT keep a private shortcut.
_PERMISSION_SURFACE_FILES: tuple[str, ...] = (
    "layers/shared-utilities/python/shared_utilities/request_context.py",
    "layers/shared-utilities/python/shared_utilities/jwt_claims.py",
    "layers/shared-utilities/python/shared_utilities/auth_utils.py",
)

# Every Python file under the platform-ops (Platform Console) surface.
_PLATFORM_OPS_GLOB = "backend/src/platform_ops/**/*.py"

# Legitimate, non-platform ``is_admin`` reads under platform_ops — keyed by
# repo-relative POSIX path. Empty today: the console gate (auth.py) and the
# cross-tenant Neptune check were migrated to explicit platform-scope checks,
# so no code path under platform_ops reads ``is_admin`` as authority.
# A future legitimate tenant-admin/self read (NOT a platform grant) may be added
# here WITH a rationale — a platform grant off ``is_admin`` must never be.
_ALLOWED_IS_ADMIN_USES: frozenset[str] = frozenset()


# ---------------------------------------------------------------------------
# Detector 1 — the "*:*" return-True shortcut
# ---------------------------------------------------------------------------


def _subtree_has_star_star(node: ast.AST) -> bool:
    """True if ``node``'s subtree contains a ``"*:*"`` string literal."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and sub.value == "*:*":
            return True
    return False


def _returns_true(node: ast.AST) -> bool:
    """True if ``node`` (or its body) contains a bare ``return True``."""
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Return)
            and isinstance(sub.value, ast.Constant)
            and sub.value.value is True
        ):
            return True
    return False


def _star_shortcut_violations(source: str, filename: str = "<test>") -> list[tuple[int, str]]:
    """Return (lineno, desc) for ``*:*``-gated return-True shortcuts.

    Flags two shapes:
      * ``if <... "*:*" ...>: return True`` — an if whose test references
        ``"*:*"`` and whose body returns True.
      * ``return <... "*:*" ...>`` — directly returning a ``"*:*"`` membership
        test (e.g. ``return "*:*" in perms``).
    """
    tree = ast.parse(source, filename=filename)
    violations: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.If) and _subtree_has_star_star(node.test):
            # Only the direct body (the "then" of this if) matters for the shortcut.
            if any(_returns_true(stmt) for stmt in node.body):
                violations.append(
                    (
                        node.lineno,
                        'forbidden ``if "*:*" ...: return True`` shortcut — route '
                        "through permission_granted instead",
                    )
                )
        elif isinstance(node, ast.Return) and node.value is not None:
            # ``return "*:*" in perms`` (or any expr embedding the "*:*" test).
            if _subtree_has_star_star(node.value):
                violations.append(
                    (
                        node.lineno,
                        'forbidden ``return <"*:*" test>`` shortcut — route through '
                        "permission_granted instead",
                    )
                )

    return violations


# ---------------------------------------------------------------------------
# Detector 2 — is_admin as a platform grant under platform_ops
# ---------------------------------------------------------------------------


def _is_admin_read_violations(source: str, filename: str = "<test>") -> list[tuple[int, str]]:
    """Return (lineno, desc) for every ``<...>.is_admin`` attribute READ in code.

    Comments and docstrings are not attribute nodes, so mentioning ``is_admin``
    in prose does not trip this. A genuine ``ctx.is_admin`` read (the platform
    bypass) does.
    """
    tree = ast.parse(source, filename=filename)
    violations: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "is_admin":
            violations.append(
                (
                    node.lineno,
                    "``is_admin`` read on a platform-plane surface — gate on an "
                    "explicit platform scope (has_any_permission / can_mutate) instead",
                )
            )
    return violations


def _platform_ops_files() -> list[pathlib.Path]:
    return sorted(REPO_ROOT.glob(_PLATFORM_OPS_GLOB))


PLATFORM_OPS_FILES: list[pathlib.Path] = _platform_ops_files()


# ---------------------------------------------------------------------------
# The guardrail proper
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rel", _PERMISSION_SURFACE_FILES)
def test_no_star_star_shortcut_in_permission_surfaces(rel: str) -> None:
    """No shared-utilities permission surface keeps a ``*:*`` return-True shortcut.

    Validates: the carve-out lives only in the matcher.
    """
    path = REPO_ROOT / rel
    assert path.is_file(), f"permission surface {rel!r} not found (renamed? update the list)"
    violations = _star_shortcut_violations(path.read_text(encoding="utf-8"), str(path))
    assert not violations, (
        f"{rel}: found a forbidden ``*:*`` shortcut. The platform carve-out "
        f"must be enforced ONLY by permission_granted; delegate to it instead of a "
        f"hand-rolled admin shortcut.\n"
        + "\n".join(f"  line {lineno}: {desc}" for lineno, desc in violations)
    )


@pytest.mark.parametrize(
    "ops_file",
    PLATFORM_OPS_FILES,
    ids=lambda p: str(p.relative_to(REPO_ROOT)),
)
def test_no_is_admin_platform_grant(ops_file: pathlib.Path) -> None:
    """No platform_ops file reads ``is_admin`` as authority (unless allowlisted).

    Validates: ``is_admin`` is retired as a platform grant.
    """
    rel = ops_file.relative_to(REPO_ROOT).as_posix()
    violations = _is_admin_read_violations(ops_file.read_text(encoding="utf-8"), str(ops_file))

    if rel in _ALLOWED_IS_ADMIN_USES:
        return

    assert not violations, (
        f"{rel}: found an ``is_admin`` read on a platform-plane surface. A tenant "
        f"``*:*`` sets ``is_admin=True``, so gating platform access on it re-opens the "
        f"carve-out. Gate on an explicit platform scope "
        f"(has_any_permission(*_PLATFORM_CONSOLE_*) / can_mutate), or — only for a "
        f"legitimate NON-platform (tenant-admin/self) read — add {rel!r} to "
        f"_ALLOWED_IS_ADMIN_USES with a rationale.\n"
        + "\n".join(f"  line {lineno}: {desc}" for lineno, desc in violations)
    )


# ---------------------------------------------------------------------------
# Sanity: the scans are actually looking at something (no vacuous pass).
# ---------------------------------------------------------------------------


def test_permission_surface_files_exist() -> None:
    """All three permission-surface files exist (catch a rename voiding the scan)."""
    for rel in _PERMISSION_SURFACE_FILES:
        assert (REPO_ROOT / rel).is_file(), f"permission surface {rel!r} missing"


def test_platform_ops_files_discovered() -> None:
    """The platform_ops glob found files (guards against a vacuous pass)."""
    assert PLATFORM_OPS_FILES, "no platform_ops files discovered — the glob may be broken"


def test_allowlisted_is_admin_files_exist() -> None:
    """Every allowlisted is_admin file must exist (keep the allowlist honest)."""
    for rel in _ALLOWED_IS_ADMIN_USES:
        assert (REPO_ROOT / rel).is_file(), (
            f"allowlisted is_admin file {rel!r} not found — update _ALLOWED_IS_ADMIN_USES"
        )


# ---------------------------------------------------------------------------
# Test-of-the-test — the detectors have teeth AND do not over-fire.
# ---------------------------------------------------------------------------


def test_detector_flags_if_star_star_return_true() -> None:
    """A synthetic ``if "*:*" in perms: return True`` is flagged (positive control).

    Validates: detector 1 has teeth.
    """
    src = (
        "def has_permission(self, perm):\n"
        '    if "*:*" in self.permissions:\n'
        "        return True\n"
        "    return perm in self.permissions\n"
    )
    violations = _star_shortcut_violations(src)
    assert violations, "detector failed to flag the classic *:* return-True shortcut"
    assert violations[0][0] == 2


def test_detector_flags_return_star_star_membership() -> None:
    """A synthetic ``return "*:*" in perms`` is flagged.

    Validates: detector 1 covers the direct-return shape.
    """
    src = 'def is_admin(self):\n    return "*:*" in self.permissions\n'
    violations = _star_shortcut_violations(src)
    assert violations, 'detector failed to flag ``return "*:*" in perms``'


def test_detector_ignores_delegation_to_matcher() -> None:
    """The real (fixed) delegation body is NOT flagged (low false-positive).

    ``return permission_granted(self.permissions, permission)`` has no ``"*:*"``
    literal, so it passes — proving the guardrail permits the correct pattern.

    Validates: detector 1 does not over-fire.
    """
    src = (
        "def has_permission(self, permission):\n"
        "    return permission_granted(self.permissions, permission)\n"
    )
    assert _star_shortcut_violations(src) == [], (
        "detector false-positived on the matcher delegation"
    )


def test_real_permission_surfaces_pass_the_shortcut_scan() -> None:
    """The REAL (post-fix) permission surfaces contain no ``*:*`` shortcut.

    This is the "the real tree passes" half of the test-of-the-test — it cannot
    pass vacuously because ``test_detector_flags_if_star_star_return_true`` proves
    the same detector fires on the offending snippet.
    """
    for rel in _PERMISSION_SURFACE_FILES:
        path = REPO_ROOT / rel
        assert _star_shortcut_violations(path.read_text(encoding="utf-8"), str(path)) == [], (
            f"{rel} still contains a ``*:*`` return-True shortcut after the fix"
        )


def test_detector_flags_is_admin_read() -> None:
    """A synthetic ``ctx.is_admin`` read is flagged (positive control, detector 2).

    Validates: detector 2 has teeth.
    """
    src = "def gate(ctx):\n    return ctx.is_admin or ctx.has_any_permission('platform.console:read')\n"
    violations = _is_admin_read_violations(src)
    assert violations, "detector failed to flag a ctx.is_admin read"
    assert violations[0][0] == 2


def test_detector_ignores_is_admin_in_comment_and_docstring() -> None:
    """Prose mentions of ``is_admin`` (comment/docstring) are NOT flagged.

    Ensures the detector keys on real attribute reads, not text — so the
    carve-out documentation in auth.py does not trip the guardrail.

    Validates: detector 2 does not over-fire on prose.
    """
    src = (
        "def gate(ctx):\n"
        '    """The is_admin flag is retired; gate on scopes."""\n'
        "    # is_admin must not grant platform authority\n"
        "    return ctx.has_any_permission('platform.console:read')\n"
    )
    assert _is_admin_read_violations(src) == [], "detector false-positived on prose is_admin"
