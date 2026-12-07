"""Entity detail counts come from the link indexes, not counters."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch


def _get():
    import api.handler  # noqa: F401
    from api.handler import handler

    event = {
        "httpMethod": "GET",
        "path": "/entities/e1",
        "headers": {},
        "pathParameters": None,
        "queryStringParameters": None,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u"}},
            "requestId": "r",
        },
        "body": None,
        "isBase64Encoded": False,
    }
    with (
        patch(
            "routes.get_entity.get_current_context",
            return_value=MagicMock(tenant_id="t1", user_id="u"),
        ),
        patch("routes.get_entity._repository") as repo,
        patch("routes.get_entity.resolve_entity_art", return_value={}),
    ):
        repo.get.return_value = {
            "entity_id": "e1",
            "tenant_id": "t1",
            "name": "E",
            "entity_type_id": "person",
        }
        repo.list_incoming_relationships.return_value = []
        response = handler(event, MagicMock())
    return response["statusCode"], json.loads(response["body"])["data"]


def test_counts_are_read_from_the_link_indexes():
    with patch("routes.get_entity.link_totals", return_value=(7, 3)) as totals:
        status, data = _get()
    assert status == 200
    assert (data["relationshipCount"], data["assetCount"]) == (7, 3)
    totals.assert_called_once_with("t1", "e1")


def test_the_detail_read_survives_an_unavailable_index():
    with patch("routes.get_entity.link_totals", side_effect=RuntimeError("down")):
        status, data = _get()
    assert status == 200 and data["relationshipCount"] == 0


def test_link_totals_many_is_one_request_and_sums_both_directions():
    from infra import search_gateway

    client = MagicMock()
    client.msearch.return_value = {
        "responses": [
            {
                "aggregations": {
                    "out": {"buckets": [{"key": "e1", "doc_count": 2}]},
                    "in": {
                        "buckets": [{"key": "e1", "doc_count": 3}, {"key": "e2", "doc_count": 1}]
                    },
                }
            },
            {"aggregations": {"by_entity": {"buckets": [{"key": "e2", "doc_count": 4}]}}},
        ]
    }
    with patch.object(search_gateway, "_client", return_value=client):
        totals = search_gateway.link_totals_many("tnt_0123456789abcdef", ["e2", "e1", "e1", ""])
    assert totals == {"e1": (5, 0), "e2": (1, 4)}
    client.msearch.assert_called_once()
    rel_body = client.msearch.call_args.kwargs["body"][1]
    assert rel_body["aggs"]["out"]["terms"]["include"] == ["e1", "e2"]


def test_an_errored_half_degrades_to_zero():
    from infra import search_gateway

    client = MagicMock()
    client.msearch.return_value = {"responses": [{"error": "boom"}, {"error": "boom"}]}
    with patch.object(search_gateway, "_client", return_value=client):
        assert search_gateway.link_totals_many("tnt_0123456789abcdef", ["e1"]) == {"e1": (0, 0)}


def test_no_ids_makes_no_request():
    from infra import search_gateway

    with patch.object(search_gateway, "_client") as client:
        assert search_gateway.link_totals_many("tnt_0123456789abcdef", []) == {}
    client.assert_not_called()


def test_list_pages_carry_live_counts():
    import api.handler  # noqa: F401
    from routes import list_entities

    items = [
        {"entity_id": "e1", "name": "A"},
        {"entity_id": "e2", "name": "B", "relationship_count": 9},
    ]
    with (
        patch.object(list_entities, "resolve_entity_art", return_value={}),
        patch.object(list_entities, "link_totals_many", return_value={"e1": (2, 1)}) as totals,
    ):
        mapped = list_entities._map_with_thumbnails("t1", items)
    totals.assert_called_once_with("t1", ["e1", "e2"])
    assert [(m["relationshipCount"], m["assetCount"]) for m in mapped] == [(2, 1), (0, 0)]


def test_list_pages_render_when_counts_fail():
    import api.handler  # noqa: F401
    from routes import list_entities

    with (
        patch.object(list_entities, "resolve_entity_art", return_value={}),
        patch.object(list_entities, "link_totals_many", side_effect=RuntimeError("down")),
    ):
        mapped = list_entities._map_with_thumbnails("t1", [{"entity_id": "e1", "name": "A"}])
    assert mapped[0]["relationshipCount"] == 0


def test_entity_responses_carry_the_core_version():
    from decimal import Decimal

    from models import EntityDetailResponse

    dumped = EntityDetailResponse.from_item(
        {"entity_id": "e1", "core_version": Decimal(3)}
    ).model_dump(by_alias=True)
    assert dumped["coreVersion"] == 3
    assert EntityDetailResponse.from_item({"entity_id": "e1"}).core_version is None
