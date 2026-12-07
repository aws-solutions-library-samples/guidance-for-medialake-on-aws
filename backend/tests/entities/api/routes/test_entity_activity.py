"""GET /entities/{id}/activity."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

T = "tenant-1"


def _ctx(*permissions: str):
    granted = set(permissions)
    return MagicMock(tenant_id=T, user_id="u-1", has_permission=lambda p: p in granted)


def _grant(actions, namespaces, scopes=None):
    from shared_utilities.metadata_grants import MetadataGrant

    return MetadataGrant(actions=actions, namespaces=namespaces, scopes=scopes)


def _doc(activity_id: str, kind: str = "entity.updated", related=None):
    doc = {
        "activityId": activity_id,
        "operationId": activity_id.split("#")[0],
        "entityId": "e1",
        "kind": kind,
        "role": "primary",
        "occurredAt": "2026-11-16T00:00:00.000000Z",
        "actor": {"type": "user", "id": "u-1"},
        "tenantId": T,
        "actorType": "user",
    }
    if related:
        doc["related"] = related
        doc["relatedIds"] = [r["id"] for r in related]
    return doc


@pytest.fixture()
def wired():
    import api.handler  # noqa: F401

    with (
        patch("routes.entity_activity.get_current_context") as ctx,
        patch("routes.entity_activity._repository") as repo,
        patch("routes.entity_activity.search_activity") as search,
        # No metadata grants unless a test supplies them: deny by default.
        patch("routes.entity_activity._metadata_grants", return_value=[]),
    ):
        ctx.return_value = _ctx("entities.activity:read", "entities:read")
        repo.get.return_value = {"entity_id": "e1"}
        repo.batch_get.return_value = {"e2": {"entity_id": "e2", "name": "Finance Minister"}}
        search.return_value = (
            [_doc("op-1#e1")],
            None,
            {"total": 1, "by_run": {"buckets": [{"key": "run-1", "doc_count": 1}]}},
        )
        yield ctx, repo, search


def _get(query=None):
    from api.handler import handler

    event = {
        "httpMethod": "GET",
        "path": "/entities/e1/activity",
        "headers": {},
        "pathParameters": None,
        "queryStringParameters": query,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": T, "sub": "u-1"}},
            "requestId": "r",
        },
        "body": None,
        "isBase64Encoded": False,
    }
    response = handler(event, MagicMock())
    body = json.loads(response["body"])
    return response["statusCode"], body.get("data") or body.get("error")


class TestActivityRead:
    def test_page_shape_and_group_summaries(self, wired):
        status, data = _get()
        assert status == 200
        assert [i["activityId"] for i in data["items"]] == ["op-1#e1"]
        assert "tenantId" not in data["items"][0] and "actorType" not in data["items"][0]
        assert data["groupSummaries"]["total"] == 1
        assert data["groupSummaries"]["runs"] == [{"runId": "run-1", "count": 1}]
        assert data["nextCursor"] is None

    def test_rows_the_caller_may_not_see_are_filtered_in_the_query(self, wired):
        _ctx_mock, _repo, search = wired
        _get()
        filters = search.call_args.kwargs["filters"]
        assert {
            "bool": {
                "must_not": [
                    {"prefix": {"kind": "face."}},
                    {"prefix": {"kind": "evidence."}},
                    {"prefix": {"kind": "voice."}},
                    {"prefix": {"kind": "match_exclusion."}},
                    {"prefix": {"kind": "prompt."}},
                ]
            }
        } in filters

    def test_granted_kinds_are_not_filtered(self, wired):
        ctx, _repo, search = wired
        ctx.return_value = _ctx(
            "entities.activity:read",
            "entities.faces:read",
            "entities.evidence:read",
            "entities.match-exclusions:read",
            "prompts:read",
        )
        with patch(
            "routes.entity_activity._metadata_grants",
            return_value=[_grant(["write"], ["*"])],
        ):
            _get()
        assert search.call_args.kwargs["filters"] == []

    def test_query_filters(self, wired):
        _ctx_mock, _repo, search = wired
        _get(
            {
                "kind": "relationship.added,entity.created",
                "actorType": "pipeline",
                "runId": "r1",
                "from": "2026-01-01",
            }
        )
        filters = search.call_args.kwargs["filters"]
        assert {"terms": {"kind": ["entity.created", "relationship.added"]}} in filters
        assert {"term": {"actorType": "pipeline"}} in filters
        assert {"term": {"runId": "r1"}} in filters
        # The bound is normalised to the stored fixed-width UTC form.
        assert {"range": {"occurredAt": {"gte": "2026-01-01T00:00:00.000000Z"}}} in filters

    @pytest.mark.parametrize(
        "query", [{"kind": "nope"}, {"actorType": "robot"}, {"sort": "asc"}, {"cursor": "forged"}]
    )
    def test_bad_requests(self, wired, query):
        assert _get(query)[0] == 400

    def test_missing_entity_is_404(self, wired):
        _ctx_mock, repo, _search = wired
        repo.get.return_value = None
        assert _get()[0] == 404

    def test_an_unavailable_index_is_503(self, wired):
        from infra.activity_index import ActivityIndexError

        _ctx_mock, _repo, search = wired
        search.side_effect = ActivityIndexError("down")
        status, error = _get()
        assert status == 503 and error["code"] == "ACTIVITY_UNAVAILABLE"

    def test_related_objects_are_named_or_placeholders(self, wired):
        _ctx_mock, _repo, search = wired
        search.return_value = (
            [
                _doc(
                    "op-2#e1",
                    "relationship.added",
                    [
                        {"kind": "entity", "id": "e2", "role": "target"},
                        {"kind": "entity", "id": "gone"},
                        {"kind": "asset", "id": "a1"},
                    ],
                )
            ],
            None,
            {},
        )
        _status, data = _get()
        assert data["items"][0]["related"] == [
            {"kind": "entity", "id": "e2", "role": "target", "name": "Finance Minister"},
            {"kind": "entity", "placeholder": True},
            {"kind": "asset", "placeholder": True},
        ]

    def test_the_next_cursor_round_trips_and_is_bound_to_the_filters(self, wired):
        _ctx_mock, _repo, search = wired
        search.return_value = ([_doc("op-1#e1")], ["2026", -1, "op-1#e1"], {})
        _status, data = _get({"kind": "entity.updated"})
        cursor = data["nextCursor"]
        assert cursor
        _get({"kind": "entity.updated", "cursor": cursor})
        assert search.call_args.kwargs["search_after"] == ["2026", -1, "op-1#e1"]
        assert _get({"kind": "entity.created", "cursor": cursor})[0] == 400
