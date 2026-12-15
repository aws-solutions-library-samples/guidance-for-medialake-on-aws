"""Routes: asset identifiers and producer-owned relationship sets."""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _event(method, path, body=None, path_params=None, query=None):
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params or {},
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _ctx():
    return MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1", is_admin=True)


def _call(lambda_context, *args, **kwargs):
    from api.handler import handler

    response = handler(_event(*args, **kwargs), lambda_context)
    return response["statusCode"], json.loads(response["body"])


# --------------------------------------------------------------------------
# Identifiers
# --------------------------------------------------------------------------


@patch("api.routes.manage_identifiers._repository")
@patch("api.routes.manage_identifiers.get_current_context")
def test_a_lookup_answers_each_value_with_its_live_assets(mock_ctx, mock_repo, lambda_context):
    mock_ctx.return_value = _ctx()
    mock_repo.lookup_identifiers.return_value = {
        "a001c003": [{"asset_id": "clip-1"}, {"asset_id": "clip-trashed"}],
        "missing": [],
    }
    mock_repo.find_meta_cores.return_value = {
        "clip-1": {"asset_id": "clip-1"},
        "clip-trashed": {"asset_id": "clip-trashed", "is_deleted": True},
    }

    status, body = _call(
        lambda_context,
        "POST",
        "/assets/identifiers/lookup",
        body={"scope": "clip-name", "values": ["A001C003", "a001c003", "MISSING"]},
    )

    assert status == 200
    # Each value is answered under its own spelling; the table is read once per normalised
    # value, and a trashed asset is left out.
    assert body["data"] == {
        "scope": "clip-name",
        "results": [
            {"value": "A001C003", "assetIds": ["clip-1"]},
            {"value": "a001c003", "assetIds": ["clip-1"]},
            {"value": "MISSING", "assetIds": []},
        ],
    }
    mock_repo.lookup_identifiers.assert_called_once_with("t1", "clip-name", ["a001c003", "missing"])


@patch("api.routes.manage_identifiers._repository")
@patch("api.routes.manage_identifiers.get_current_context")
def test_a_replace_returns_the_identifiers_after_it(mock_ctx, mock_repo, lambda_context):
    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.list_asset_identifiers.return_value = [
        {"scope": "reel", "value": "A001", "normalised_value": "a001"},
        {"scope": "clip-name", "value": "A001C003", "normalised_value": "a001c003"},
    ]

    status, body = _call(
        lambda_context,
        "PUT",
        "/assets/a1/identifiers",
        body={"identifiers": {"reel": ["A001"]}},
        path_params={"asset_id": "a1"},
    )

    assert status == 200
    assert body["data"]["identifiers"] == {"clip-name": ["A001C003"], "reel": ["A001"]}
    mock_repo.replace_asset_identifiers.assert_called_once_with("t1", "a1", {"reel": ["A001"]})


@patch("api.routes.manage_identifiers._repository")
@patch("api.routes.manage_identifiers.get_current_context")
def test_identifiers_of_a_trashed_asset_are_not_found(mock_ctx, mock_repo, lambda_context):
    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "is_deleted": True}
    status, _ = _call(
        lambda_context,
        "PUT",
        "/assets/a1/identifiers",
        body={"identifiers": {"reel": ["A001"]}},
        path_params={"asset_id": "a1"},
    )
    assert status == 404
    mock_repo.replace_asset_identifiers.assert_not_called()


@patch("api.routes.manage_identifiers._repository")
@patch("api.routes.manage_identifiers.get_current_context")
def test_a_scope_that_is_not_a_token_is_a_400(mock_ctx, mock_repo, lambda_context):
    mock_ctx.return_value = _ctx()
    status, _ = _call(
        lambda_context,
        "PUT",
        "/assets/a1/identifiers",
        body={"identifiers": {"Reel#1": ["A001"]}},
        path_params={"asset_id": "a1"},
    )
    assert status in (400, 422)
    mock_repo.replace_asset_identifiers.assert_not_called()


# --------------------------------------------------------------------------
# Relationship sets
# --------------------------------------------------------------------------


def _set_body(*targets, producer="edl:edl-1"):
    return {
        "type": "DERIVED_FROM",
        "producer": producer,
        "edges": [{"targetAssetId": t, "metadata": {"reel": t}} for t in targets],
    }


@patch("api.routes.manage_relationship_sets.publish_event")
@patch("api.routes.manage_relationship_sets._repository")
@patch("api.routes.manage_relationship_sets.get_current_context")
def test_a_set_announces_only_what_it_created_and_removed(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    from domain.relationship_sets import set_relationship_id

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "cut"}
    mock_repo.find_meta_cores.return_value = {"c1": {}, "c2": {}}
    mock_repo.list_relationship_set.return_value = [
        {
            "relationship_id": set_relationship_id("t1", "DERIVED_FROM", "cut", "c1", "edl:edl-1"),
            "source_asset_id": "cut",
            "target_asset_id": "c1",
            "edge_type": "DERIVED_FROM",
            "metadata": {"reel": "c1"},
            "producer": "edl:edl-1",
        },
        {
            "relationship_id": "rel_gone",
            "source_asset_id": "cut",
            "target_asset_id": "c-old",
            "edge_type": "DERIVED_FROM",
            "metadata": {},
            "producer": "edl:edl-1",
        },
    ]

    status, body = _call(
        lambda_context,
        "PUT",
        "/assets/cut/relationship-sets",
        body=_set_body("c1", "c2"),
        path_params={"asset_id": "cut"},
    )

    assert status == 200
    data = body["data"]
    assert (data["created"], data["updated"], data["unchanged"], data["removed"]) == (1, 0, 1, 1)
    published = [
        (type(c.args[0]).__name__, c.args[0].target_asset_id) for c in mock_publish.call_args_list
    ]
    assert published == [("AssetRelationshipAdded", "c2"), ("AssetRelationshipRemoved", "c-old")]
    kwargs = mock_repo.write_relationship_set.call_args.kwargs
    assert [r["target_asset_id"] for r in kwargs["puts"]] == ["c2"]
    assert [r["relationship_id"] for r in kwargs["deletes"]] == ["rel_gone"]


@patch("api.routes.manage_relationship_sets.publish_event")
@patch("api.routes.manage_relationship_sets._repository")
@patch("api.routes.manage_relationship_sets.get_current_context")
def test_a_much_used_source_is_stored_whole_and_announced_slim(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    event = {
        "event": "001",
        "track": "A",
        "editType": "C",
        "recordRange": {"startMs": 0, "endMs": 5000},
        "sourceRange": {"startMs": 0, "endMs": 5000},
    }
    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "cut"}
    mock_repo.find_meta_cores.return_value = {"score": {}}
    mock_repo.list_relationship_set.return_value = []
    body = {
        "type": "DERIVED_FROM",
        "producer": "edl:edl-1",
        "edges": [{"targetAssetId": "score", "metadata": {"events": [event] * 1000}}],
    }

    status, _ = _call(
        lambda_context,
        "PUT",
        "/assets/cut/relationship-sets",
        body=body,
        path_params={"asset_id": "cut"},
    )

    assert status == 200
    [stored] = mock_repo.write_relationship_set.call_args.kwargs["puts"]
    assert len(stored["metadata"]["events"]) == 1000
    [added] = [c.args[0] for c in mock_publish.call_args_list]
    assert added.metadata == {"eventCount": 1000, "metadataTruncated": True}
    assert len(json.dumps(added.metadata)) < 1000


@patch("api.routes.manage_relationship_sets.publish_event")
@patch("api.routes.manage_relationship_sets._repository")
@patch("api.routes.manage_relationship_sets.get_current_context")
def test_a_set_naming_a_missing_or_trashed_target_writes_nothing(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "cut"}
    mock_repo.find_meta_cores.return_value = {"c1": {"is_deleted": True}}
    status, body = _call(
        lambda_context,
        "PUT",
        "/assets/cut/relationship-sets",
        body=_set_body("c1", "c2"),
        path_params={"asset_id": "cut"},
    )
    assert status == 400
    assert "['c1', 'c2']" in json.dumps(body)
    mock_repo.write_relationship_set.assert_not_called()
    mock_publish.assert_not_called()


@patch("api.routes.manage_relationship_sets.publish_event")
@patch("api.routes.manage_relationship_sets._repository")
@patch("api.routes.manage_relationship_sets.get_current_context")
def test_a_set_cannot_point_an_asset_at_itself(mock_ctx, mock_repo, mock_publish, lambda_context):
    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "cut"}
    status, _ = _call(
        lambda_context,
        "PUT",
        "/assets/cut/relationship-sets",
        body=_set_body("cut"),
        path_params={"asset_id": "cut"},
    )
    assert status == 400
    mock_repo.write_relationship_set.assert_not_called()


@patch("api.routes.manage_relationship_sets.publish_event")
@patch("api.routes.manage_relationship_sets._repository")
@patch("api.routes.manage_relationship_sets.get_current_context")
def test_a_set_on_an_asset_that_is_not_there_is_a_404(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = None
    status, _ = _call(
        lambda_context,
        "PUT",
        "/assets/cut/relationship-sets",
        body=_set_body("c1"),
        path_params={"asset_id": "cut"},
    )
    assert status == 404


@patch("api.routes.manage_relationships._repository")
@patch("api.routes.manage_relationships.get_current_context")
def test_the_relationships_list_names_the_producer_that_owns_a_set_edge(
    mock_ctx, mock_repo, lambda_context
):
    # Seen live: an EDL's sources and a hand-made link read the same on the wire, so a
    # reader could not tell which edges a re-import would retire.
    mock_ctx.return_value = _ctx()
    mock_repo.list_relationships.return_value = [
        {
            "relationship_id": "rel_set",
            "target_asset_id": "clip-a",
            "edge_type": "DERIVED_FROM",
            "metadata": {"reel": "A001"},
            "producer": "edl:edl-1",
        },
        {
            "relationship_id": "rel_hand",
            "target_asset_id": "clip-b",
            "edge_type": "DERIVED_FROM",
            "metadata": {},
        },
    ]
    status, body = _call(
        lambda_context, "GET", "/assets/cut/relationships", path_params={"asset_id": "cut"}
    )
    assert status == 200
    by_id = {r["relationshipId"]: r for r in body["data"]["relationships"]}
    assert by_id["rel_set"]["producer"] == "edl:edl-1"
    assert "producer" not in by_id["rel_hand"]
    assert by_id["rel_hand"]["targetAssetId"] == "clip-b"


@patch("api.routes.manage_relationships._repository")
@patch("api.routes.manage_relationships.get_current_context")
def test_each_edge_is_named_by_the_asset_at_its_other_end(mock_ctx, mock_repo, lambda_context):
    # Seen live: an imported cut's Related tab listed its four sources as bare ids, and the
    # only name in the edge metadata (the EDL's clip name) names the source — the wrong end
    # on the source's own page. The name comes from the counterpart asset, per direction.
    mock_ctx.return_value = _ctx()
    mock_repo.list_relationships.return_value = [
        {
            "relationship_id": "rel_a",
            "target_asset_id": "clip-a",
            "edge_type": "DERIVED_FROM",
            "metadata": {"clipName": "A001C003.MOV"},
        },
        {
            "relationship_id": "rel_gone",
            "target_asset_id": "clip-gone",
            "edge_type": "DERIVED_FROM",
            "metadata": {},
        },
    ]
    mock_repo.find_relationships_to_page.return_value = (
        [
            {
                "relationship_id": "rel_a",
                "source_asset_id": "cut",
                "edge_type": "DERIVED_FROM",
                "metadata": {"clipName": "A001C003.MOV"},
            },
        ],
        None,
    )
    mock_repo.find_meta_cores.return_value = {
        "clip-a": {"asset_id": "clip-a", "title": "A001C003_261015.mov"},
        "cut": {"asset_id": "cut", "title": "reel1_cut.mp4"},
    }

    status, body = _call(
        lambda_context, "GET", "/assets/cut/relationships", path_params={"asset_id": "cut"}
    )
    assert status == 200
    names = {r["relationshipId"]: r.get("counterpartName") for r in body["data"]["relationships"]}
    # A counterpart that no longer exists is not given a name it no longer has.
    assert names == {"rel_a": "A001C003_261015.mov", "rel_gone": None}
    assert mock_repo.find_meta_cores.call_args.args == ("t1", ["clip-a", "clip-gone"])

    status, body = _call(
        lambda_context,
        "GET",
        "/assets/clip-a/relationships",
        path_params={"asset_id": "clip-a"},
        query={"direction": "incoming"},
    )
    assert status == 200
    [incoming] = body["data"]["relationships"]
    # On the source's page the other end is the cut, never the clip's own name.
    assert incoming["counterpartName"] == "reel1_cut.mp4"
    assert mock_repo.find_meta_cores.call_args.args == ("t1", ["cut"])
