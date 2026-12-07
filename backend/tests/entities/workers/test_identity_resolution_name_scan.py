"""The one-off name-variant scan (person-faces).

* blocking compares persons that share a token or a 4-character token prefix, so the glued
  "Jensenwan" meets "Jensen Huang";
* a block above 200 persons is split by a second prefix, and one that stays too large is
  skipped and counted;
* the scan only sends review messages: a pair it scores 0.95 is one review message and no
  merge.
"""

from __future__ import annotations

from workers.identity_resolution import name_scan
from workers.identity_resolution.name_match import tokens
from workers.identity_resolution.resolver import NAME_SIMILARITY_REVIEW_THRESHOLD


def _person(entity_id: str, *names: str) -> name_scan.Person:
    return name_scan.Person(entity_id=entity_id, names=tuple(names))


class TestTokens:
    def test_tokens_is_the_public_tokeniser(self):
        assert tokens("J.D. Vance") == ["jd", "vance"]


class TestBlocking:
    def test_a_glued_variant_is_compared_through_its_prefix(self):
        plan = name_scan.plan_pairs(
            [_person("e-1", "Jensenwan"), _person("e-2", "Jensen Huang"), _person("e-3", "Ada")]
        )
        assert ("e-1", "e-2") in plan.pairs
        assert all("e-3" not in pair for pair in plan.pairs)

    def test_persons_sharing_nothing_are_never_compared(self):
        plan = name_scan.plan_pairs(
            [_person("e-1", "Grace Hopper"), _person("e-2", "Ada Lovelace")]
        )
        assert plan.pairs == []

    def test_a_pair_in_several_blocks_is_compared_once(self):
        plan = name_scan.plan_pairs(
            [_person("e-1", "Jensen Huang"), _person("e-2", "Jensen Huang")]
        )
        assert plan.pairs == [("e-1", "e-2")]

    def test_a_250_person_block_is_split_by_a_second_prefix(self):
        persons = [_person(f"e-{n:03d}", f"John Surname{n:03d}x") for n in range(250)]
        # Two of them share a second token prefix, so the split block still pairs them.
        persons.append(_person("e-900", "John Smithers"))
        persons.append(_person("e-901", "John Smithson"))
        plan = name_scan.plan_pairs(persons)
        assert plan.blocks_split >= 1
        assert ("e-900", "e-901") in plan.pairs
        # The 252-strong "john" block itself was never compared pairwise.
        assert len(plan.pairs) < 252 * 251 // 2

    def test_pairs_are_capped(self, monkeypatch):
        monkeypatch.setattr(name_scan, "MAX_PAIRS", 3)
        plan = name_scan.plan_pairs([_person(f"e-{n}", "Jensen Huang") for n in range(4)])
        assert len(plan.pairs) == 3 and plan.pairs_remaining == 3


class TestScanNeverMerges:
    def test_a_high_scoring_pair_is_one_review_message(self):
        sent: list[dict] = []
        counts = name_scan.propose_pairs(
            [_person("e-1", "Jensen Huang"), _person("e-2", "Jensen Huang")],
            tenant_id="default",
            threshold=NAME_SIMILARITY_REVIEW_THRESHOLD,
            send=lambda **kwargs: sent.append(kwargs),
        )
        assert counts["proposed"] == 1
        assert len(sent) == 1
        assert sent[0]["proposed_action"] == "review"
        assert sent[0]["name_similarity"] >= 0.95

    def test_the_handler_branch_calls_only_the_review_queue(self, monkeypatch):
        from workers.identity_resolution import handler as h
        from workers.identity_resolution import resolver

        sent: list[dict] = []
        monkeypatch.setattr(resolver, "_send_to_review_queue", lambda **kw: sent.append(kw))
        monkeypatch.setattr(
            resolver,
            "evaluate_resolution",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("the scan must never resolve")),
        )

        class FakeSearch:
            def search(self, index, body):  # noqa: ARG002
                if body.get("search_after"):
                    return {"hits": {"hits": []}}
                return {
                    "hits": {
                        "hits": [
                            {
                                "_source": {"entity_id": "e-1", "name": "Jensen Huang"},
                                "sort": ["e-1"],
                            },
                            {"_source": {"entity_id": "e-2", "name": "Jensenwan"}, "sort": ["e-2"]},
                        ]
                    }
                }

        monkeypatch.setattr(h, "_get_opensearch_client", lambda: FakeSearch())
        counts = h._run_name_scan("default", "person")
        assert counts["persons"] == 2
        assert all(m["proposed_action"] == "review" for m in sent)
