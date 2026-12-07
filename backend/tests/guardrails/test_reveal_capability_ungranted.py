"""Guardrail for a known limitation: nothing may grant ``integrations.credentials:reveal``.

``POST /integrations/{id}/reveal`` returns credential plaintext, and the shared API
Gateway stage currently sets ``data_trace_enabled=True`` in every environment, so the
gateway logs the response body — a reveal writes the secret into CloudWatch.

That limitation is safe on the strength of exactly one control: **no principal holds the capability**, so the route cannot be invoked. That
control is documentation-only, and documentation does not fail a build. This test does.

Remove this guardrail once ``data_trace_enabled`` is scoped
to non-production or ``reveal`` is flag-gated. Until then, a change that seeds the
capability into a service identity, a role, a permission set, or a UI default must
fail here and be re-reviewed against the logging exposure rather than slipping in as
an ordinary permission edit.
"""

from __future__ import annotations

import pathlib

REVEAL_CAPABILITY = "integrations.credentials:reveal"

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

#: Files that legitimately NAME the capability: the route→capability binding, the
#: grammar registration (both copies), the route implementation and its docstring,
#: the tests that assert the capability is separable, and this guardrail.
_ALLOWED_MENTIONS = {
    "backend/src/auth/custom_authorizer/route_permissions.py",
    "backend/src/auth/custom_authorizer/permissions.py",
    "backend/src/integrations/api/routes/reveal_credential.py",
    "backend/tests/integrations/test_phase3_reveal_capability.py",
    "backend/tests/integrations/test_api_routes.py",
    "backend/tests/guardrails/test_reveal_capability_ungranted.py",
    "layers/shared-utilities/python/shared_utilities/permissions.py",
}

#: Where a grant would realistically be introduced.
_GRANT_SURFACES = (
    "infra",
    "backend/src/auth",
    "backend/src/permissions",
    "backend/src/integrations",
    "backend/tests",
    "frontend/src/authorization",
    "layers/shared-utilities",
)

_SKIP_DIR_PARTS = {
    "node_modules",
    "cdk.out",
    "__pycache__",
    ".venv",
    "dist",
    "build",
    ".git",
}


def _candidate_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for surface in _GRANT_SURFACES:
        root = REPO_ROOT / surface
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if _SKIP_DIR_PARTS & set(path.parts):
                continue
            if path.suffix not in {".py", ".ts", ".tsx", ".json", ".yaml", ".yml"}:
                continue
            files.append(path)
    return files


def test_reveal_capability_is_granted_to_nobody() -> None:
    """No seed, role, permission set, or UI default may confer the reveal capability."""
    offenders: list[str] = []

    for path in _candidate_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel in _ALLOWED_MENTIONS:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:  # pragma: no cover - unreadable file
            continue
        if REVEAL_CAPABILITY in text:
            offenders.append(rel)

    assert not offenders, (
        f"{REVEAL_CAPABILITY} is granted or referenced in: {sorted(offenders)}.\n"
        "The reveal route's logging limitation rests on this capability being held by NO principal: the "
        "gateway logs the reveal response body, so granting it writes credential "
        "plaintext to CloudWatch.\n"
        "If that limitation is gone (data_trace_enabled scoped to non-production, or reveal "
        "flag-gated), delete this guardrail in the same change. Otherwise the grant "
        "must not merge."
    )


def test_guardrail_is_watching_a_real_capability() -> None:
    """Guard against the guardrail silently passing because the name drifted.

    If the capability were renamed, the scan above would find nothing and report
    success while enforcing nothing at all.
    """
    binding = REPO_ROOT / "backend/src/auth/custom_authorizer/route_permissions.py"
    assert REVEAL_CAPABILITY in binding.read_text(encoding="utf-8"), (
        f"{REVEAL_CAPABILITY} no longer appears in route_permissions.py — the "
        "capability was renamed or removed, so this guardrail is scanning for a "
        "string that no longer exists. Update REVEAL_CAPABILITY to match."
    )
