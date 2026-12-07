"""The person-resolution decision table."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from domain import person_resolution as pr
from domain.person_resolution import Candidate, Observation, decide

WIKI = "https://en.wikipedia.org/wiki/"
_NODE_LAYER = (
    Path(__file__).resolve().parents[4]
    / "layers/node-middleware-python/python/medialake_node_core/entity_identity.py"
)


def _obs(**kw) -> Observation:
    base = {"asset_id": "asset-2", "handle": "SPEAKER_01", "name": "John Smith"}
    return Observation(**{**base, **kw})


def _cand(entity_id: str, **kw) -> Candidate:
    return Candidate(entity_id=entity_id, **kw)


class TestDecide:
    def test_a_shared_encyclopedia_identity_links_a_mover(self):
        key = "wikipedia:en:john smith (economist)"
        d = decide(
            _obs(affiliation="Globex", identity_keys=frozenset({key})),
            [_cand("p-1", affiliations=("Acme",), identity_keys=frozenset({key}))],
        )
        assert (d.outcome, d.rule, d.entity_id) == ("matched", "web_identity", "p-1")

    def test_any_earlier_affiliation_links(self):
        d = decide(_obs(affiliation="Globex"), [_cand("p-1", affiliations=("Acme", "Globex Inc"))])
        assert (d.rule, d.entity_id) == ("affiliation", "p-1")

    def test_a_different_affiliation_alone_is_a_review_not_a_link(self):
        d = decide(_obs(affiliation="Globex"), [_cand("p-1", affiliations=("Acme",))])
        assert (d.outcome, d.entity_id, d.review_with) == ("review", "", ("p-1",))

    def test_a_namesake_without_an_affiliation_is_no_conflict(self):
        d = decide(_obs(affiliation="Globex"), [_cand("p-1")])
        assert (d.outcome, d.review_with) == ("created", ())

    def test_a_name_alone_never_links(self):
        assert decide(_obs(), [_cand("p-1")]).outcome == "uncorroborated"

    def test_the_same_asset_links_a_second_handle(self):
        d = decide(_obs(), [_cand("p-1", asset_ids=frozenset({"asset-2"}))])
        assert (d.rule, d.entity_id) == ("same_asset", "p-1")

    def test_a_kept_distinct_pair_is_neither_linked_by_asset_nor_reviewed_again(self):
        cand = _cand("p-1", affiliations=("Acme",), asset_ids=frozenset({"asset-2"}))
        d = decide(_obs(affiliation="Globex"), [cand], excluded_pairs=["p-1"])
        assert (d.outcome, d.review_with) == ("created", ())

    def test_affiliation_outranks_same_asset(self):
        d = decide(
            _obs(affiliation="Acme"),
            [
                _cand("p-asset", asset_ids=frozenset({"asset-2"})),
                _cand("p-acme", affiliations=("Acme",)),
            ],
        )
        assert d.entity_id == "p-acme"

    def test_several_agreeing_candidates_pick_the_largest_and_report_the_rest(self):
        d = decide(
            _obs(affiliation="Acme"),
            [
                _cand("p-small", affiliations=("Acme",), observation_count=1, created_at="1"),
                _cand("p-big", affiliations=("Acme",), observation_count=4, created_at="2"),
            ],
        )
        assert (d.entity_id, d.duplicates) == ("p-big", ("p-small",))

    def test_a_similar_but_different_organisation_is_not_agreement(self):
        d = decide(_obs(affiliation="Northwind"), [_cand("p-1", affiliations=("Northwind News",))])
        assert d.outcome == "review"


class TestEncyclopediaKeys:
    def test_an_article_about_the_name(self):
        keys = pr.encyclopedia_keys([{"url": WIKI + "John_Smith_(economist)"}], ["John Smith"])
        assert keys == {"wikipedia:en:john smith (economist)"}

    def test_an_article_about_something_else(self):
        assert pr.encyclopedia_keys([{"url": WIKI + "Acme_Corporation"}], ["John Smith"]) == set()

    def test_a_disambiguation_page(self):
        sources = [{"url": WIKI + "John_Smith", "title": "John Smith (disambiguation)"}]
        assert pr.encyclopedia_keys(sources, ["John Smith"]) == set()

    def test_a_wikidata_item(self):
        keys = pr.encyclopedia_keys([{"url": "https://www.wikidata.org/wiki/q42"}], ["Anyone"])
        assert keys == {"wikidata:Q42"}

    def test_another_language(self):
        keys = pr.encyclopedia_keys(
            [{"url": "https://fr.wikipedia.org/wiki/Jean_Dupont"}], ["Jean Dupont"]
        )
        assert keys == {"wikipedia:fr:jean dupont"}


def test_name_forms_are_normalised_sorted_and_unique():
    assert pr.name_forms("John  Smith", ["JOHN SMITH", "J. Smith", ""]) == [
        "j. smith",
        "john smith",
    ]


def _node_layer():
    spec = importlib.util.spec_from_file_location("node_entity_identity", _NODE_LAYER)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # a dataclass resolves its module by name
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "value",
    ["  Dr. John  Smith ", "Müller", "JOHN SMITH,", "Northwind Economics Ltd", "Anne -Katrine"],
)
def test_person_resolution_matches_the_node_layer(value):
    node = _node_layer()
    assert pr.normalise_name(value) == node.normalise_name(value)
    assert pr.comparable(value) == node.comparable(value)
    for other in ("John Smith", "J. Smith", "Northwind", "Muller"):
        for person in (False, True):
            assert pr.name_similarity(value, other, person=person) == node.name_similarity(
                value, other, person=person
            )


def test_the_same_external_id_links_before_anything_else():
    voice = frozenset({("medialake:voice", "asset-2:SPEAKER_01")})
    d = decide(
        _obs(affiliation="Globex", external_ids=voice),
        [_cand("p-acme", affiliations=("Globex",)), _cand("p-voice", external_ids=voice)],
    )
    assert (d.rule, d.entity_id) == ("external_id", "p-voice")


def test_knowledge_base_pointers():
    assert pr.knowledge_base_pointer("wikidata:Q42") == {"provider": "wikidata", "item_id": "Q42"}
    assert pr.knowledge_base_pointer("wikipedia:en:jane doe") == {
        "provider": "wikipedia",
        "item_id": "en:jane doe",
    }
    assert pr.knowledge_base_pointer("wikipedia:en:a#b") is None
    assert pr.knowledge_base_pointer("other:x") is None
