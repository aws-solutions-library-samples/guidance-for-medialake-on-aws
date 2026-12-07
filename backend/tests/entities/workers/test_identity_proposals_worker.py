"""The identity proposals worker: the resolution review queue's only consumer (D-2).

Each ``resolver._send_to_review_queue`` message becomes a ``name.variant`` proposal unless
a person is gone or merged, or the pair is already kept distinct. Nothing is merged.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from workers.identity_proposals import handler as h


def _person(entity_id: str, name: str, **extra):
    # The worker proposes only between two persons, so a fixture person carries the type.
    return {
        "entity_id": entity_id,
        "entity_type_id": h.PERSON_TYPE,
        "name": name,
        "aliases": [],
        "asset_count": 3,
        **extra,
    }


@pytest.fixture
def world(monkeypatch):
    people: dict[str, dict] = {}
    exclusions: list[dict] = []
    proposals: list[dict] = []

    entities = MagicMock()
    entities.get.side_effect = lambda tenant_id, entity_id, with_metadata=True: people.get(
        entity_id
    )
    identity = MagicMock()
    identity.list_match_exclusions.side_effect = lambda tenant_id, ids: [
        row for row in exclusions if row["entity_id"] in ids
    ]
    repo = MagicMock()
    repo.put_name_proposal.side_effect = lambda tenant_id, **kw: (
        proposals.append(kw) or f"{min(kw['a'], kw['b'])}~{max(kw['a'], kw['b'])}"
    )
    monkeypatch.setattr(h, "_entities", entities)
    monkeypatch.setattr(h, "_identity", identity)
    monkeypatch.setattr(h, "_proposals", repo)
    return {"people": people, "exclusions": exclusions, "proposals": proposals}


def _message(a="e-1", b="e-2", **extra):
    return {
        "tenant_id": "t-1",
        "candidate_entity_id": a,
        "new_entity_id": b,
        "score": 0.0,
        "name_similarity": 0.81,
        "proposed_action": "review",
        **extra,
    }


class TestProcessMessage:
    def test_a_review_message_becomes_a_name_variant_proposal(self, world):
        world["people"].update(
            {"e-1": _person("e-1", "Jensen Huang"), "e-2": _person("e-2", "Jensenwan")}
        )
        assert h.process_message(_message()) == "proposed"
        proposal = world["proposals"][0]
        assert (proposal["a_name"], proposal["b_name"]) == ("Jensen Huang", "Jensenwan")
        assert proposal["name_similarity"] == pytest.approx(0.81)
        assert proposal["a_asset_count"] == 3

    def test_a_high_score_merge_proposal_is_still_only_a_proposal(self, world):
        world["people"].update({"e-1": _person("e-1", "A"), "e-2": _person("e-2", "A")})
        assert h.process_message(_message(proposed_action="merge", score=0.95)) == "proposed"

    @pytest.mark.parametrize("gone", [None, {"status": "deleted"}, {"lifecycle_state": "merged"}])
    def test_a_gone_or_merged_person_is_dropped(self, world, gone):
        world["people"]["e-1"] = _person("e-1", "A")
        if gone is not None:
            world["people"]["e-2"] = _person("e-2", "B", **gone)
        assert h.process_message(_message()) == "gone"
        assert world["proposals"] == []

    def test_a_pair_kept_distinct_is_dropped(self, world):
        world["people"].update({"e-1": _person("e-1", "A"), "e-2": _person("e-2", "B")})
        world["exclusions"].append({"entity_id": "e-1", "other_entity_id": "e-2"})
        assert h.process_message(_message()) == "excluded"

    def test_a_repeat_is_reported_as_existing(self, world, monkeypatch):
        world["people"].update({"e-1": _person("e-1", "A"), "e-2": _person("e-2", "B")})
        h._proposals.put_name_proposal.side_effect = lambda *a, **k: None
        assert h.process_message(_message()) == "exists"


class TestBatch:
    def test_a_bad_message_fails_alone(self, world):
        world["people"].update({"e-1": _person("e-1", "A"), "e-2": _person("e-2", "B")})
        event = {
            "Records": [
                {"messageId": "m-1", "body": json.dumps(_message())},
                {"messageId": "m-2", "body": json.dumps({"tenant_id": "t-1"})},
            ]
        }
        result = h.handler(event, MagicMock())
        assert result == {"batchItemFailures": [{"itemIdentifier": "m-2"}]}
