"""Dedupe Items: keys, normalisation, grouping, merge rules, index, and the contract."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__
_MANIFEST = json.loads((Path(__file__).parents[1] / "node-manifest.json").read_text())


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    node_id: str = "dedupe-items"
    instance_id: str = "n_dedupe"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _dedupe(items: Any, **config: Any) -> dict[str, Any]:
    config.setdefault("keys", ["name"])
    data = {"items": items} if config.get("itemsPath", "items") == "items" else items
    out = _run(FakeCtx(config=config), NodeInput(data=data))
    assert out.status == "success"
    return out.data


MENTIONS = [
    {"name": "Politics", "type": "topic"},
    {"name": " politics. ", "type": "topic"},
    {"name": "Apple", "type": "topic"},
    {"name": "Apple", "type": "organization"},
    {"name": "Sen. Ty Sutton", "type": "person"},
    {"name": "Ty Sutton", "type": "person"},
]


class TestKeys:
    def test_basic_normalisation_merges_spelling_noise(self):
        out = _dedupe(MENTIONS[:2])
        assert out["counts"] == {"input": 2, "output": 1, "duplicates": 1, "unkeyed": 0}
        assert out["items"][0]["name"] == "Politics"
        assert out["index"] == [0, 0]

    def test_group_by_keeps_types_apart(self):
        out = _dedupe(MENTIONS[2:4], groupBy="type")
        assert out["counts"]["output"] == 2

    def test_without_group_by_same_name_merges(self):
        assert _dedupe(MENTIONS[2:4])["counts"]["output"] == 1

    def test_names_mode_drops_titles(self):
        assert _dedupe(MENTIONS[4:], normalise="basic")["counts"]["output"] == 2
        assert _dedupe(MENTIONS[4:], normalise="names")["counts"]["output"] == 1

    def test_none_mode_is_exact_after_trim(self):
        out = _dedupe([{"name": "A "}, {"name": "A"}, {"name": "a"}], normalise="none")
        assert out["counts"]["output"] == 2

    def test_first_key_with_a_value_wins_and_fields_never_cross(self):
        items = [
            {"externalId": "spk-1", "name": "Anchor"},
            {"externalId": "spk-1", "name": "Anchor Two"},
            {"name": "Anchor"},
        ]
        out = _dedupe(items, keys=["externalId", "name"])
        # Same id merges; the id-keyed "Anchor" does not swallow the name-keyed one.
        assert out["index"] == [0, 0, 1]

    def test_unkeyed_items_are_kept_and_counted(self):
        out = _dedupe([{"name": ""}, {"other": 1}, {"name": "x"}])
        assert out["counts"] == {"input": 3, "output": 3, "duplicates": 0, "unkeyed": 2}

    def test_nested_and_indexed_paths(self):
        items = [{"who": {"ids": ["a"]}}, {"who": {"ids": ["a", "b"]}}]
        assert _dedupe(items, keys=["who.ids.0"])["counts"]["output"] == 1

    def test_numbers_and_strings_do_not_collide(self):
        assert _dedupe([{"name": 1}, {"name": "1"}])["counts"]["output"] == 2


class TestMerge:
    ITEMS = [
        {"name": "Fed", "aliases": ["FRB"], "confidence": 0.4, "bio": "short"},
        {
            "name": "fed",
            "aliases": ["Federal Reserve", "frb"],
            "confidence": 0.9,
            "bio": "longer bio",
        },
    ]

    def test_rules(self):
        out = _dedupe(
            self.ITEMS,
            merge={"aliases": "union", "confidence": "max", "bio": "longest", "name": "last"},
        )
        entry = out["items"][0]
        assert entry["aliases"] == ["FRB", "Federal Reserve"]
        assert entry["confidence"] == 0.9
        assert entry["bio"] == "longer bio"
        assert entry["name"] == "fed"
        assert entry["_sources"] == [0, 1]

    def test_min_and_nested_target(self):
        items = [{"name": "x", "s": {"t": 5}}, {"name": "x", "s": {"t": 2}}]
        assert _dedupe(items, merge={"s.t": "min"})["items"][0]["s"]["t"] == 2

    def test_input_is_not_mutated(self):
        items = json.loads(json.dumps(self.ITEMS))
        _dedupe(items, merge={"aliases": "union"})
        assert items == self.ITEMS

    def test_sources_can_be_turned_off_or_renamed(self):
        assert "_sources" not in _dedupe(self.ITEMS, keepSources=False)["items"][0]
        assert _dedupe(self.ITEMS, sourcesField="from")["items"][0]["from"] == [0, 1]


class TestInputShape:
    def test_root_list(self):
        out = _run(
            FakeCtx(config={"keys": ["name"], "itemsPath": ""}),
            NodeInput(data=[{"name": "a"}, {"name": "A"}]),
        )
        assert out.data["counts"]["output"] == 1

    def test_scalars_in_the_list(self):
        out = _run(
            FakeCtx(config={"keys": ["0"], "itemsPath": "items"}),
            NodeInput(data={"items": [["a"], ["A"], "x"]}),
        )
        assert out.data["counts"] == {"input": 3, "output": 2, "duplicates": 1, "unkeyed": 1}

    @pytest.mark.parametrize(
        ("config", "data", "message"),
        [
            ({"keys": []}, {"items": []}, "keys"),
            ({"keys": ["n"], "normalise": "fuzzy"}, {"items": []}, "normalise"),
            ({"keys": ["n"], "merge": {"n": "sum"}}, {"items": []}, "merge rule"),
            ({"keys": ["n"], "merge": "{bad"}, {"items": []}, "not valid JSON"),
            ({"keys": ["n"]}, {"other": []}, "no list"),
            ({"keys": ["n"]}, {"items": {"a": 1}}, "not a list"),
        ],
    )
    def test_bad_config_and_input_fail_permanently(self, config, data, message):
        with pytest.raises(NodeContractError, match=message):
            _run(FakeCtx(config=config), NodeInput(data=data))

    def test_too_many_items(self, monkeypatch):
        monkeypatch.setattr(h, "MAX_ITEMS", 2)
        with pytest.raises(NodeContractError, match="map-items"):
            _dedupe([{"name": str(i)} for i in range(3)])

    def test_keys_as_a_comma_string(self):
        out = _dedupe([{"a": "1"}, {"b": "1"}], keys="a, b")
        assert out["counts"]["output"] == 2


class TestContract:
    def test_output_matches_the_manifest(self):
        assert_output_matches_manifest(_dedupe(MENTIONS), _MANIFEST)

    def test_map_safe_declarations(self):
        assert _MANIFEST["write_scope"] == "read_only"
        assert _MANIFEST["map_compatible"] is True
        assert _MANIFEST["deterministic"] is True
