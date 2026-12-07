"""Guardrail: the caller's tenant comes only from the token,
never from the request body/params.

AC #1 requires that every service resolves the *caller's* tenant from the token
— ``get_current_context().tenant_id`` (snake_case, sourced from the
``custom:tenant_id`` claim by ``api_middleware``) — and never from a request
body or path/query parameter. A body/param ``tenantId`` may only ever be a
*resource* tenant to be compared against the token tenant (the
``enforce_tenant_isolation`` guard), never the *caller* tenant that scopes a
read or write.

This test is already structurally true across the codebase; its job is to
**lock the invariant** so a regression is impossible. It mirrors the AST-scan
style of ``test_no_module_level_aws_sdk.py``.

## What it scans

Every ``backend/src/*/api/routes/*.py`` file, for the anti-pattern of passing a
**body/param** ``tenantId`` into a **repository call** as the tenant-scope
argument. The signal is precise because of the project's naming boundary
(`project-context.md`): API JSON / Pydantic request models are **camelCase**
(``request.tenantId`` / ``body.tenantId``), while the caller tenant read from
context is **snake_case** (``ctx.tenant_id`` / ``context.tenant_id``). So a
``<obj>.tenantId`` *attribute* flowing into a ``repo``/``repository`` method
call is a body-sourced tenant scope — the exact thing AC #1 forbids — whereas
``ctx.tenant_id`` never matches.

## Allowlist — sanctioned cross-tenant surfaces

Two routes legitimately take a ``tenantId`` in the body and are the only
approved cross-tenant write surfaces:

- ``users/api/routes/me_tenants.py`` — ``PUT /me/active-tenant`` (the tenant switch
  write side). It validates an active membership first (``set_active_tenant``) before
  calling ``set_active_tenant``; the body ``tenantId`` is the tenant the user is
  switching *into*, not a scope smuggled past isolation.
- ``tenants/api/routes/manage_tenants.py`` — ``POST /tenants`` (platform-admin
  tenant creation). The body ``tenantId`` names the tenant being created; there
  is no caller tenant to override.

**Allowlist path-drift note (Open Question #2):** the ``tenant_guard``
``_DEFAULT_ALLOWLIST`` (``tenant_guard.py:31-36``) lists ``/me/tenants/switch``
and ``/me/tenants``, but the live switch route is ``PUT /me/active-tenant``.
That entry is stale-but-harmless today (the switch route uses
``get_current_context`` directly and is not decorated with
``enforce_tenant_isolation``). Reconciling the allowlist strings is a low-risk
consistency fix intentionally **not** made here — this guardrail keys off the
route *file*, not the guard allowlist, so the two do not need to agree for this
invariant to hold.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

# This file lives at backend/tests/guardrails/test_tenant_from_token_only.py,
# so parents[3] is the repository root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
ROUTES_GLOB = "backend/src/*/api/routes/*.py"

# Identifiers treated as repository/data-access objects. A ``<name>.<method>()``
# call on one of these, given a body ``tenantId`` argument, is a tenant-scope
# violation. Matched case-insensitively and also as a substring so
# ``_repository``/``repo``/``user_repo`` are all covered.
_REPO_NAME_HINTS: frozenset[str] = frozenset({"repo", "repository"})

# Route files that are the sanctioned cross-tenant surfaces (see module docstring).
# Paths are relative to REPO_ROOT for stable, OS-independent matching.
_ALLOWLISTED_ROUTES: frozenset[str] = frozenset(
    {
        "backend/src/users/api/routes/me_tenants.py",
        "backend/src/tenants/api/routes/manage_tenants.py",
    }
)

# Files where AC #1's known-good pattern must remain provably present: the caller
# tenant is read from context (``get_current_context`` → ``.tenant_id``). Locks
# the "verify, don't just assume" half of the story.
_KNOWN_GOOD_FILES: tuple[str, ...] = (
    "backend/src/users/api/routes/me_tenants.py",
    "backend/src/pipelines/api/routes/create_pipeline.py",
    # The satellite routes (update_template among them) resolve their tenant through this
    # one helper, which returns ctx.tenant_id unless a caller holding
    # platform.locations:manage asks for ?owner=platform.
    "backend/src/config/api/satellite_owner.py",
    # V1's `typed_schemas.py` was the schema entry here; it is deleted, so the sample
    # follows the module that now owns schema writes. Sampling a file that does not exist
    # would make this guard pass by checking nothing.
    "backend/src/schema/api/routes/blocks.py",
)


def _is_repo_name(name: str | None) -> bool:
    """Return True if ``name`` looks like a repository/data-access object."""
    if not name:
        return False
    lowered = name.lower()
    return any(hint in lowered for hint in _REPO_NAME_HINTS)


def _is_body_tenant_id(node: ast.AST) -> bool:
    """Return True if ``node`` is a body/param ``.tenantId`` attribute access.

    camelCase ``tenantId`` is the API/Pydantic (body) spelling; the caller tenant
    from context is snake_case ``tenant_id`` and never matches here.
    """
    return isinstance(node, ast.Attribute) and node.attr == "tenantId"


def _base_name(node: ast.AST) -> str | None:
    """Return the leftmost ``Name`` id of an attribute chain, or ``None``.

    ``_repository.get_tenant`` → ``"_repository"``; ``a.b.c`` → ``"a"``.
    """
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        cur = cur.value
    return cur.id if isinstance(cur, ast.Name) else None


def _violations_in(path: pathlib.Path) -> list[tuple[int, str]]:
    """Return (lineno, description) for body-tenant-scope violations in ``path``.

    Walks the whole module (route handlers are nested in functions, so unlike the
    module-level SDK guardrail this descends into function bodies) and flags any
    call ``<repo>.<method>(... <obj>.tenantId ...)`` — a repository call scoped by
    a body/param tenant id. Returns an empty list when the file is clean.
    """
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))

    violations: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue  # only method calls like repo.method(...)
        if not _is_repo_name(_base_name(func.value)):
            continue

        # Inspect positional and keyword arguments for a body tenantId.
        args: list[ast.AST] = list(node.args)
        args.extend(kw.value for kw in node.keywords)
        for arg in args:
            if _is_body_tenant_id(arg):
                method = func.attr
                violations.append(
                    (arg.lineno, f"repository call {method!r} scoped by body '.tenantId'")
                )
                break

    return violations


# The agents service's own request handlers beyond the routes, and the agent
# runtimes: a run's tenant comes from its token or its run context, never from a
# request payload (team Testing Posture).
AGENTS_GLOBS = (
    "backend/src/agents/api/*.py",
    "extensions/agents/*/*/src/*.py",
)
ROUTE_FILES: list[pathlib.Path] = sorted(
    {*REPO_ROOT.glob(ROUTES_GLOB), *(p for g in AGENTS_GLOBS for p in REPO_ROOT.glob(g))}
)


@pytest.mark.parametrize(
    "route_file",
    ROUTE_FILES,
    ids=lambda p: str(p.relative_to(REPO_ROOT)),
)
def test_caller_tenant_never_from_request_body(route_file: pathlib.Path) -> None:
    """A route must not scope a repository call by a body/param ``tenantId``.

    Validates: caller tenant resolves from the token only.
    """
    rel = str(route_file.relative_to(REPO_ROOT))
    violations = _violations_in(route_file)

    if rel in _ALLOWLISTED_ROUTES:
        # Sanctioned cross-tenant surface — a body tenantId is expected here.
        return

    assert not violations, (
        f"{rel}: caller tenant must come from the token "
        f"(get_current_context().tenant_id), never a request body/param. "
        f"Found a repository call scoped by a body '.tenantId'. If this is a "
        f"legitimate cross-tenant surface, add it to _ALLOWLISTED_ROUTES with a "
        f"rationale (it must validate membership first).\n"
        + "\n".join(f"  line {lineno}: {desc}" for lineno, desc in violations)
    )


def test_allowlisted_routes_still_exist() -> None:
    """The allowlisted route files must exist (catch renames that void the guard).

    Validates: allowlist stays honest.
    """
    for rel in _ALLOWLISTED_ROUTES:
        assert (REPO_ROOT / rel).is_file(), (
            f"Allowlisted cross-tenant route {rel!r} not found. If it was renamed, "
            f"update _ALLOWLISTED_ROUTES so the guardrail keeps covering it."
        )


def test_detector_flags_body_tenant_scope(tmp_path: pathlib.Path) -> None:
    """The AST detector actually catches the anti-pattern (test-of-the-test).

    The parametrized scan above runs over real route files that are all clean, so
    on its own it would pass vacuously if ``_violations_in`` silently matched
    nothing (e.g. a refactor broke the walk). This synthetic route proves the
    detector positively flags a repository call scoped by a body ``.tenantId``.

    Validates: the guardrail has teeth.
    """
    offending = tmp_path / "bad_route.py"
    offending.write_text(
        "def create_thing():\n"
        "    body = parse_request_body(CreateThing)\n"
        "    # Anti-pattern: caller scope taken from the request body, not the token.\n"
        "    return _repository.create(body.tenantId, body.name)\n",
        encoding="utf-8",
    )

    violations = _violations_in(offending)
    assert violations, "detector failed to flag a repo call scoped by body '.tenantId'"
    lineno, desc = violations[0]
    assert lineno == 4
    assert "tenantId" in desc


def test_detector_ignores_context_tenant_and_non_repo_calls(tmp_path: pathlib.Path) -> None:
    """The detector does not false-positive on the known-good pattern.

    A route that reads the caller tenant from context (snake_case
    ``ctx.tenant_id``) and passes it to the repository — and a body ``tenantId``
    used only for a non-repository comparison (``enforce_tenant_isolation``) —
    must NOT be flagged. This bounds the detector so the real-route scan cannot
    be dismissed as over-eager.

    Validates: low false-positive; context reads are fine.
    """
    clean = tmp_path / "good_route.py"
    clean.write_text(
        "def update_thing():\n"
        "    ctx = get_current_context()\n"
        "    body = parse_request_body(UpdateThing)\n"
        "    enforce_tenant_isolation(ctx, lambda: body.tenantId)\n"
        "    return _repository.update(ctx.tenant_id, body.name)\n",
        encoding="utf-8",
    )

    assert _violations_in(clean) == [], (
        "detector false-positived on a context-scoped repo call / isolation-guard comparison"
    )


@pytest.mark.parametrize("rel", _KNOWN_GOOD_FILES)
def test_known_good_routes_read_caller_tenant_from_context(rel: str) -> None:
    """Known-good routes read the caller tenant from context, not the body.

    Locks the positive half of AC #1: these representative routes resolve the
    caller tenant via ``get_current_context()``/``.tenant_id`` (snake_case) and
    never scope a repository call by a body ``.tenantId``.
    """
    path = REPO_ROOT / rel
    assert path.is_file(), f"known-good file missing: {rel}"
    source = path.read_text(encoding="utf-8")

    assert ".tenant_id" in source, (
        f"{rel}: expected the caller tenant to be read from context "
        f"(ctx.tenant_id / context.tenant_id) but no '.tenant_id' access was found."
    )
    # A known-good route that is NOT a sanctioned cross-tenant surface must not
    # scope a repo call by a body tenantId. (users/api/routes/me_tenants.py is both a
    # known-good context reader *and* the allowlisted switch surface — it reads
    # ctx.tenant_id for the caller and takes a body tenantId only as the
    # switch-into target, validated first, so it is exempt from this half.)
    if rel not in _ALLOWLISTED_ROUTES:
        assert not _violations_in(path), (
            f"{rel}: a known-good route unexpectedly scopes a repository call by a "
            f"body '.tenantId' — AC #1 regression."
        )
