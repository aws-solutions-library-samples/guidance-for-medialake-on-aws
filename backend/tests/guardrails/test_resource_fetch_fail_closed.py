"""Guardrail: the decision-time resource-attribute
fetch is fail-closed on EVERY failure mode, and no failure branch can reach an
ALLOW.

The authorizer makes a DynamoDB fetch of a resource's real ``owner`` + true
``tenant_id`` on the ABAC path. The security invariant is: if that fetch times
out, raises, hits an OPEN breaker, finds no row, or the row is missing a required
attribute, the decision MUST deny — and it must NOT silently fall back to
``principal.tenant_id`` as the resource tenant or proceed with an omitted owner
(either re-opens the spurious in-tenant ALLOW hole that was closed earlier).

This guardrail locks that contract two ways, mirroring
``test_tenant_from_token_only.py`` (behavioral + source-scan + a test-of-the-test
so it cannot pass vacuously):

  1. **Behavioral** — drive the REAL ``ResourceAttributeResolver`` for every
     fetch-failure mode and assert the outcome is a DENY (``is_deny``), never
     RESOLVED/NO_FETCH; and assert a DENY outcome carries neither a resolved
     tenant nor a resolved owner (so the caller cannot accidentally feed a
     fabricated attribute into AVP).
  2. **Source-scan** — an AST detector proving no ``except``/failure branch in the
     resolver returns ``FetchStatus.NO_FETCH`` or ``FetchStatus.RESOLVED`` (a
     failure that "proceeds" instead of denying), plus a synthetic
     "proceed-on-fetch-failure" positive control the detector must flag and a
     clean control it must ignore.

Also asserts the handler wiring denies (raises ``ForbiddenError``) on a deny
outcome BEFORE calling AVP, and that ``_call_avp`` never declares
``owner = principal`` as a blanket default.
"""

from __future__ import annotations

import ast
import pathlib
import sys
import types
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError

_AUTHORIZER_ROOT = str(
    pathlib.Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer"
)
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

_RESOLVER_FILE = pathlib.Path(_AUTHORIZER_ROOT) / "resource_attributes.py"
_HANDLER_FILE = pathlib.Path(_AUTHORIZER_ROOT) / "handler.py"
_AVP_FILE = pathlib.Path(_AUTHORIZER_ROOT) / "avp_client.py"


# ---------------------------------------------------------------------------
# Fresh import of the bundle-local resolver (bare imports; stub leaf deps).
# ---------------------------------------------------------------------------


def _import_resolver_module():
    _leaf = ("jwt", "cachetools")
    _fresh = ("resource_attributes", "resilience", "models")
    saved: dict[str, types.ModuleType | None] = {n: sys.modules.get(n) for n in (*_leaf, *_fresh)}
    for n in _leaf:
        if saved[n] is None:
            stub = types.ModuleType(n)
            stub.__dict__.setdefault("__getattr__", lambda name: MagicMock())
            sys.modules[n] = stub
    try:
        for n in _fresh:
            sys.modules.pop(n, None)
        import resource_attributes as ra  # noqa: E402

        return ra
    finally:
        for n, orig in saved.items():
            if orig is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = orig


_ra = _import_resolver_module()


def _fresh_resolver():
    """A resolver with the resource tables wired and a clean breaker/L1."""
    import os

    os.environ.setdefault("ASSETS_TABLE_NAME", "ml2-test-assets")
    os.environ.setdefault("PIPELINES_TABLE_NAME", "ml2-test-pipelines")
    r = _ra.ResourceAttributeResolver()
    r.breaker.reset()  # module-scope breaker — reset so tests don't leak state
    r._l1.clear()
    return r


# ===========================================================================
# 1. Behavioral — every fetch-failure mode denies, and carries no attribute
# ===========================================================================


class TestEveryFetchFailureModeDenies:
    def test_timeout_denies(self):
        r = _fresh_resolver()
        r._get_item = MagicMock(side_effect=ReadTimeoutError(endpoint_url="x"))
        outcome = r.resolve("assets", "a1", "tenant-1")
        assert outcome.is_deny
        assert outcome.status == _ra.FetchStatus.DENY_TIMEOUT

    def test_connect_timeout_denies(self):
        r = _fresh_resolver()
        r._get_item = MagicMock(side_effect=ConnectTimeoutError(endpoint_url="x"))
        outcome = r.resolve("assets", "a1", "tenant-1")
        assert outcome.is_deny

    def test_client_error_denies(self):
        r = _fresh_resolver()
        r._get_item = MagicMock(side_effect=ClientError({"Error": {"Code": "X"}}, "GetItem"))
        outcome = r.resolve("assets", "a1", "tenant-1")
        assert outcome.is_deny
        assert outcome.status == _ra.FetchStatus.DENY_FETCH_ERROR

    def test_generic_exception_denies(self):
        r = _fresh_resolver()
        r._get_item = MagicMock(side_effect=RuntimeError("boom"))
        outcome = r.resolve("assets", "a1", "tenant-1")
        assert outcome.is_deny

    def test_not_found_denies(self):
        r = _fresh_resolver()
        r._get_item = MagicMock(return_value=None)
        outcome = r.resolve("assets", "a1", "tenant-1")
        assert outcome.is_deny
        assert outcome.status == _ra.FetchStatus.DENY_NOT_FOUND

    def test_missing_tenant_attribute_denies(self):
        r = _fresh_resolver()
        r._get_item = MagicMock(return_value={"title": "no tenant here"})
        outcome = r.resolve("assets", "a1", "tenant-1")
        assert outcome.is_deny
        assert outcome.status == _ra.FetchStatus.DENY_MISSING_ATTRIBUTE

    def test_breaker_open_denies_without_fetch(self):
        r = _fresh_resolver()
        r._get_item = MagicMock(side_effect=ReadTimeoutError(endpoint_url="x"))
        threshold = r.breaker.config.failure_threshold
        for i in range(threshold):
            r.resolve("assets", f"a{i}", "tenant-1")
        calls_after_trip = r._get_item.call_count
        outcome = r.resolve("assets", "aX", "tenant-1")
        assert outcome.is_deny
        assert outcome.status == _ra.FetchStatus.DENY_BREAKER_OPEN
        # Breaker OPEN → no new fetch attempt.
        assert r._get_item.call_count == calls_after_trip

    @pytest.mark.parametrize(
        "make_failure",
        [
            lambda: MagicMock(side_effect=ReadTimeoutError(endpoint_url="x")),
            lambda: MagicMock(side_effect=ClientError({"Error": {"Code": "X"}}, "GetItem")),
            lambda: MagicMock(side_effect=RuntimeError("boom")),
            lambda: MagicMock(return_value=None),
            lambda: MagicMock(return_value={"title": "no tenant"}),
        ],
    )
    def test_deny_outcome_carries_no_resolved_attribute(self, make_failure):
        """A fail-closed outcome MUST NOT surface a tenant or owner — so the
        caller can never feed a fabricated attribute (claim tenant / omitted
        owner) into AVP off the back of a failed fetch."""
        r = _fresh_resolver()
        r._get_item = make_failure()
        outcome = r.resolve("assets", "a1", "tenant-1")
        assert outcome.is_deny
        assert outcome.tenant_id is None
        assert outcome.owner is None
        assert not outcome.is_resolved
        assert not outcome.is_no_fetch


# ===========================================================================
# 2. Source-scan — no failure branch "proceeds" (returns NO_FETCH / RESOLVED)
# ===========================================================================


def _failure_branch_proceeds(source: str) -> list[tuple[int, str]]:
    """Flag any ``except`` handler that can return NO_FETCH or RESOLVED.

    A fetch-failure branch that returns anything other than a DENY_* outcome is a
    fail-OPEN regression (it proceeds instead of denying). We scan every
    ``except`` body for a ``ResourceAttributeOutcome(...)`` / ``return ...`` whose
    status is ``FetchStatus.NO_FETCH`` or ``FetchStatus.RESOLVED``.
    """
    tree = ast.parse(source)
    violations: list[tuple[int, str]] = []

    def _status_name(call: ast.Call) -> str | None:
        # ResourceAttributeOutcome(status=FetchStatus.XXX, ...)
        for kw in call.keywords:
            if kw.arg == "status" and isinstance(kw.value, ast.Attribute):
                return kw.value.attr
        # positional first arg
        if call.args and isinstance(call.args[0], ast.Attribute):
            return call.args[0].attr
        return None

    for handler in ast.walk(tree):
        if not isinstance(handler, ast.ExceptHandler):
            continue
        for node in ast.walk(handler):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "ResourceAttributeOutcome":
                    name = _status_name(node)
                    if name in ("NO_FETCH", "RESOLVED"):
                        violations.append(
                            (node.lineno, f"except-branch returns FetchStatus.{name}")
                        )
    return violations


def test_no_except_branch_proceeds_in_resolver():
    """The real resolver: no ``except`` handler returns a proceed (NO_FETCH/
    RESOLVED) outcome — every fetch failure denies."""
    source = _RESOLVER_FILE.read_text(encoding="utf-8")
    assert _failure_branch_proceeds(source) == [], (
        "a fetch-failure branch in resource_attributes.py returns a proceed "
        "outcome (NO_FETCH/RESOLVED) instead of a DENY — fail-open regression"
    )


def test_detector_flags_proceed_on_failure():
    """Test-of-the-test: the detector positively flags a synthetic
    proceed-on-fetch-failure branch (so the clean real-tree scan cannot pass
    vacuously)."""
    offending = (
        "from resource_attributes import FetchStatus, ResourceAttributeOutcome\n"
        "def resolve():\n"
        "    try:\n"
        "        return _get_item()\n"
        "    except Exception:\n"
        "        # BUG: proceed on failure instead of denying\n"
        "        return ResourceAttributeOutcome(status=FetchStatus.NO_FETCH)\n"
    )
    violations = _failure_branch_proceeds(offending)
    assert violations, "detector failed to flag a proceed-on-fetch-failure branch"
    assert "NO_FETCH" in violations[0][1]


def test_detector_ignores_deny_on_failure():
    """The detector must NOT false-positive on the correct pattern (an ``except``
    that returns a DENY_* outcome)."""
    clean = (
        "from resource_attributes import FetchStatus, ResourceAttributeOutcome\n"
        "def resolve():\n"
        "    try:\n"
        "        return _get_item()\n"
        "    except Exception:\n"
        "        return ResourceAttributeOutcome(status=FetchStatus.DENY_FETCH_ERROR)\n"
    )
    assert _failure_branch_proceeds(clean) == []


# ===========================================================================
# 3. Wiring locks — handler denies before AVP; _call_avp never defaults owner
# ===========================================================================


def test_handler_raises_forbidden_on_deny_before_avp():
    """The handler wiring: on a resolver deny outcome it raises ForbiddenError,
    and does so BEFORE the ``is_authorized`` call (the raise appears earlier in
    the source than the AVP invocation within the AVP block)."""
    source = _HANDLER_FILE.read_text(encoding="utf-8")
    tree = ast.parse(source)

    raise_lines: list[int] = []
    is_deny_lines: list[int] = []
    is_authorized_lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "is_deny":
            is_deny_lines.append(node.lineno)
        if isinstance(node, ast.Raise) and node.exc is not None:
            # ForbiddenError(...) raise
            exc = node.exc
            if isinstance(exc, ast.Call) and isinstance(exc.func, ast.Name):
                if exc.func.id == "ForbiddenError":
                    raise_lines.append(node.lineno)
        if isinstance(node, ast.Attribute) and node.attr == "is_authorized":
            is_authorized_lines.append(node.lineno)

    assert is_deny_lines, "handler no longer checks the resolver's is_deny outcome"
    assert is_authorized_lines, "handler no longer calls AVP is_authorized"
    # There is a ForbiddenError raise guarded by is_deny, before the AVP call.
    first_is_deny = min(is_deny_lines)
    first_avp = min(line for line in is_authorized_lines if line > first_is_deny)
    forbidden_between = [ln for ln in raise_lines if first_is_deny <= ln <= first_avp]
    assert forbidden_between, (
        "handler does not raise ForbiddenError between the is_deny check and the "
        "AVP call — a fetch-failure could reach AVP instead of denying"
    )


def test_call_avp_never_defaults_owner_to_principal():
    """``_call_avp`` must never declare ``owner = principal`` as a blanket
    default (an earlier universal-permit bug). The owner attribute is only set
    from a caller-resolved owner id via ``_extract_resource_owner``."""
    source = _AVP_FILE.read_text(encoding="utf-8")
    # The old anti-pattern set resource owner to the principal entity id
    # unconditionally. Assert the resolved-owner helper gates the owner set.
    assert "_extract_resource_owner" in source, (
        "_call_avp no longer routes owner through the resolved-owner helper"
    )
    tree = ast.parse(source)
    # No assignment of the form resource_attributes_typed["owner"] = {... principal ...}
    # outside the resolved-owner guard: assert the only owner set references the
    # resolved owner variable, not principal.principal_id.
    owner_sets_referencing_principal = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if (
                    isinstance(tgt, ast.Subscript)
                    and isinstance(tgt.value, ast.Name)
                    and tgt.value.id == "resource_attributes_typed"
                    and isinstance(tgt.slice, ast.Constant)
                    and tgt.slice.value == "owner"
                ):
                    dump = ast.dump(node.value)
                    if "principal_id" in dump:
                        owner_sets_referencing_principal += 1
    assert owner_sets_referencing_principal == 0, (
        "_call_avp sets resource owner from principal_id — the universal-permit "
        "regression that was fixed"
    )
