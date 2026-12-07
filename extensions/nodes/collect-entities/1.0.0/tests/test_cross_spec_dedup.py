"""collect-entities 1.4.0: one entity per (type, name) per run.

Defect D-1: a participant, a mention and an on-screen speaker of
one name are three specs of one entity type. Before 1.4.0 each spec searched the
eventually consistent index, missed, and queued its own create, so one run minted the
same person twice. What is pinned:

* the three specs produce ONE create, and every bucket holds the same ``entity_id``;
* the ``lookup`` output is still keyed by spec key;
* an ``affiliated-with`` edge with ``targetKey: organization`` still resolves;
* a later keyed candidate gives an unkeyed queued create its mint key;
* a name-only shared match never overrides an exact external id held elsewhere (an id a
  queued create merely carries is still searched), a shared queued create gains a later
  candidate's compatible external ids, and each bucket keeps its own unverified flag.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_names_state import FakeHttp, FakeScope, FakeState, _run


@pytest.fixture(autouse=True)
def _service_url(monkeypatch):
    # test_names_state's autouse fixture is module-local: importing its fakes does not
    # bring it along.
    monkeypatch.setenv("ENTITY_SERVICE_URL", "https://api.test")


_PERSON_SPECS = [
    {
        "key": "persona",
        "entityTypeId": "person",
        "itemsPath": "participants",
        "namePath": "name",
        "entityEdges": [
            {
                "relationshipType": "affiliated-with",
                "targetKey": "organization",
                "targetNamePath": "affiliation",
            }
        ],
    },
    {
        "key": "mentionedPersona",
        "entityTypeId": "person",
        "itemsPath": "mentioned_people",
        "namePath": "name",
    },
    {
        "key": "onScreenPersona",
        "entityTypeId": "person",
        "itemsPath": "on_screen",
        "namePath": "name",
    },
    {
        "key": "organization",
        "entityTypeId": "organization",
        "itemsPath": "participants",
        "namePath": "affiliation",
    },
]


def _config(specs: list[dict[str, Any]]) -> dict[str, Any]:
    return {"collect": specs, "listPath": "segments", "assetId": "asset-1"}


def _data() -> dict[str, Any]:
    return {
        "segments": [
            {
                "participants": [{"name": "Jensen Huang", "affiliation": "NVIDIA"}],
                "mentioned_people": [{"name": "jensen huang"}],
            },
            {"on_screen": [{"name": "Jensen Huang"}]},
        ]
    }


def _creates(http: FakeHttp, entity_type_id: str) -> list[dict[str, Any]]:
    return [
        p["body"]
        for p in http.posts
        if p["url"].endswith("/v1/entities") and p["body"].get("entityTypeId") == entity_type_id
    ]


class TestCrossSpecDedup:
    def test_three_specs_of_one_name_mint_one_person(self):
        http = FakeHttp()
        out = _run(http, _config(_PERSON_SPECS), FakeState(FakeScope()), _data())

        assert len(_creates(http, "person")) == 1
        ids = {
            out["lookup"]["persona"]["jensen huang"]["entity_id"],
            out["lookup"]["mentionedPersona"]["jensen huang"]["entity_id"],
            out["lookup"]["onScreenPersona"]["jensen huang"]["entity_id"],
        }
        assert len(ids) == 1 and next(iter(ids)).startswith("ent-")

    def test_lookup_keys_are_the_spec_keys(self):
        out = _run(FakeHttp(), _config(_PERSON_SPECS), FakeState(FakeScope()), _data())

        assert set(out["lookup"]) == {s["key"] for s in _PERSON_SPECS}

    def test_affiliation_edge_still_resolves_through_the_organization_key(self):
        http = FakeHttp()
        out = _run(http, _config(_PERSON_SPECS), FakeState(FakeScope()), _data())

        org_id = out["lookup"]["organization"]["nvidia"]["entity_id"]
        links = [
            p["body"]
            for p in http.posts
            if p["url"].endswith("/relationships") and "/assets/" not in p["url"]
        ]
        assert any(
            link.get("relationshipType") == "affiliated-with"
            and link.get("targetEntityId", link.get("targetId")) == org_id
            for link in links
        ), links
        assert out["entity_edges_unresolved"] == []

    def test_a_later_keyed_candidate_gives_the_queued_create_its_mint_key(self):
        specs = [
            {
                "key": "mentionedPersona",
                "entityTypeId": "person",
                "itemsPath": "mentioned_people",
                "namePath": "name",
            },
            {
                "key": "persona",
                "entityTypeId": "person",
                "itemsPath": "participants",
                "namePath": "name",
                "mintKeyTemplate": "{entityTypeId}:{assetId}:{normalizedName}",
            },
        ]
        data = {
            "segments": [
                {
                    "mentioned_people": [{"name": "Ada Lovelace"}],
                    "participants": [{"name": "Ada Lovelace"}],
                }
            ]
        }
        http = FakeHttp()
        _run(http, _config(specs), FakeState(FakeScope()), data)

        creates = _creates(http, "person")
        assert len(creates) == 1
        assert creates[0]["mintKey"] == "person:asset-1:ada-lovelace"

    def test_different_types_of_one_name_stay_apart(self):
        specs = [
            {
                "key": "persona",
                "entityTypeId": "person",
                "itemsPath": "participants",
                "namePath": "name",
            },
            {
                "key": "organization",
                "entityTypeId": "organization",
                "itemsPath": "participants",
                "namePath": "name",
            },
        ]
        data = {"segments": [{"participants": [{"name": "Ford"}]}]}
        http = FakeHttp()
        _run(http, _config(specs), FakeState(FakeScope()), data)

        assert len(_creates(http, "person")) == 1
        assert len(_creates(http, "organization")) == 1


class TestSharedMatchAndExternalIds:
    _SPECS = [
        {
            "key": "mentionedPersona",
            "entityTypeId": "person",
            "itemsPath": "mentioned_people",
            "namePath": "name",
        },
        {
            "key": "guest",
            "entityTypeId": "person",
            "itemsPath": "guests",
            "namePath": "name",
            "externalIdKey": "provider",
            "externalIdTemplate": "{pid}",
        },
    ]

    def test_an_id_held_by_another_entity_outranks_a_shared_name(self):
        data = {
            "segments": [
                {
                    "mentioned_people": [{"name": "Alex Lee"}],
                    "guests": [{"name": "Alex Lee", "pid": "P-2"}],
                }
            ]
        }
        owner = {
            "entityId": "ent-b",
            "entityTypeId": "person",
            "name": "Alexandra Lee",
            "externalIds": {"provider": "P-2"},
        }
        http = FakeHttp(search={"P-2": [owner]})
        out = _run(http, _config(self._SPECS), FakeState(FakeScope()), data)

        assert out["lookup"]["guest"]["alex lee"]["entity_id"] == "ent-b"
        assert out["lookup"]["mentionedPersona"]["alex lee"]["entity_id"] != "ent-b"
        assert len(_creates(http, "person")) == 1

    def test_an_id_held_only_by_a_queued_create_is_still_searched(self):
        specs = [
            {
                "key": "mentionedPersona",
                "entityTypeId": "person",
                "itemsPath": "mentioned_people",
                "namePath": "name",
                "additionalExternalIds": {"provider": "pid"},
            },
            self._SPECS[1],
        ]
        data = {
            "segments": [
                {
                    "mentioned_people": [{"name": "Alex Lee", "pid": "P-2"}],
                    "guests": [{"name": "Alex Lee", "pid": "P-2"}],
                }
            ]
        }
        owner = {
            "entityId": "ent-b",
            "entityTypeId": "person",
            "name": "Alexandra Lee",
            "externalIds": {"provider": "P-2"},
        }
        http = FakeHttp(search={"P-2": [owner]})
        out = _run(http, _config(specs), FakeState(FakeScope()), data)

        assert out["lookup"]["guest"]["alex lee"]["entity_id"] == "ent-b"

    def test_each_bucket_keeps_its_own_unverified_flag(self):
        specs = [
            {
                "key": "persona",
                "entityTypeId": "person",
                "itemsPath": "participants",
                "namePath": "name",
            },
            {
                "key": "mentionedPersona",
                "entityTypeId": "person",
                "itemsPath": "mentioned_people",
                "namePath": "name",
                "unverifiedWhenPath": "guess",
            },
        ]
        data = {
            "segments": [
                {
                    "participants": [{"name": "Ada Lovelace"}],
                    "mentioned_people": [{"name": "Ada Lovelace", "guess": True}],
                }
            ]
        }
        out = _run(FakeHttp(), _config(specs), FakeState(FakeScope()), data)

        persona = out["lookup"]["persona"]["ada lovelace"]
        mention = out["lookup"]["mentionedPersona"]["ada lovelace"]
        assert persona["entity_id"] == mention["entity_id"]
        assert persona["unverified"] is False and mention["unverified"] is True

    def test_a_shared_queued_create_gains_the_later_candidates_id(self):
        data = {
            "segments": [
                {
                    "mentioned_people": [{"name": "Ada Lovelace"}],
                    "guests": [{"name": "Ada Lovelace", "pid": "P-9"}],
                }
            ]
        }
        http = FakeHttp()
        _run(http, _config(self._SPECS), FakeState(FakeScope()), data)

        creates = _creates(http, "person")
        assert len(creates) == 1
        assert creates[0]["externalIds"] == {"provider": "P-9"}
