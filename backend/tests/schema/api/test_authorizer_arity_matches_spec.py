"""The authorizer's schema routes match the spec's path arity.

12.4's AC asks for this explicitly: *"the authorizer route table (12.7) is checked against
the same spec, since both encode path arity."* They are two independent encodings of one
fact, and a mismatch **fails closed platform-wide** — an unmapped route denies, so the
symptom is a 403 on a working endpoint, for every tenant at once.

Why arity is the right thing to compare, and the only thing: the authorizer is a **coarse**
edge gate. It matches on wildcards (`schemas/*/*`) because it deliberately does not know
which typed collection is which — that is the service's job. So comparing route *names*
would fail on a difference that is by design, while comparing **segment counts** compares
the one thing both sides must agree on.

An earlier guard does the same for the service's own reference table; this is the second
encoding.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_AUTHORIZER = _REPO / "src/auth/custom_authorizer/route_permissions.py"
_SPEC = _REPO.parent / "docs/api/schema.yaml"


def _spec_schema_paths() -> set[str]:
    """Every `/v1/schemas...` path declared in the contract."""
    text = _SPEC.read_text(encoding="utf-8")
    return set(re.findall(r"^  (/v1/schemas[^:]*):", text, re.MULTILINE))


def _authorizer_schema_patterns() -> set[str]:
    """Every `schemas...` wildcard pattern the authorizer table carries."""
    text = _AUTHORIZER.read_text(encoding="utf-8")
    return set(re.findall(r'\(\s*"[A-Z]+"\s*,\s*"(schemas[^"]*)"\s*\)', text))


def _arity(path: str) -> int:
    """Segment count, ignoring the `/v1` prefix and any leading slash."""
    trimmed = path.strip("/").removeprefix("v1/")
    return len([segment for segment in trimmed.split("/") if segment])


@pytest.fixture(scope="module")
def spec_paths() -> set[str]:
    return _spec_schema_paths()


@pytest.fixture(scope="module")
def authorizer_patterns() -> set[str]:
    return _authorizer_schema_patterns()


class TestBothSidesWereActuallyRead:
    """A comparison of two empty sets passes and proves nothing."""

    def test_the_spec_declares_schema_paths(self, spec_paths: set[str]) -> None:
        assert len(spec_paths) >= 10, f"parser drifted; found {sorted(spec_paths)}"

    def test_the_authorizer_carries_schema_patterns(self, authorizer_patterns: set[str]) -> None:
        assert len(authorizer_patterns) >= 5, f"found {sorted(authorizer_patterns)}"

    def test_the_authorizer_file_exists_where_expected(self) -> None:
        assert _AUTHORIZER.is_file()


class TestArityIsCovered:
    def test_every_spec_arity_has_an_authorizer_pattern(
        self, spec_paths: set[str], authorizer_patterns: set[str]
    ) -> None:
        """The failure this prevents: a spec route whose depth no wildcard matches is
        **unmapped**, and an unmapped route denies — a 403 on a working endpoint, for
        every tenant at once."""
        covered = {_arity(p) for p in authorizer_patterns}
        needed = {_arity(p) for p in spec_paths}
        missing = sorted(needed - covered)
        assert not missing, (
            f"spec declares routes at depth(s) {missing} that no authorizer pattern "
            f"matches. Authorizer depths: {sorted(covered)}. An unmapped route fails "
            "closed platform-wide."
        )

    def test_the_deepest_spec_route_is_reachable(
        self, spec_paths: set[str], authorizer_patterns: set[str]
    ) -> None:
        """Called out separately because depth is where a new sub-resource lands, and the
        deepest route is the one a new pattern is most likely to have missed."""
        deepest = max(_arity(p) for p in spec_paths)
        assert deepest in {_arity(p) for p in authorizer_patterns}

    def test_arity_ignores_the_version_prefix(self) -> None:
        """The two encodings spell the prefix differently — the spec has `/v1/schemas`,
        the authorizer has `schemas` — so comparing raw strings would report every route
        as a mismatch."""
        assert _arity("/v1/schemas/{typedSchema}") == _arity("schemas/*")  # both 2
        assert _arity("/v1/schemas") == 1


class TestWhyNamesAreNotCompared:
    def test_the_authorizer_matches_by_wildcard_on_purpose(
        self, authorizer_patterns: set[str]
    ) -> None:
        """It is a coarse edge gate and deliberately does not know which typed collection
        is which — that is the service's job. Comparing names would fail on a difference
        that is by design."""
        assert any("*" in pattern for pattern in authorizer_patterns)

    def test_a_wildcard_covers_every_typed_collection(self) -> None:
        """So adding a typed collection needs no authorizer change, which is the property
        that makes the coarse gate maintainable."""
        import sys

        authorizer_dir = str(_AUTHORIZER.parent)
        if authorizer_dir not in sys.path:
            sys.path.insert(0, authorizer_dir)
        from route_permissions import get_required_permission

        for collection in ("asset-schemas", "entity-types", "segment-schemas"):
            assert get_required_permission("GET", f"schemas/{collection}") == "schemas:read"

    def test_a_deleted_route_is_still_unmapped_at_the_service(self) -> None:
        """The two tables answer different questions, and this is the one 9.6 fixed: the
        service's reference table must not name a handler that does not exist, even
        though the authorizer's wildcard would happily admit the request."""
        import sys

        api_dir = str(_REPO / "src/schema/api")
        if api_dir not in sys.path:
            sys.path.insert(0, api_dir)
        from permissions import ROUTE_PERMISSIONS

        assert "GET /v1/schemas/segment-schemas/resolve-by-layer" not in ROUTE_PERMISSIONS
