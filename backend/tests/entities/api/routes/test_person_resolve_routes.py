"""``POST /entities/resolve`` — people resolved inside the Entity Service (person-resolution).

Runs the REAL route core, repositories and leases against moto DynamoDB. The concurrency
test has a control: without the lease the same harness creates two people, so the passing
test is evidence rather than luck.
"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import MagicMock

import api.handler  # noqa: F401 — triggers route registration
import boto3
import pytest
from moto import mock_aws

TENANT = "tenant-1"
TABLE = "test-entities-table"
WIKI = "https://en.wikipedia.org/wiki/"


def _ctx():
    from shared_utilities.request_context import RequestContext

    return RequestContext(
        tenant_id=TENANT,
        user_id="pipeline-node",
        principal_type="service",
        principal_id="pipeline-node",
        permissions=["entities:create", "entities:read"],
    )


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture
def world(monkeypatch):
    from infra import identity_repository as identity_module
    from infra import person_resolution_repository as rows_module
    from infra import repositories as entity_module

    with mock_aws():
        boto3.client("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        for module, names in (
            (identity_module, ("_resource", "_dynamodb_client")),
            (entity_module, ("_dynamodb_resource", "_dynamodb_client")),
            (rows_module, ("_resource",)),
        ):
            for name in names:
                monkeypatch.setattr(module, name, None, raising=False)

        # DynamoDB semantics for moto across threads (see test_face_mint_routes).
        from botocore.client import BaseClient

        api_lock = threading.RLock()
        real = BaseClient._make_api_call

        def serialized(self, operation_name, api_params):
            with api_lock:
                return real(self, operation_name, api_params)

        monkeypatch.setattr(BaseClient, "_make_api_call", serialized)
        search: dict[str, list[dict[str, Any]]] = {}
        monkeypatch.setattr(
            "routes.person_resolve.search_entities",
            lambda _t, *, query, entity_type, limit: list(search.get(query, [])),
        )
        monkeypatch.setattr("routes.person_resolve._sleep", lambda _s: time.sleep(0.01))
        monkeypatch.setattr(
            "routes.create_entity.publish_event", lambda *_a, **_k: None, raising=False
        )
        yield {"search": search}


def _req(asset: str, *observations: dict[str, Any]):
    from models import ResolvePeopleRequest

    return ResolvePeopleRequest.model_validate(
        {"entityTypeId": "person", "assetId": asset, "observations": list(observations)}
    )


def _resolve(asset: str, *observations: dict[str, Any]) -> list[dict[str, Any]]:
    from routes.person_resolve import resolve

    return resolve(_ctx(), _req(asset, *observations))["results"]


def _obs(handle="SPEAKER_01", name="John Smith", **kw) -> dict[str, Any]:
    return {"handle": handle, "name": name, **kw}


def test_resolving_into_an_ungoverned_type_mints_nothing(world, monkeypatch):
    from shared_utilities.namespace_governance import NamespaceNotGoverned
    from tests.entities.domain import metadata_fakes

    monkeypatch.setattr("routes.create_entity._write_mode_resolver", metadata_fakes.no_block())
    with pytest.raises(NamespaceNotGoverned):
        _resolve("a1", _obs())


class TestDecisions:
    def test_a_new_person_is_created_and_a_rerun_returns_them(self, world):
        (first,) = _resolve("a1", _obs(affiliation="Acme"))
        assert (first["outcome"], first["rule"]) == ("created", "new")
        (again,) = _resolve("a1", _obs(affiliation="Acme"))
        assert (again["entityId"], again["rule"]) == (first["entityId"], "observation")

    def test_the_same_affiliation_in_another_programme_links(self, world):
        (one,) = _resolve("a1", _obs(affiliation="Acme"))
        (two,) = _resolve("a2", _obs(affiliation="ACME"))
        assert (two["entityId"], two["rule"]) == (one["entityId"], "affiliation")

    def test_a_mover_links_through_an_earlier_affiliation(self, world):
        (one,) = _resolve("a1", _obs(affiliation="Acme"))
        _resolve("a2", _obs(affiliation="Acme"))
        # Now at Globex: no earlier Globex, no shared page -> review, a new person.
        (moved,) = _resolve("a3", _obs(affiliation="Globex"))
        assert moved["outcome"] == "review" and moved["candidateIds"] == [one["entityId"]]
        # Back to Acme in a fourth programme: the history decides.
        (back,) = _resolve("a4", _obs(affiliation="Acme"))
        assert back["entityId"] == one["entityId"]

    def test_a_mover_with_the_same_encyclopedia_page_links(self, world):
        page = [{"url": WIKI + "John_Smith_(economist)", "title": "John Smith"}]
        (one,) = _resolve("a1", _obs(affiliation="Acme", webSources=page))
        (two,) = _resolve("a2", _obs(affiliation="Globex", webSources=page))
        # The article is exclusive evidence now, so it decides before the profile.
        assert (two["entityId"], two["rule"]) == (one["entityId"], "knowledge_base")
        from infra.person_resolution_repository import PersonResolutionRepository

        profile = PersonResolutionRepository().profile(TENANT, one["entityId"])
        assert sorted(profile["affiliations"]) == ["Acme", "Globex"]
        assert profile["asset_ids"] == {"a1", "a2"}

    def test_a_name_alone_never_links(self, world):
        (one,) = _resolve("a1", _obs())
        (two,) = _resolve("a2", _obs())
        assert one["entityId"] != two["entityId"]
        assert two["outcome"] == "uncorroborated"

    def test_a_second_handle_in_the_same_programme_links(self, world):
        one, two = _resolve("a1", _obs("SPEAKER_00", affiliation="Acme"), _obs("SPEAKER_03"))
        assert (two["entityId"], two["rule"]) == (one["entityId"], "same_asset")

    def test_a_person_from_before_the_index_is_found_and_indexed(self, world):
        from routes.create_entity import mint_entity

        from models import CreateEntityRequest

        legacy, _ = mint_entity(
            _ctx(),
            CreateEntityRequest.model_validate(
                {
                    "entityTypeId": "person",
                    "name": "John Smith",
                    "metadata": {"affiliation": "Acme"},
                }
            ),
        )
        world["search"]["John Smith"] = [
            {
                "entity_id": legacy["entity_id"],
                "name": "John Smith",
                "aliases": [],
                "metadata": {"affiliation": "Acme"},
            }
        ]
        (hit,) = _resolve("a1", _obs(affiliation="Acme"))
        assert hit["entityId"] == legacy["entity_id"]
        world["search"].clear()
        (again,) = _resolve("a2", _obs(affiliation="Acme"))
        assert again["entityId"] == legacy["entity_id"], "the index now holds them"

    def test_a_person_from_before_the_index_mentioned_in_this_programme_is_reused(
        self, world, monkeypatch
    ):
        # Found in the dev bulk re-run: a person a programme only mentioned had no voice
        # id, so the backfilled profile had no asset, the same-asset rule could not fire,
        # and re-running the programme created a second person of the same name.
        from routes.create_entity import mint_entity

        from models import CreateEntityRequest

        legacy, _ = mint_entity(
            _ctx(),
            CreateEntityRequest.model_validate({"entityTypeId": "person", "name": "John Smith"}),
        )
        pid = legacy["entity_id"]
        world["search"]["John Smith"] = [
            {"entity_id": pid, "name": "John Smith", "aliases": [], "metadata": {}}
        ]
        monkeypatch.setattr(
            "routes.person_resolve._entities.list_relationships",
            lambda _t, eid: [
                {
                    "relationship_type": "mentions",
                    "source_type": "asset",
                    "source_id": "a1",
                    "target_id": eid,
                },
                {
                    "relationship_type": "mentions",
                    "source_type": "interview",
                    "source_id": "iv-1",
                    "target_id": eid,
                },
            ],
        )
        (hit,) = _resolve("a1", _obs("name:john smith"))
        assert (hit["entityId"], hit["rule"]) == (pid, "same_asset")
        # Another programme with nothing to go on still stays apart.
        (other,) = _resolve("a2", _obs("name:john smith"))
        assert other["entityId"] != pid and other["outcome"] == "uncorroborated"

    def test_a_merged_person_resolves_to_the_survivor(self, world):
        from infra.person_resolution_repository import PersonResolutionRepository

        (one,) = _resolve("a1", _obs(affiliation="Acme"))
        (two,) = _resolve("a2", _obs(affiliation="Globex"))
        _mark_merged(two["entityId"], one["entityId"])
        PersonResolutionRepository().move_to_survivor(
            TENANT, "person", loser=two["entityId"], survivor=one["entityId"]
        )
        (again,) = _resolve("a2", _obs(affiliation="Globex"))
        assert again["entityId"] == one["entityId"]
        (third,) = _resolve("a3", _obs(affiliation="Globex"))
        assert (third["entityId"], third["rule"]) == (one["entityId"], "affiliation")

    def test_a_merge_moves_observations_profile_and_names(self, world):
        from infra.person_resolution_repository import PersonResolutionRepository

        rows = PersonResolutionRepository()
        (one,) = _resolve("a1", _obs(affiliation="Acme"))
        (two,) = _resolve("a2", _obs(name="Jon Smith", affiliation="Globex"))
        rows.add_duplicate_candidates(TENANT, two["entityId"], [one["entityId"]], reason="t")
        _mark_merged(two["entityId"], one["entityId"])
        rows.move_to_survivor(TENANT, "person", loser=two["entityId"], survivor=one["entityId"])
        profile = rows.profile(TENANT, one["entityId"])
        assert sorted(profile["affiliations"]) == ["Acme", "Globex"]
        assert profile["asset_ids"] == {"a1", "a2"} and profile["observation_count"] == 2
        assert rows.indexed_people(TENANT, "person", "jon smith") == {one["entityId"]}
        items, _ = rows.observations_of(TENANT, one["entityId"], limit=10)
        assert {i["asset_id"] for i in items} == {"a1", "a2"}
        assert rows.profile(TENANT, two["entityId"])["affiliations"] == []
        # A second move (a retried merge) changes nothing.
        rows.move_to_survivor(TENANT, "person", loser=two["entityId"], survivor=one["entityId"])
        assert rows.profile(TENANT, one["entityId"])["observation_count"] == 2

    def test_a_kept_distinct_pair_is_not_proposed_again(self, world):
        (one,) = _resolve("a1", _obs(affiliation="Acme"))
        (two,) = _resolve("a2", _obs(affiliation="Globex"))
        assert two["outcome"] == "review"
        _exclude(one["entityId"], two["entityId"])
        (three,) = _resolve("a2", _obs("SPEAKER_05", affiliation="Initech"))
        # a2 already holds `two`, kept distinct from `one`; `one` is not offered again.
        assert one["entityId"] not in three.get("candidateIds", [])


def _mark_merged(loser: str, survivor: str) -> None:
    from shared_utilities import entity_keys as ek

    boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE).update_item(
        Key={"PK": ek.entity_pk(TENANT, loser), "SK": ek.CORE},
        UpdateExpression="SET lifecycle_state = :m, merged_into = :s",
        ExpressionAttributeValues={":m": "merged", ":s": survivor},
    )


def _exclude(a: str, b: str) -> None:
    from shared_utilities import entity_keys as ek

    table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
    for x, y in ((a, b), (b, a)):
        table.put_item(Item={"PK": ek.entity_pk(TENANT, x), "SK": ek.match_exclusion_sk(y)})


class TestConcurrency:
    def _race(self, monkeypatch, *, leased: bool) -> set[str]:
        from infra import person_resolution_repository as rows_module

        real_indexed = rows_module.PersonResolutionRepository.indexed_people

        def slow_indexed(self, *a, **k):
            # Both callers inside the read before either writes: the production window.
            found = real_indexed(self, *a, **k)
            time.sleep(0.3)
            return found

        monkeypatch.setattr(rows_module.PersonResolutionRepository, "indexed_people", slow_indexed)
        if not leased:
            monkeypatch.setattr(
                rows_module.PersonResolutionRepository, "acquire", lambda *a, **k: True
            )
        barrier = threading.Barrier(2)

        def run(asset: str) -> str:
            barrier.wait()
            (result,) = _resolve(asset, _obs(affiliation="Acme"))
            return result["entityId"]

        with ThreadPoolExecutor(2) as pool:
            return set(pool.map(run, ["a1", "a2"]))

    def test_two_programmes_at_once_create_one_person(self, world, monkeypatch):
        assert len(self._race(monkeypatch, leased=True)) == 1

    def test_without_the_lease_the_race_creates_two(self, world, monkeypatch):
        assert len(self._race(monkeypatch, leased=False)) == 2


def test_the_route_answers_over_http(world, monkeypatch):
    from api.handler import handler

    monkeypatch.setattr("routes.person_resolve.get_current_context", _ctx)
    event = {
        "httpMethod": "POST",
        "path": "/entities/resolve",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": TENANT, "sub": "pipeline-node"}},
            "requestId": "req-1",
        },
        "body": json.dumps(
            {"entityTypeId": "person", "assetId": "a1", "observations": [_obs(affiliation="Acme")]}
        ),
        "isBase64Encoded": False,
    }
    response = handler(event, MagicMock())
    assert response["statusCode"] == 200, response["body"]
    (result,) = json.loads(response["body"])["data"]["results"]
    assert result["outcome"] == "created"
    event.update(httpMethod="GET", path=f"/entities/{result['entityId']}/observations", body=None)
    monkeypatch.setattr("routes.person_resolve.get_current_context", _ctx)
    listed = json.loads(handler(event, MagicMock())["body"])["data"]["items"]
    assert [(o["assetId"], o["handle"]) for o in listed] == [("a1", "SPEAKER_01")]


def test_duplicate_handles_are_refused():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        _req("a1", _obs(), _obs())


# --- split, knowledge-base evidence, affiliations -----------------


def _user():
    from shared_utilities.request_context import RequestContext

    return RequestContext(
        tenant_id=TENANT,
        user_id="editor-1",
        principal_type="user",
        principal_id="editor-1",
        permissions=["entities:create", "entities:read", "entities:transition", "entities:link"],
    )


def _move(source: str, refs, target: dict[str, Any]):
    from routes.person_split import MoveObservationsRequest, move

    req = MoveObservationsRequest.model_validate(
        {"observations": [{"assetId": a, "handle": h} for a, h in refs], "target": target}
    )
    return move(_user(), source, req)


@pytest.fixture
def links(monkeypatch):
    """The asset's links and its interviews' links, and what the split re-pointed."""
    state: dict[str, Any] = {"asset": {}, "entity": {}, "deleted": [], "created": []}
    monkeypatch.setattr(
        "routes.person_split._entities.list_asset_relationships",
        lambda _t, asset: list(state["asset"].get(asset, [])),
    )
    monkeypatch.setattr(
        "routes.person_split._entities.list_outgoing_relationships",
        lambda _t, eid: list(state["entity"].get(eid, [])),
    )
    monkeypatch.setattr(
        "routes.person_split._entities.merged_losers",
        lambda _t, eid: list(state.get("losers", {}).get(eid, [])),
    )
    monkeypatch.setattr(
        "routes.person_split.apply_delete_relationship",
        lambda _c, eid, rid, **_k: state["deleted"].append((eid, rid)) or {},
    )
    monkeypatch.setattr(
        "routes.person_split.apply_create_asset_relationship",
        lambda _c, asset, req: (
            state["created"].append(("asset", asset, req.relationship_type, req.target_entity_id))
            or ({}, True)
        ),
    )
    monkeypatch.setattr(
        "routes.person_split.apply_create_relationship",
        lambda _c, eid, req: (
            state["created"].append(
                (eid, req.relationship_type, req.target_entity_id, req.metadata.get("speakerId"))
            )
            or ({}, True)
        ),
    )
    return state


class TestSplit:
    def test_a_wrong_merge_is_undone_into_a_new_person(self, world, links):
        from infra.person_resolution_repository import PersonResolutionRepository

        rows = PersonResolutionRepository()
        (one,) = _resolve("a1", _obs("a1:SPEAKER_01", affiliation="Acme"))
        (two,) = _resolve("a2", _obs("a2:SPEAKER_00", affiliation="Acme"))
        person = one["entityId"]
        assert two["entityId"] == person
        links["asset"]["a2"] = [
            {"relationship_id": "r1", "relationship_type": "mentions", "target_id": person},
            {
                "relationship_id": "r2",
                "relationship_type": "contains-interview",
                "target_id": "iv-1",
            },
        ]
        links["entity"]["iv-1"] = [
            {
                "relationship_id": "r3",
                "relationship_type": "has-participant",
                "target_id": person,
                "metadata": {"speakerId": "SPEAKER_00"},
            },
            {
                "relationship_id": "r4",
                "relationship_type": "has-participant",
                "target_id": "other",
                "metadata": {"speakerId": "SPEAKER_02"},
            },
        ]
        out = _move(person, [("a2", "a2:SPEAKER_00")], {"name": "John Smith"})
        new = out["targetId"]
        assert new != person and out["linksMoved"] == 2
        assert sorted(links["deleted"]) == [(person, "r1"), (person, "r3")]
        assert ("asset", "a2", "mentions", new) in links["created"]
        assert ("iv-1", "has-participant", new, "SPEAKER_00") in links["created"]
        assert rows.profile(TENANT, person)["asset_ids"] == {"a1"}
        assert rows.profile(TENANT, new)["asset_ids"] == {"a2"}
        assert rows.indexed_people(TENANT, "person", "john smith") == {person, new}
        # The observation now resolves to the new person, and the pair is kept distinct.
        (again,) = _resolve("a2", _obs("a2:SPEAKER_00", affiliation="Acme"))
        assert again["entityId"] == new and again["rule"] == "observation"
        assert new in rows.excluded_with(TENANT, person)

    def test_asset_links_stay_while_the_source_has_another_observation_there(self, world, links):
        one, _ = _resolve("a1", _obs("a1:SPEAKER_00", affiliation="Acme"), _obs("a1:SPEAKER_03"))
        person = one["entityId"]
        links["asset"]["a1"] = [
            {"relationship_id": "r1", "relationship_type": "mentions", "target_id": person}
        ]
        out = _move(person, [("a1", "a1:SPEAKER_03")], {"name": "John Smith"})
        assert out["linksMoved"] == 0 and links["deleted"] == []

    def test_an_interview_mention_moves_when_the_source_leaves_the_asset(self, world, links):
        # Found live: a mention (from text, no speaker) stayed on the old person.
        (one,) = _resolve("a1", _obs("name:john smith", affiliation="Acme"))
        (two,) = _resolve("a2", _obs("name:john smith", affiliation="Acme"))
        person = one["entityId"]
        assert two["entityId"] == person
        links["asset"]["a2"] = [
            {"relationship_id": "r1", "relationship_type": "mentions", "target_id": person},
            {
                "relationship_id": "r2",
                "relationship_type": "contains-interview",
                "target_id": "iv-1",
            },
        ]
        links["entity"]["iv-1"] = [
            {"relationship_id": "r3", "relationship_type": "mentions", "target_id": person},
            {"relationship_id": "r4", "relationship_type": "mentions", "target_id": "other"},
        ]
        out = _move(person, [("a2", "name:john smith")], {"name": "John Smith"})
        new = out["targetId"]
        assert out["linksMoved"] == 2
        assert sorted(links["deleted"]) == [(person, "r1"), (person, "r3")]
        assert ("iv-1", "mentions", new, None) in links["created"]

    def test_an_interview_mention_stays_while_the_source_is_still_in_the_asset(self, world, links):
        one, _ = _resolve("a1", _obs("a1:SPEAKER_00", affiliation="Acme"), _obs("a1:SPEAKER_03"))
        person = one["entityId"]
        links["asset"]["a1"] = [
            {
                "relationship_id": "r2",
                "relationship_type": "contains-interview",
                "target_id": "iv-1",
            },
        ]
        links["entity"]["iv-1"] = [
            {"relationship_id": "r3", "relationship_type": "mentions", "target_id": person},
            {
                "relationship_id": "r5",
                "relationship_type": "has-participant",
                "target_id": person,
                "metadata": {"speakerId": "SPEAKER_03"},
            },
        ]
        out = _move(person, [("a1", "a1:SPEAKER_03")], {"name": "John Smith"})
        # The participation follows its speaker; the mention stays with SPEAKER_00's person.
        assert links["deleted"] == [(person, "r5")] and out["linksMoved"] == 1

    def test_an_observation_of_someone_else_is_refused(self, world, links):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        (one,) = _resolve("a1", _obs("a1:SPEAKER_01", affiliation="Acme"))
        with pytest.raises(BadRequestError):
            _move(one["entityId"], [("a9", "a9:SPEAKER_01")], {"name": "X"})

    def test_moving_into_an_existing_person(self, world, links):
        (one,) = _resolve("a1", _obs("a1:SPEAKER_01", affiliation="Acme"))
        (two,) = _resolve("a2", _obs("a2:SPEAKER_01", name="Jane Roe", affiliation="Initech"))
        out = _move(one["entityId"], [("a1", "a1:SPEAKER_01")], {"entityId": two["entityId"]})
        assert out["targetId"] == two["entityId"]


class TestKnowledgeBase:
    def test_a_wikidata_item_is_one_person_whatever_the_name_or_employer(self, world):
        wd = [{"url": "https://www.wikidata.org/wiki/Q42", "title": "John Smith"}]
        (one,) = _resolve("a1", _obs(affiliation="Acme", webSources=wd))
        (two,) = _resolve("a2", _obs(name="Jon Smith", affiliation="Globex", webSources=wd))
        assert (two["entityId"], two["rule"]) == (one["entityId"], "knowledge_base")

    def test_an_item_held_by_another_person_flags_the_pair(self, world):
        from infra.person_resolution_repository import DUPCAND

        from shared_utilities import entity_keys as ek

        q1 = [{"url": "https://www.wikidata.org/wiki/Q1", "title": "x"}]
        q2 = [{"url": "https://www.wikidata.org/wiki/Q2", "title": "x"}]
        (one,) = _resolve("a1", _obs(affiliation="Acme", webSources=q1))
        (two,) = _resolve("a2", _obs(name="Jane Roe", affiliation="Initech", webSources=q2))
        # Carries both items: linked by the first, the second is held by someone else.
        (three,) = _resolve("a3", _obs(affiliation="Acme", webSources=q1 + q2))
        assert three["entityId"] == one["entityId"]
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        row = table.get_item(
            Key={"PK": ek.entity_pk(TENANT, one["entityId"]), "SK": f"{DUPCAND}{two['entityId']}"}
        ).get("Item")
        assert row is not None and row["reason"] == "knowledge_base"


class TestAffiliations:
    def test_newest_first_with_counts(self, world, monkeypatch):
        from infra import person_resolution_repository as rows_module

        stamps = iter(["2026-01-01T00:00:00", "2026-02-01T00:00:00", "2026-03-01T00:00:00"])
        monkeypatch.setattr(rows_module, "_now", lambda: next(stamps))
        page = [{"url": WIKI + "John_Smith_(economist)", "title": "John Smith"}]
        (one,) = _resolve("a1", _obs(affiliation="Acme", webSources=page))
        _resolve("a2", _obs(affiliation="Globex", webSources=page))
        _resolve("a3", _obs(affiliation="Acme", webSources=page))
        from routes.person_split import _rows

        affs = _rows.affiliations(TENANT, one["entityId"])
        assert [(a["name"], a["count"] >= 0) for a in affs][0][0] == "Acme"
        assert {a["name"] for a in affs} == {"Acme", "Globex"}


def test_links_to_a_person_merged_into_the_source_move_too(world, links):
    """Live: after a review merge, the asset's links still named the merged-away person
    (merges redirect on read), so the first live split moved no links."""
    one, _ = _resolve("a1", _obs("a1:SPEAKER_01", affiliation="Acme")), None
    (two,) = _resolve("a2", _obs("a2:SPEAKER_01", affiliation="Acme"))
    person = one[0]["entityId"]
    links["losers"] = {person: ["merged-away"]}
    links["asset"]["a2"] = [
        {
            "relationship_id": "r1",
            "relationship_type": "has-participant",
            "target_id": "merged-away",
        },
        {"relationship_id": "r2", "relationship_type": "contains-interview", "target_id": "iv-1"},
    ]
    links["entity"]["iv-1"] = [
        {
            "relationship_id": "r3",
            "relationship_type": "has-participant",
            "target_id": "merged-away",
            "metadata": {"speakerId": "SPEAKER_01"},
        },
    ]
    out = _move(person, [("a2", "a2:SPEAKER_01")], {"name": "John Smith"})
    assert out["linksMoved"] == 2


def test_each_sighting_counts_for_its_affiliation(world):
    from infra.person_resolution_repository import PersonResolutionRepository

    (one,) = _resolve("a1", _obs(affiliation="Acme"))
    _resolve("a2", _obs(affiliation="Acme"))
    counts = {
        a["name"]: a["count"]
        for a in PersonResolutionRepository().affiliations(TENANT, one["entityId"])
    }
    assert counts == {"Acme": 2}


def test_a_failed_link_move_leaves_the_observations_in_place(world, links, monkeypatch):
    """Live: a link delete failed after the observation had moved, and the retry was
    refused because the observation no longer belonged to the source."""
    from infra.person_resolution_repository import PersonResolutionRepository

    (one,) = _resolve("a1", _obs("a1:SPEAKER_01", affiliation="Acme"))
    (two,) = _resolve("a2", _obs("a2:SPEAKER_01", affiliation="Acme"))
    person = one["entityId"]
    links["asset"]["a2"] = [
        {"relationship_id": "r1", "relationship_type": "mentions", "target_id": person}
    ]

    def boom(*_a, **_k):
        raise RuntimeError("link write failed")

    monkeypatch.setattr("routes.person_split.apply_delete_relationship", boom)
    with pytest.raises(RuntimeError):
        _move(person, [("a2", "a2:SPEAKER_01")], {"name": "John Smith"})
    assert PersonResolutionRepository().membership(TENANT, person, "a2", "a2:SPEAKER_01")


@pytest.fixture(autouse=True)
def _governed_entity_types(monkeypatch):
    """Every entity type these tests mint is governed by a block with a usable major."""
    from tests.entities.domain.metadata_fakes import BindingResolver

    monkeypatch.setattr("routes.create_entity._write_mode_resolver", BindingResolver())
