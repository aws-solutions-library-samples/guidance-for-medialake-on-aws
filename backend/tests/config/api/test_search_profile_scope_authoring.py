"""The ``scope`` and trimmed ``entities`` blocks at the authoring edge.

Executed out of the route source, for the same reason as
``test_search_profile_syntax_authoring``: the route's flat Lambda imports cannot be imported
reliably under xdist, and asserting on source text cannot prove validation.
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
def fns():
    if str(_DOMAIN) not in sys.path:
        sys.path.insert(0, str(_DOMAIN))
    from domain.search_profile import (
        ASSET_COMBINATIONS,
        LINK_DEPTHS,
        EntitySettings,
        ScopePolicy,
        SearchProfile,
        SearchScope,
    )

    tree = ast.parse(_SOURCE.read_text())
    wanted = {"_scope_from_wire", "_entities_from_wire"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    assert len(nodes) == 2, "a parser was renamed or moved"
    ns = {
        "ASSET_COMBINATIONS": ASSET_COMBINATIONS,
        "LINK_DEPTHS": LINK_DEPTHS,
        "EntitySettings": EntitySettings,
        "ScopePolicy": ScopePolicy,
        "SearchScope": SearchScope,
        "SearchProfile": SearchProfile,
        "ValidationError": _ValidationError,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(_SOURCE), "exec"), ns)
    return ns["_scope_from_wire"], ns["_entities_from_wire"], ScopePolicy, SearchScope


class TestScope:
    def test_absent_is_the_default(self, fns):
        scope, _, ScopePolicy, _ = fns
        assert scope(None) == ScopePolicy()

    def test_parses(self, fns):
        scope, _, _, SearchScope = fns
        policy = scope({"defaultScope": "entities", "userSelectable": False})
        assert (policy.default_scope, policy.user_selectable) == (SearchScope.ENTITIES, False)

    @pytest.mark.parametrize(
        "raw", [{"defaultScope": "lens"}, {"defaultScope": "Assets"}, {"userSelectable": "no"}, []]
    )
    def test_refused(self, fns, raw):
        scope, *_ = fns
        with pytest.raises(_ValidationError):
            scope(raw)


class TestEntities:
    @pytest.mark.parametrize("key", ["enabled", "defaultLens", "lensSelectable"])
    def test_a_retired_key_is_refused_by_name(self, fns, key):
        _, entities, *_ = fns
        with pytest.raises(_ValidationError, match=rf"entities\.{key} was removed"):
            entities({key: True})

    def test_filter_behaviour_parses(self, fns):
        _, entities, *_ = fns
        parsed = entities(
            {"scopeTypes": ["person", "person"], "assetCombination": "none", "linkDepth": "direct"}
        )
        assert parsed.scope_types == ("person",)
        assert parsed.asset_combination == "none"
        assert parsed.link_depth == "direct"
        assert parsed.narrows_media is False
        assert parsed.entity_field_ids == ("asset.entitiesDirect", "asset.entityTypesDirect")

    def test_defaults_are_and_at_related_depth(self, fns):
        _, entities, *_ = fns
        parsed = entities({})
        assert (parsed.asset_combination, parsed.link_depth) == ("and", "related")
        assert parsed.entity_field_ids == ("asset.entities", "asset.entityTypes")

    @pytest.mark.parametrize(
        "raw",
        [{"assetCombination": "boost"}, {"assetCombination": True}, {"linkDepth": "graph"}],
    )
    def test_unknown_modes_are_refused(self, fns, raw):
        _, entities, *_ = fns
        with pytest.raises(_ValidationError):
            entities(raw)

    def test_filter_assets_by_entity_is_refused_by_name(self, fns):
        _, entities, *_ = fns
        with pytest.raises(_ValidationError, match="filterAssetsByEntity was removed"):
            entities({"filterAssetsByEntity": False})


def test_the_profile_parser_reads_and_the_wire_writes_scope():
    source = _SOURCE.read_text()
    assert 'scope=_scope_from_wire(body.get("scope"), existing=existing)' in source
    assert '"scope": profile.scope.as_dict(),' in source
