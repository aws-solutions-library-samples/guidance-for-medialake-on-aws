"""``PUT`` replaces a profile from the body, so anything the editor does not author yet
has to survive the replace.

This is a real break that shipped and no test caught. Channels moved onto the profile,
the editor was never taught to send them, and ``PUT`` rebuilt the profile from
the request body alone — so opening any profile in the settings UI and pressing Save
erased every retrieval lane. The profile then had no keyword field, the publish gate
correctly reported ``blocked``, and nothing on screen connected that to having pressed
Save. The same shape of bug applies to ``scopeFilters`` (absence would WIDEN the profile
to its whole lane) and to ``fusion`` (absence would reset the operator's tuning, which
relevance has no visible ground truth to reveal).

The fix is to distinguish ABSENT from EXPLICITLY EMPTY: an omitted block carries the
stored value forward, a sent ``[]`` clears it. Carrying forward is not a guess — it is the
value already stored and already validated.

These tests read the source rather than driving the route, because the route module's
imports resolve only inside its own Lambda-style path and the assertion here is about the
wiring, not the parsing: ``existing`` has to REACH each parser, and the parser has to use
it. A behavioural test that constructed the body would pass with either wiring as long as
the body was complete, which is exactly the case that never fails.

"""

from __future__ import annotations

import ast
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[3]
_ROUTES = _ROOT / "src" / "config" / "api" / "routes" / "search_profiles.py"


@pytest.fixture(scope="module")
def source() -> str:
    return _ROUTES.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def tree() -> ast.Module:
    return ast.parse(_ROUTES.read_text(encoding="utf-8"))


def _function(tree: ast.Module, name: str) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} is not defined in search_profiles.py")


#: Every block the editor does not author, with the parser that reads it.
UNAUTHORED = [
    ("channels", "_channels_from_wire"),
    ("scopeFilters", "_scope_filters_from_wire"),
    ("fusion", "_fusion_from_wire"),
]


class TestTheUpdateHandlerPassesTheStoredProfileThrough:
    def test_profile_from_wire_accepts_existing(self, tree):
        node = _function(tree, "_profile_from_wire")
        names = [arg.arg for arg in node.args.kwonlyargs]
        assert "existing" in names, (
            "_profile_from_wire cannot carry anything forward without the stored profile"
        )

    def test_the_update_route_supplies_it(self, source):
        """A parameter nothing passes is the same as no parameter, and it still reads as
        covered."""
        assert "existing=existing," in source

    def test_the_create_route_does_not(self, source):
        """On create there is nothing to carry forward, and inventing a previous profile
        would give a brand-new profile someone else's lanes."""
        create = source.split("def create_search_profile(", 1)[1].split("\ndef ", 1)[0]
        assert "_profile_from_wire(body, tenant_id=ctx.tenant_id" in create
        assert "existing=" not in create


class TestEachUnauthoredBlockCarriesForward:
    @pytest.mark.parametrize(("_key", "parser"), UNAUTHORED)
    def test_the_parser_accepts_existing(self, tree, _key, parser):
        node = _function(tree, parser)
        assert "existing" in [arg.arg for arg in node.args.kwonlyargs]

    @pytest.mark.parametrize(("_key", "parser"), UNAUTHORED)
    def test_absent_returns_the_stored_value(self, source, _key, parser):
        """The whole fix. ``return ()`` on absence is what erased the channels."""
        body = source.split(f"def {parser}(", 1)[1].split("\ndef ", 1)[0]
        assert "existing is not None else" in body, (
            f"{parser} does not fall back to the stored value when the key is absent"
        )

    @pytest.mark.parametrize(("key", "parser"), UNAUTHORED)
    def test_the_route_wires_the_stored_value_into_the_parser(self, source, key, parser):
        construction = source.split("return SearchProfile(", 1)[1]
        assert f"{parser}(" in construction
        line = next(
            stripped
            for stripped in (part.strip() for part in construction.splitlines())
            if stripped.startswith(("channels=", "scope_filters=", "fusion="))
            and parser in stripped
        )
        assert "existing=existing" in line, f"{key} is parsed without the stored profile"


class TestAnExplicitEmptyStillClears:
    @pytest.mark.parametrize(("_key", "parser"), UNAUTHORED)
    def test_absence_is_distinguished_from_empty(self, tree, _key, parser):
        """``if not raw:`` would make ``[]`` and absent identical, so an author could never
        clear a block once set — the setting would become one-way, which is its own silent
        failure. The guard has to compare against ``None``."""
        node = _function(tree, parser)
        guards = [
            stmt.test
            for stmt in node.body
            if isinstance(stmt, ast.If) and isinstance(stmt.test, ast.Compare)
        ]
        assert any(
            isinstance(op, ast.Is)
            and isinstance(comparator, ast.Constant)
            and comparator.value is None
            for guard in guards
            for op, comparator in zip(guard.ops, guard.comparators, strict=True)
        ), f"{parser} must test `is None`, not falsiness"


#: Facts the wire DERIVES from the channels. Each is emitted read-only for readers, and
#: each must be refused on write — one fact, one authority.
DERIVED_AND_READ_ONLY = [
    # (wire key, the block it sits in, the message fragment naming the remedy)
    ("searchMode", "policy", "Declare a vector channel"),
    ("fieldBindings", "keyword", "channels[].keywordFields"),
]


class TestTheDerivedKeywordBindingsAreEmitted:
    """The read half of the outage.

    ``retrievalPolicy.keyword`` carried only ``syntax``, while the settings panel read
    ``keyword.fieldBindings.length`` — so the whole route died in its error boundary with
    ``Cannot read properties of undefined (reading 'length')``, and "Try Again" re-threw
    because the response had not changed. Every fixture in the frontend feature hand-wrote
    the key, so nothing caught it.

    The flattening is emitted because asking "is any text searchable at all" should not
    require a reader to re-implement it — the domain already exposes
    ``SearchProfile.keyword_fields`` for exactly that question.
    """

    def test_the_wire_emits_the_flattened_bindings(self, source):
        wire = source.split("def _profile_to_wire(", 1)[1].split("\ndef ", 1)[0]
        assert '"fieldBindings"' in wire, (
            "the panel reads retrievalPolicy.keyword.fieldBindings; emitting only `syntax` "
            "is what took the settings route down"
        )

    def test_it_is_the_domain_flattening_and_not_a_reimplementation(self, source):
        wire = source.split("def _profile_to_wire(", 1)[1].split("\ndef ", 1)[0]
        assert "profile.keyword_fields" in wire, (
            "flatten via the domain property, which already states the lexical-only rule"
        )

    def test_the_channels_still_carry_the_authoritative_bindings(self, source):
        """The flattening is additive. A field is bound in exactly one projection, so the
        per-channel list is the only shape that can say WHICH lane a boost belongs to."""
        wire = source.split("def _profile_to_wire(", 1)[1].split("\ndef ", 1)[0]
        assert '"keywordFields"' in wire


class TestADerivedFactIsRefusedOnWrite:
    """The write half.

    ``fieldBindings`` was not read by ``_profile_from_wire`` at all, so the editor's
    "Searchable fields" picker sent a selection that was silently discarded — a control
    that did nothing, and a profile that then published as ``blocked`` for having no
    keyword field. ``searchMode`` already had the right treatment and states the reason:
    an ignored setting reads as a setting that did nothing.
    """

    @pytest.mark.parametrize(("key", "block", "remedy"), DERIVED_AND_READ_ONLY)
    def test_it_raises_rather_than_ignoring(self, source, key, block, remedy):
        parse = source.split("def _profile_from_wire(", 1)[1].split("\ndef ", 1)[0]
        assert f'if "{key}" in {block}:' in parse, (
            f"{key} is derived; accepting or dropping it silently gives one fact two authorities"
        )
        assert remedy in parse, f"the {key} error must name what to do instead"

    @pytest.mark.parametrize(("key", "block", "_remedy"), DERIVED_AND_READ_ONLY)
    def test_the_refusal_precedes_the_profile_construction(self, source, key, block, _remedy):
        """Validating after building would store the profile and then complain."""
        parse = source.split("def _profile_from_wire(", 1)[1].split("\ndef ", 1)[0]
        assert parse.index(f'if "{key}" in {block}:') < parse.index("return SearchProfile(")


class TestTheFieldCatalogNamesTheOwningProjection:
    """A keyword binding lands on the channel reading the projection that holds the field,
    so an editor writing a selection back has to know the owner.

    Without it the only option available to a client is sniffing the field-id prefix, which
    is precisely the physical-name coupling this catalog exists to remove — and a binding
    placed on the wrong lane is silently unresolvable rather than an error.
    """

    def test_each_catalog_row_carries_its_projection(self, source):
        entry = source.split("def _entry(", 1)[1].split("\n    # Flattened across", 1)[0]
        assert '"projection"' in entry

    def test_it_comes_from_the_keyed_binding_set_not_the_flattening(self, source):
        """``all_bindings()`` merges every projection and DROPS the key, which is fine for
        eligibility and useless for ownership."""
        route = source.split("def list_bindable_fields(", 1)[1]
        assert "bindings.by_projection" in route


class TestTheSemanticToggleIsPreservedWhenOmitted:
    """`retrievalPolicy.showSemanticToggle` omitted must mean unchanged, like
    `semanticDefault`: a PUT that did not restate it used to hide the toggle and stop
    semantic retrieval for the profile."""

    def test_absent_returns_the_stored_value(self, tree):
        node = _function(tree, "_show_semantic_toggle_from_wire")
        assert "existing" in [arg.arg for arg in node.args.kwonlyargs]
        assert "existing.show_semantic_toggle if existing is not None else" in ast.unparse(node)

    def test_the_route_wires_it(self, source):
        construction = source.split("return SearchProfile(", 1)[1]
        assert "_show_semantic_toggle_from_wire(" in construction
        assert 'policy.get("showSemanticToggle", False)' not in source
