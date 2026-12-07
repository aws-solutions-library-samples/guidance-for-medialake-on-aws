"""Authoring a semantic channel: a vector channel pins a ROUTE.

This is the operator-facing half of profile-driven semantic search. The seeded
profile declares vector channels, but a profile an administrator has already edited
is never reverted by a redeploy — ``_put_if_unedited`` writes only while
``revision == 1`` — so on any environment with a curated profile, adding a semantic
lane is an EDIT through this endpoint. If the endpoint cannot express the channel,
"the profile selects it" is not actually available. (Confirmed live: the target
environment's profile sits at revision 3, so the bumped seed was correctly skipped.)

The rule asserted here was INVERTED before the vector index plane existed: it
required ``indexId`` and did not accept ``routeAlias`` at all. That is now backwards.
Minting a revision (``vec-osm-0001-r002``) and repointing the route is the sanctioned
way to change an index's geometry, so a channel pinned to an index id keeps querying
the retired index while every other reader follows the cutover.

**Why this is read statically.** ``routes/search_profiles.py`` does flat,
Lambda-style imports (``from domain.search_profile import ...``) because at runtime
Lambda unpacks the function at ``/var/task`` with no package nesting. The domain
suite's conftest puts only ``src/config/api`` on the path, so importing the route
module here succeeds or fails depending on whether some other test already appended
``src/config`` — order-dependent under xdist, and it duly passed on some workers and
failed on others when this suite was first written as a runtime test. The sibling
``test_search_profile_update_preserves_unauthored`` reads the source for the same
reason. The behaviour itself is covered at runtime where it is importable: the
domain's channel model and both repositories round-trip ``route_alias`` under
``tests/search`` and ``tests/config/infra``.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_SOURCE = (
    pathlib.Path(__file__).resolve().parents[3]
    / "src"
    / "config"
    / "api"
    / "routes"
    / "search_profiles.py"
)


@pytest.fixture(scope="module")
def source() -> str:
    return _SOURCE.read_text()


@pytest.fixture(scope="module")
def channels_fn(source: str) -> ast.FunctionDef:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_channels_from_wire":
            return node
    pytest.fail("_channels_from_wire not found; the authoring parser was renamed")


def _segment(node: ast.AST, source: str) -> str:
    return ast.get_source_segment(source, node) or ""


class TestAVectorChannelPinsItsCorpus:
    def test_route_alias_is_read_from_the_wire(self, channels_fn, source) -> None:
        """Without this the field is silently dropped: the request would be accepted,
        the channel stored with no route, and the lane reported unavailable with the
        operator having supplied exactly what was asked for."""
        body = _segment(channels_fn, source)
        assert 'route_alias=raw.get("routeAlias")' in body

    def test_either_a_route_or_an_index_satisfies_the_pin(self, channels_fn, source) -> None:
        """The corrected rule. Requiring ``indexId`` would reject the route-pinned
        channel the seeder itself writes — the endpoint would refuse the platform's
        own shape."""
        body = _segment(channels_fn, source)
        assert 'raw.get("routeAlias") or raw.get("indexId")' in body

    def test_pinning_neither_is_still_refused(self, channels_fn, source) -> None:
        """Index resolution tie-breaks on ``(not is_default, not is_system,
        created_at)``, so a modality with more than one registered index resolves by
        creation order — and a channel reaching the wrong index queries vectors of a
        width its query embedding does not match, returning nothing rather than
        erroring. The guard has to stay."""
        body = _segment(channels_fn, source)
        assert "must pin routeAlias" in body
        # The refusal is a ValidationError, not a log-and-continue.
        assert "raise ValidationError" in body

    def test_the_requirement_applies_only_to_vector_channels(self, channels_fn, source) -> None:
        """A lexical channel is defined by its projection and bound fields; demanding
        a route from one would make every keyword profile unsavable."""
        body = _segment(channels_fn, source)
        assert "kind is ChannelKind.VECTOR and not (" in body


class TestTheReadRepresentationCarriesItBack:
    def test_route_alias_is_emitted(self, source) -> None:
        """An editor that cannot see the field cannot preserve it: a round trip
        through the UI would drop the route and disable the lane."""
        assert '"routeAlias": c.route_alias,' in source

    def test_it_is_emitted_alongside_index_id_not_instead_of_it(self, source) -> None:
        """Both are shown. The route is what gets queried; the index id records which
        physical index was intended when the channel was authored, and a migration
        comparison pins it deliberately."""
        assert '"routeAlias": c.route_alias,\n                "indexId": c.index_id,' in source
