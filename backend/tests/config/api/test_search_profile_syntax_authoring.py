"""Keyword grammar validation at the authoring edge.

A profile's grammar, and now a channel's override, are validated where they are authored:
the grammar treats anything that is not exactly ``"or"`` as AND, so a typo would publish a
profile that silently answers a different question than its author wrote.

**Why the function is executed out of its source.** ``routes/search_profiles.py`` uses
Lambda-style flat imports and cannot be imported reliably under xdist (see
``test_vector_channel_authoring``). Asserting on source text cannot prove VALIDATION, so this
extracts ``_syntax_from_wire`` and the constants it reads, and runs them for real against the
real domain ``SyntaxPolicy`` and the real ``_wire_int``.
"""

from __future__ import annotations

import ast
import pathlib
import sys

import pytest

_SOURCE = (
    pathlib.Path(__file__).resolve().parents[3]
    / "src"
    / "config"
    / "api"
    / "routes"
    / "search_profiles.py"
)
_DOMAIN = pathlib.Path(__file__).resolve().parents[3] / "src" / "config"


class _ValidationError(Exception):
    pass


@pytest.fixture(scope="module")
def syntax_from_wire():
    if str(_DOMAIN) not in sys.path:
        sys.path.insert(0, str(_DOMAIN))
    from domain.search_profile import SyntaxPolicy

    source = _SOURCE.read_text()
    tree = ast.parse(source)
    wanted = {"_syntax_from_wire", "_wire_int", "_SYNTAX_OPERATORS", "_MAX_SYNTAX_TERMS"}
    nodes = [
        n
        for n in tree.body
        if (isinstance(n, ast.FunctionDef) and n.name in wanted)
        or (
            isinstance(n, ast.Assign)
            and isinstance(n.targets[0], ast.Name)
            and n.targets[0].id in wanted
        )
    ]
    assert len(nodes) == 4, "a helper the validator depends on was renamed or moved"
    namespace = {
        "SyntaxPolicy": SyntaxPolicy,
        "ValidationError": _ValidationError,
        "math": __import__("math"),
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(_SOURCE), "exec"), namespace)
    return namespace["_syntax_from_wire"]


class TestValidGrammars:
    def test_absent_is_the_default(self, syntax_from_wire):
        assert syntax_from_wire(None, field="syntax").implicit_operator == "and"

    def test_an_or_override_parses(self, syntax_from_wire):
        policy = syntax_from_wire({"implicitOperator": "or", "maxTerms": 30}, field="s")
        assert (policy.implicit_operator, policy.max_terms) == ("or", 30)

    def test_comma_cannot_be_redefined(self, syntax_from_wire):
        assert syntax_from_wire({"commaOperator": "and"}, field="s").comma_operator == "or"


class TestInvalidGrammarsAreRefused:
    @pytest.mark.parametrize(
        "raw",
        [
            {"implicitOperator": "OR "},
            {"implicitOperator": "xor"},
            {"allowedExplicitOperators": ["and", "not"]},
            {"allowedExplicitOperators": "and"},
            {"maxTerms": 0},
            {"maxOrGroups": 5000},
            {"maxTerms": "lots"},
            {"allowNegation": "yes"},
            "or",
        ],
    )
    def test_refused(self, syntax_from_wire, raw):
        with pytest.raises(_ValidationError):
            syntax_from_wire(raw, field="channels['entity'].syntax")

    def test_the_message_names_the_field(self, syntax_from_wire):
        with pytest.raises(
            _ValidationError, match=r"channels\['entity'\]\.syntax\.implicitOperator"
        ):
            syntax_from_wire({"implicitOperator": "xor"}, field="channels['entity'].syntax")


class TestTheAuthoringParserUsesIt:
    def test_the_profile_and_every_channel_are_validated(self):
        source = _SOURCE.read_text()
        assert '_syntax_from_wire(syntax_raw, field="syntax")' in source
        assert (
            '_syntax_from_wire(raw["syntax"], field=f"channels[{channel_id!r}].syntax")' in source
        )

    def test_the_wire_carries_a_channel_override(self):
        assert '**({"syntax": c.syntax.as_dict()} if c.syntax is not None else {})' in (
            _SOURCE.read_text()
        )
