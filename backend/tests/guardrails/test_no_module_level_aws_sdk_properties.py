"""Property-based tests for the module-level AWS SDK guardrail AST analyzer.

Companion to :mod:`tests.guardrails.test_no_module_level_aws_sdk`. The
parametrized test in that file exercises ``_violations_in`` against every
real route file under ``backend/src/*/api/routes/*.py``. This file
validates the *invariant* the analyzer implements by generating synthetic
Python source strings whose expected-violations list can be computed by a
trivial oracle, then asserting ``_violations_in`` matches the oracle.

Correctness property tested:

    **P3 - Lambda Route Modules Import Cleanly**

    ``_violations_in`` returns exactly the set of top-level
    ``Assign`` / ``AnnAssign`` statements whose right-hand side is a
    ``Call`` to a member of :data:`FORBIDDEN_CALLABLES` and whose source
    line does **not** carry the :data:`PRAGMA` escape-hatch. Statements
    nested inside ``FunctionDef`` / ``AsyncFunctionDef`` / ``ClassDef``
    bodies are never flagged; unrelated top-level expressions
    (imports, arithmetic assignments, string literals) are never flagged.

 (via Property P3).

The generator builds each synthetic file line-by-line with a fixed,
well-known structure so the oracle can compute the expected violations
in O(n) without re-implementing the AST walk.
"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from .test_no_module_level_aws_sdk import (
    FORBIDDEN_CALLABLES,
    PRAGMA,
    _violations_in,
)

# Sorted tuple for deterministic sampling across hypothesis runs.
_FORBIDDEN_SORTED: tuple[str, ...] = tuple(sorted(FORBIDDEN_CALLABLES))


# --------------------------------------------------------------------------- #
# Generated-line model                                                        #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class GeneratedLine:
    """A single synthetic source line with its oracle classification.

    Attributes:
        text: The Python source for this line (no trailing newline).
        is_top_level_violation: True iff this line, emitted at module
            scope, must be flagged by ``_violations_in``. False for
            pragma-suppressed forbidden calls, nested calls, and
            unrelated statements.
        callable_name: The forbidden callable name when
            ``is_top_level_violation`` is True, else ``None``. Used to
            build the oracle's expected (lineno, name) tuple.
    """

    text: str
    is_top_level_violation: bool
    callable_name: str | None


def _call_expr_for(callable_name: str) -> str:
    """Return a zero-arg Call expression string for ``callable_name``.

    ``_callable_name`` resolves simple names and dotted-attribute chains,
    so both ``NodeSearchGateway()`` and ``boto3.client()`` must round-trip.
    """
    return f"{callable_name}()"


@st.composite
def _top_level_forbidden_assign(draw: st.DrawFn) -> GeneratedLine:
    """Generate a top-level ``Assign`` whose RHS calls a forbidden name.

    The pragma is appended with 50% probability. When present, the
    oracle expects this line NOT to be flagged; when absent, the oracle
    expects this line to be flagged.
    """
    name = draw(st.sampled_from(_FORBIDDEN_SORTED))
    var = draw(st.sampled_from(["_a", "_b", "_client", "_gw", "_repo", "_x"]))
    has_pragma = draw(st.booleans())
    suffix = f"  {PRAGMA}" if has_pragma else ""
    text = f"{var} = {_call_expr_for(name)}{suffix}"
    return GeneratedLine(
        text=text,
        is_top_level_violation=not has_pragma,
        callable_name=name if not has_pragma else None,
    )


@st.composite
def _top_level_forbidden_annassign(draw: st.DrawFn) -> GeneratedLine:
    """Generate a top-level ``AnnAssign`` (``x: T = Call()``) variant."""
    name = draw(st.sampled_from(_FORBIDDEN_SORTED))
    var = draw(st.sampled_from(["_a", "_b", "_client", "_gw", "_repo"]))
    ann = draw(st.sampled_from(["object", "int", "str", '"Any"']))
    has_pragma = draw(st.booleans())
    suffix = f"  {PRAGMA}" if has_pragma else ""
    text = f"{var}: {ann} = {_call_expr_for(name)}{suffix}"
    return GeneratedLine(
        text=text,
        is_top_level_violation=not has_pragma,
        callable_name=name if not has_pragma else None,
    )


@st.composite
def _top_level_unrelated(draw: st.DrawFn) -> GeneratedLine:
    """Generate an unrelated top-level statement that must never be flagged.

    Covers imports, arithmetic/string assignments, bare literal expressions,
    and calls to non-forbidden callables (``dict()``, ``list()``).
    """
    kind = draw(
        st.sampled_from(
            [
                "import os",
                "from typing import Optional",
                "x = 1 + 2",
                'CONST = "hello"',
                "CONST2 = (1, 2, 3)",
                "_d = dict()",
                "_l = list()",
                "x: int",  # AnnAssign with no value - must not crash
                "_f = list_factory()",
            ]
        )
    )
    return GeneratedLine(text=kind, is_top_level_violation=False, callable_name=None)


@st.composite
def _nested_forbidden_in_function(draw: st.DrawFn) -> GeneratedLine:
    """Generate a nested forbidden call inside a ``def`` or ``async def``.

    The outer function header and its forbidden-call body are rendered as
    a single multi-line ``text`` block. Since the analyzer does not
    descend into function bodies, the oracle expects zero violations for
    the entire block regardless of which callable is invoked inside.
    """
    name = draw(st.sampled_from(_FORBIDDEN_SORTED))
    fn_name = draw(st.sampled_from(["_get_gateway", "_get_repo", "_make_client"]))
    is_async = draw(st.booleans())
    prefix = "async def" if is_async else "def"
    body = f"    return {_call_expr_for(name)}"
    text = f"{prefix} {fn_name}():\n{body}"
    return GeneratedLine(text=text, is_top_level_violation=False, callable_name=None)


@st.composite
def _nested_forbidden_in_class(draw: st.DrawFn) -> GeneratedLine:
    """Generate a nested forbidden call inside a ``class`` body."""
    name = draw(st.sampled_from(_FORBIDDEN_SORTED))
    cls_name = draw(st.sampled_from(["_Factory", "_Wrapper", "Foo"]))
    text = f"class {cls_name}:\n    _value = {_call_expr_for(name)}"
    return GeneratedLine(text=text, is_top_level_violation=False, callable_name=None)


def _any_line() -> st.SearchStrategy[GeneratedLine]:
    """Union strategy covering every line category the generator emits."""
    return st.one_of(
        _top_level_forbidden_assign(),
        _top_level_forbidden_annassign(),
        _top_level_unrelated(),
        _nested_forbidden_in_function(),
        _nested_forbidden_in_class(),
    )


def _assemble_source(lines: list[GeneratedLine]) -> tuple[str, list[tuple[int, str]]]:
    """Render ``lines`` into a source string and compute oracle violations.

    Each line's ``text`` may be multi-line (``def`` / ``class`` blocks).
    We count the number of physical source lines each generated line
    consumes so the oracle can report the same 1-indexed ``lineno`` that
    ``ast.parse`` assigns to the right-hand-side ``Call`` node.

    For single-line ``Assign`` / ``AnnAssign``, the Call's ``lineno`` is
    the line itself. For multi-line blocks, no violation is expected so
    the exact lineno does not matter - but we still advance the counter.
    """
    source_parts: list[str] = []
    oracle: list[tuple[int, str]] = []
    current_lineno = 1

    for gl in lines:
        block_lines = gl.text.split("\n")
        if gl.is_top_level_violation:
            assert gl.callable_name is not None  # narrowing for mypy
            # Single-line Assign/AnnAssign: Call lineno == current_lineno.
            oracle.append((current_lineno, gl.callable_name))

        source_parts.append(gl.text)
        current_lineno += len(block_lines)

    # Terminate with a trailing newline so every emitted statement is
    # complete (ast.parse is tolerant either way, but this matches how
    # real source files look on disk).
    source = "\n".join(source_parts) + "\n"
    return source, oracle


# --------------------------------------------------------------------------- #
# Property-based test                                                         #
# --------------------------------------------------------------------------- #


@settings(max_examples=50, deadline=None)
@given(
    lines=st.lists(
        _any_line(),
        min_size=0,
        max_size=15,
    )
)
def test_violations_match_oracle(
    lines: list[GeneratedLine], tmp_path_factory: pytest.TempPathFactory
) -> None:
    """``_violations_in`` returns exactly the oracle-computed violations.

    Property: P3 - Lambda Route Modules Import Cleanly
    """
    source, expected = _assemble_source(lines)

    # Hypothesis runs ``given`` examples inside a single test, so we
    # materialise a fresh temp directory per example via the factory.
    tmp_dir = tmp_path_factory.mktemp("guardrail_prop")
    path = tmp_dir / "synthetic_route.py"
    path.write_text(source, encoding="utf-8")

    actual = _violations_in(path)

    assert actual == expected, (
        f"oracle mismatch\n  source:\n{source}\n  expected: {expected}\n  actual:   {actual}"
    )


# --------------------------------------------------------------------------- #
# Concrete edge-case examples                                                 #
# --------------------------------------------------------------------------- #


def test_top_level_forbidden_without_pragma_is_flagged(tmp_path: pathlib.Path) -> None:
    """Baseline: an unpragma'd top-level forbidden call must be flagged."""
    path = tmp_path / "route.py"
    path.write_text("_gw = NodeSearchGateway()\n", encoding="utf-8")
    assert _violations_in(path) == [(1, "NodeSearchGateway")]


def test_top_level_forbidden_with_pragma_is_not_flagged(tmp_path: pathlib.Path) -> None:
    """The PRAGMA escape-hatch suppresses the violation on its line."""
    path = tmp_path / "route.py"
    path.write_text(f"_gw = NodeSearchGateway()  {PRAGMA}\n", encoding="utf-8")
    assert _violations_in(path) == []


def test_forbidden_inside_sync_function_is_not_flagged(tmp_path: pathlib.Path) -> None:
    """Lazy-init factory pattern: forbidden call inside ``def`` is legal."""
    source = "def _get_gateway():\n    return NodeSearchGateway()\n"
    path = tmp_path / "route.py"
    path.write_text(source, encoding="utf-8")
    assert _violations_in(path) == []


def test_forbidden_inside_async_function_is_not_flagged(tmp_path: pathlib.Path) -> None:
    """``async def`` bodies are skipped the same way as regular ``def``."""
    source = "async def _get_gateway():\n    return NodeSearchGateway()\n"
    path = tmp_path / "route.py"
    path.write_text(source, encoding="utf-8")
    assert _violations_in(path) == []


def test_forbidden_inside_class_body_is_not_flagged(tmp_path: pathlib.Path) -> None:
    """Class bodies are nested scopes and must not trigger the check."""
    source = "class Foo:\n    _value = NodeSearchGateway()\n"
    path = tmp_path / "route.py"
    path.write_text(source, encoding="utf-8")
    assert _violations_in(path) == []


def test_non_forbidden_call_is_not_flagged(tmp_path: pathlib.Path) -> None:
    """Calls to callables outside the denylist must never be flagged."""
    path = tmp_path / "route.py"
    path.write_text("_d = dict()\n_l = list()\n", encoding="utf-8")
    assert _violations_in(path) == []


def test_annassign_without_value_does_not_crash(tmp_path: pathlib.Path) -> None:
    """``x: int`` has no RHS Call - analyzer must return cleanly."""
    path = tmp_path / "route.py"
    path.write_text("x: int\n", encoding="utf-8")
    assert _violations_in(path) == []


def test_dotted_boto3_client_is_flagged(tmp_path: pathlib.Path) -> None:
    """Dotted attribute chains (``boto3.client``) resolve correctly."""
    path = tmp_path / "route.py"
    path.write_text('_c = boto3.client("s3")\n', encoding="utf-8")
    assert _violations_in(path) == [(1, "boto3.client")]


def test_multiple_violations_reported_in_order(tmp_path: pathlib.Path) -> None:
    """Multiple unpragma'd top-level violations report in source order."""
    source = (
        "_a = NodeSearchGateway()\n"
        "_b = dict()\n"
        f"_c = NodeRepository()  {PRAGMA}\n"
        '_d = boto3.client("s3")\n'
    )
    path = tmp_path / "route.py"
    path.write_text(source, encoding="utf-8")
    assert _violations_in(path) == [
        (1, "NodeSearchGateway"),
        (4, "boto3.client"),
    ]
