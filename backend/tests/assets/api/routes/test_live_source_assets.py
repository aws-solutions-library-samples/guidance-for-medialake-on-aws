"""Live-source assets end to end over a moto table, through the real Lambda handler.

* registering a source location (connector Worker only; idempotent on the uri;
  starts no pipelines), and finding it by location;
* ``PUT /assets/{id}/media-timeline`` (connector Worker of the owning connector only;
  merge rules; conditional write);
* the asset read exposing ``mediaTimeline`` / ``sourceRef`` / the safe locator;
* ``POST /assets/{id}/resolve`` answering the HLS descriptor, live then complete;
* an S3 asset's registration, read and resolve unchanged.
"""

from __future__ import annotations

import json
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import boto3
import pytest
from infra.repositories import AssetRepository, MediaTimelineRaced
from moto import mock_aws

from shared_utilities.request_context import RequestContext

_TABLE = "test-assets-table"
SRC = "33333333-3333-4333-8333-333333333333"
FLOW = "44444444-4444-4444-8444-444444444444"
FLOW2 = "55555555-5555-4555-8555-555555555555"
ENDPOINT = "https://store.example.test/Prod"
URI = f"source://store.example.test/{SRC}"

S = 1_761_200_000_000_000_000
SEC = 1_000_000_000


def ns(offset: int) -> str:
    return str(S + offset * SEC)


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=_TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "GSI1PK", "AttributeType": "S"},
                {"AttributeName": "GSI1SK", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "GSI1",
                    "KeySchema": [
                        {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        import infra.repositories as repo_mod

        repo_mod._dynamodb = None
        yield AssetRepository(_TABLE)


def worker(connector_id: str | None = "conn-1", *, permissions=None) -> RequestContext:
    """A connector Worker's signed service context."""
    claims = {"callerConnectorId": connector_id} if connector_id else {}
    return RequestContext(
        tenant_id="t1",
        user_id="",
        correlation_id="c1",
        principal_type="service",
        principal_id="connector-worker",
        permissions=permissions
        if permissions is not None
        else ["assets:create", "assets:read", "assets.media-timeline:write"],
        raw_claims=claims,
    )


def viewer() -> RequestContext:
    return RequestContext(
        tenant_id="t1", user_id="u1", correlation_id="c1", permissions=["assets:*"]
    )


_ROUTE_MODULES = (
    "create_asset",
    "manage_media_timeline",
    "get_asset",
    "lookup_by_location",
    "resolve_asset",
    "manage_relationships",
    "manage_source_renditions",
    "register_representation",
    "reclassify_representation",
    "manage_components",
    "manage_versions",
    "update_location",
)
#: The route modules whose published events a test sees.
_PUBLISHING_MODULES = (
    "create_asset",
    "manage_media_timeline",
    "manage_source_renditions",
)


def call(repo, ctx, method, path, body=None, query=None, path_params=None):
    import api.handler as h

    event = {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params or {},
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "r1",
        },
        "body": None if body is None else json.dumps(body),
        "isBase64Encoded": False,
    }
    with ExitStack() as stack:
        for name in _ROUTE_MODULES:
            stack.enter_context(patch(f"api.routes.{name}._repository", repo))
            stack.enter_context(patch(f"api.routes.{name}.get_current_context", lambda: ctx))
        published = []
        for name in _PUBLISHING_MODULES:
            stack.enter_context(
                patch(
                    f"api.routes.{name}.publish_event",
                    side_effect=lambda e: published.append(e) or "evt-test",
                )
            )
        stack.enter_context(
            patch(
                "domain.resolve_service.generate_presigned_url",
                lambda bucket, key, expires_in=3600: f"https://signed/{bucket}/{key}",
            )
        )
        stack.enter_context(patch("domain.resolve_service._media_domain", lambda: ""))
        resp = h.handler(event, MagicMock())
    body = json.loads(resp["body"]) if resp.get("body") else {}
    return resp["statusCode"], body, published


def source_registration(flow: str = FLOW, connector: str = "conn-1") -> dict:
    return {
        "source": "connector",
        "connectorId": connector,
        "title": "Studio A",
        "storageLocation": {
            "provider": "source",
            "uri": URI,
            "locator": {"sourceRef": SRC, "endpoint": ENDPOINT, "flowId": flow},
        },
        "classification": {"mediaType": "video"},
    }


def register(repo, ctx=None, **kw):
    return call(repo, ctx or worker(), "POST", "/assets", source_registration(**kw))


def put_timeline(repo, asset_id, body, ctx=None):
    return call(
        repo,
        ctx or worker(),
        "PUT",
        f"/assets/{asset_id}/media-timeline",
        body,
        path_params={"asset_id": asset_id},
    )


def resolve(repo, asset_id, accepts=("source/original",)):
    return call(
        repo,
        viewer(),
        "POST",
        f"/assets/{asset_id}/resolve",
        {"accepts": list(accepts)},
        path_params={"asset_id": asset_id},
    )


# --- registration ---------------------------------------------------------------------


def test_register_mints_once_and_registering_again_returns_the_same_asset(repo):
    status, body, events = register(repo)
    assert status == 201, body
    asset_id = body["data"]["assetId"]
    assert body["data"]["decision"] == "new_asset"
    # No pipeline can read a source: every event carries the opt-out.
    assert events and all(e.suppress_triggers for e in events)

    status, body, events = register(repo)
    assert status == 200, body
    assert body["data"]["decision"] == "no_op"
    assert body["data"]["assetId"] == asset_id
    assert events == []


def test_re_registration_refreshes_the_disposable_flow(repo):
    _, body, _ = register(repo)
    asset_id = body["data"]["assetId"]
    status, body, _ = register(repo, flow=FLOW2)
    assert status == 200 and body["data"]["assetId"] == asset_id
    location = repo.find_by_location("t1", "source", URI)
    assert location["locator"]["flowId"] == FLOW2


def test_only_the_connectors_own_worker_registers_a_source(repo):
    status, _, _ = register(repo, ctx=viewer())
    assert status == 403
    status, _, _ = register(repo, ctx=worker("conn-other"))
    assert status == 403
    # no signed connector identity forwarded: fail closed
    status, _, _ = register(repo, ctx=worker(None))
    assert status == 403
    assert repo.find_by_location("t1", "source", URI) is None


def test_another_connector_cannot_take_over_a_registered_source(repo):
    register(repo)
    status, body, _ = register(repo, ctx=worker("conn-2"), connector="conn-2")
    assert status == 409
    assert body["error"]["code"] == "SOURCE_LOCATION_CONFLICT"


@pytest.mark.parametrize(
    "deletion",
    [
        {"connector_deleted_id": "conn-1"},  # keep_assets: link kept, deletion recorded
        {"connector_id": None, "connector_deleted_id": "conn-1"},  # orphaned
    ],
)
def test_a_deleted_connectors_source_is_adopted_by_the_next_connector(repo, deletion):
    _, body, _ = register(repo)
    asset_id = body["data"]["assetId"]
    repo.update_meta_core("t1", asset_id, deletion)

    status, body, published = register(repo, ctx=worker("conn-2"), connector="conn-2", flow=FLOW2)

    assert status == 200, body
    assert body["data"]["assetId"] == asset_id and body["data"]["decision"] == "no_op"
    assert repo.find_meta_core("t1", asset_id)["connector_id"] == "conn-2"
    location = repo.find_by_location("t1", "source", URI)
    assert location["connector_id"] == "conn-2"
    assert location["locator"]["flowId"] == FLOW2
    (adopted,) = published
    assert type(adopted).__name__ == "AssetAdopted"
    assert (adopted.connector_id, adopted.former_connector_id) == ("conn-2", "conn-1")
    assert adopted.suppress_triggers is True
    # The adopter writes the timeline; the deleted connector's identity no longer can.
    body = {"start": ns(0), "head": ns(60)}
    assert put_timeline(repo, asset_id, body, ctx=worker("conn-2"))[0] == 200
    assert put_timeline(repo, asset_id, body, ctx=worker("conn-1"))[0] == 403


def test_a_trashed_source_asset_is_not_answered_as_registered(repo):
    _, body, _ = register(repo)
    asset_id = body["data"]["assetId"]
    repo.update_meta_core("t1", asset_id, {"status": "trashed"})

    status, body, _ = register(repo)

    assert status == 409
    assert body["error"]["code"] == "SOURCE_ASSET_DELETED"


def test_registration_outside_the_contract_is_rejected(repo):
    bad = source_registration()
    bad["storageLocation"]["uri"] = f"source://store.example.test/{FLOW}"
    status, _, _ = call(repo, worker(), "POST", "/assets", bad)
    assert status in (400, 422)


def test_by_location_takes_no_source_uri(repo):
    _, body, _ = register(repo)
    asset_id = body["data"]["assetId"]
    # By-location names an object by storage root and key, so a source asset (whose
    # Location has no object) is found by its own id, never by a source URI.
    status, body, _ = call(
        repo,
        viewer(),
        "GET",
        "/assets/by-location",
        query={"provider": "source", "storageUri": URI},
    )
    assert status == 400, body
    assert body["error"]["message"] == "Missing required query parameters: rootId and key"
    status, body, _ = call(
        repo, viewer(), "GET", f"/assets/{asset_id}", path_params={"asset_id": asset_id}
    )
    assert status == 200 and body["data"]["assetId"] == asset_id


# --- media timeline route ----------------------------------------------------------------


def _registered(repo) -> str:
    _, body, _ = register(repo)
    return body["data"]["assetId"]


def test_put_media_timeline_merges_and_reports(repo):
    asset_id = _registered(repo)
    status, body, _ = put_timeline(
        repo, asset_id, {"start": ns(0), "head": ns(60), "end": None, "segmentDuration": 6.0}
    )
    assert status == 200, body
    timeline = body["data"]["mediaTimeline"]
    assert timeline["start"] == ns(0) and timeline["head"] == ns(60)
    assert timeline["end"] is None and timeline["liveness"] == "live"
    assert timeline["segmentDuration"] == 6.0 and timeline["headUpdatedAt"]

    # head back: 409
    status, body, _ = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(30)})
    assert status == 409 and body["error"]["code"] == "MEDIA_TIMELINE_CONFLICT"
    # complete
    status, body, _ = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60), "end": ns(60)})
    assert status == 200 and body["data"]["mediaTimeline"]["liveness"] == "complete"
    # reopen without growth: 409
    status, body, _ = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60), "end": None})
    assert status == 409
    # reopen with growth
    status, body, _ = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(66), "end": None})
    assert status == 200 and body["data"]["mediaTimeline"]["end"] is None


def test_media_timeline_changes_are_announced_on_transitions_only(repo):
    """First write, complete and reopen publish AssetMediaTimelineChanged; head advances do not."""
    asset_id = _registered(repo)

    def states(body):
        return [
            (e.detail_type, e.asset_id, e.tenant_id, e.connector_id, e.state)
            for e in body
            if e.detail_type == "AssetMediaTimelineChanged"
        ]

    _, _, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60)})
    assert states(published) == [("AssetMediaTimelineChanged", asset_id, "t1", "conn-1", "open")]
    _, _, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(66)})
    assert states(published) == []  # a head advance re-projects nothing
    _, _, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(66)})
    assert states(published) == []  # nor does an unchanged observation
    _, _, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(66), "end": ns(66)})
    assert [s[-1] for s in states(published)] == ["complete"]
    _, _, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(72)})
    assert [s[-1] for s in states(published)] == ["open"]
    # a refused write announces nothing
    _, _, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(10)})
    assert states(published) == []


def _timeline_events(published):
    return [e for e in published if e.detail_type == "AssetMediaTimelineChanged"]


def test_stalled_is_announced_once_and_open_again_when_the_head_moves(repo, monkeypatch):
    """Plan one ``stalled`` when the head stops past the threshold, one ``open``
    when it moves again; every announcement carries previous_state, start and end."""
    import api.routes.manage_media_timeline as route

    clock = {"now": "2026-10-30T10:00:00+00:00"}
    monkeypatch.setattr(route, "utc_iso", lambda: clock["now"])

    asset_id = _registered(repo)
    _, _, published = put_timeline(
        repo, asset_id, {"start": ns(0), "head": ns(60), "stallAfterSeconds": 120}
    )
    (first,) = _timeline_events(published)
    assert (first.state, first.previous_state, first.start, first.end) == (
        "open",
        None,
        ns(0),
        None,
    )
    assert repo.find_meta_core("t1", asset_id)["media_timeline"]["stall_after_seconds"] == 120

    # the head is unchanged, but the threshold has not passed: nothing
    clock["now"] = "2026-10-30T10:01:30+00:00"
    _, body, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60)})
    assert _timeline_events(published) == []
    assert body["data"]["mediaTimeline"]["liveness"] == "live"

    # past the connector's threshold: one stalled, then silence while it stays stalled
    clock["now"] = "2026-10-30T10:02:30+00:00"
    _, body, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60)})
    (stalled,) = _timeline_events(published)
    assert (stalled.state, stalled.previous_state, stalled.end) == ("stalled", "open", None)
    assert body["data"]["mediaTimeline"]["liveness"] == "stalled"
    assert repo.find_meta_core("t1", asset_id)["media_timeline"]["announced_state"] == "stalled"
    clock["now"] = "2026-10-30T10:03:30+00:00"
    _, _, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60)})
    assert _timeline_events(published) == []

    # the head moves: open again
    _, _, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(66)})
    (reopened,) = _timeline_events(published)
    assert (reopened.state, reopened.previous_state) == ("open", "stalled")

    # completing a stalled timeline names stalled as what came before
    clock["now"] = "2026-10-30T10:10:00+00:00"
    put_timeline(repo, asset_id, {"start": ns(0), "head": ns(66)})
    _, _, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(66), "end": ns(66)})
    (done,) = _timeline_events(published)
    assert (done.state, done.previous_state, done.end) == ("complete", "stalled", ns(66))


def test_stall_threshold_defaults_to_the_rule_when_the_connector_sets_none(repo, monkeypatch):
    import api.routes.manage_media_timeline as route

    clock = {"now": "2026-10-30T10:00:00+00:00"}
    monkeypatch.setattr(route, "utc_iso", lambda: clock["now"])
    asset_id = _registered(repo)
    # segmentDuration 6 s, reportInterval 60 s -> max(60, 18, 120) = 120 s
    put_timeline(
        repo,
        asset_id,
        {"start": ns(0), "head": ns(60), "segmentDuration": 6.0, "reportInterval": 60},
    )
    clock["now"] = "2026-10-30T10:01:50+00:00"
    _, _, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60)})
    assert _timeline_events(published) == []
    clock["now"] = "2026-10-30T10:02:10+00:00"
    _, _, published = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60)})
    assert [e.state for e in _timeline_events(published)] == ["stalled"]
    # a non-positive threshold is refused
    status, _, _ = put_timeline(
        repo, asset_id, {"start": ns(0), "head": ns(60), "stallAfterSeconds": 0}
    )
    assert status in (400, 422)


def test_the_writers_report_interval_is_stored(repo):
    asset_id = _registered(repo)
    status, body, _ = put_timeline(
        repo, asset_id, {"start": ns(0), "head": ns(60), "reportInterval": 300}
    )
    assert status == 200, body
    assert repo.find_meta_core("t1", asset_id)["media_timeline"]["report_interval"] == 300
    status, _, _ = put_timeline(
        repo, asset_id, {"start": ns(0), "head": ns(66), "reportInterval": 0}
    )
    assert status in (400, 422)


def test_available_from_is_accepted_only_later_and_clamped(repo):
    asset_id = _registered(repo)
    status, body, _ = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60)})
    assert status == 200, body
    assert body["data"]["mediaTimeline"]["availableFrom"] == ns(0)  # defaults to start
    status, body, _ = put_timeline(
        repo, asset_id, {"start": ns(0), "head": ns(66), "availableFrom": ns(30)}
    )
    assert status == 200, body
    assert body["data"]["mediaTimeline"]["availableFrom"] == ns(30)
    # Lower: ignored, and the head still advances.
    status, body, _ = put_timeline(
        repo, asset_id, {"start": ns(0), "head": ns(72), "availableFrom": ns(5)}
    )
    assert status == 200, body
    assert body["data"]["mediaTimeline"]["availableFrom"] == ns(30)
    assert body["data"]["mediaTimeline"]["head"] == ns(72)
    # Past the head: clamped.
    status, body, _ = put_timeline(
        repo, asset_id, {"start": ns(0), "head": ns(72), "availableFrom": ns(500)}
    )
    assert status == 200, body
    assert body["data"]["mediaTimeline"]["availableFrom"] == ns(72)
    assert repo.find_meta_core("t1", asset_id)["media_timeline"]["available_from"] == ns(72)
    status, _, _ = put_timeline(
        repo, asset_id, {"start": ns(0), "head": ns(72), "availableFrom": "-1"}
    )
    assert status in (400, 422)


def test_put_media_timeline_rejects_an_inconsistent_observation(repo):
    asset_id = _registered(repo)
    status, _, _ = put_timeline(repo, asset_id, {"start": ns(10), "head": ns(0)})
    assert status == 400
    status, _, _ = put_timeline(repo, asset_id, {"start": "1.5", "head": ns(0)})
    assert status in (400, 422)


def test_put_media_timeline_authorization(repo):
    asset_id = _registered(repo)
    body = {"start": ns(0), "head": ns(60)}
    # a person, even with every asset permission
    assert put_timeline(repo, asset_id, body, ctx=viewer())[0] == 403
    # another connector's Worker
    assert put_timeline(repo, asset_id, body, ctx=worker("conn-2"))[0] == 403
    # no connector identity forwarded
    assert put_timeline(repo, asset_id, body, ctx=worker(None))[0] == 403
    # the Worker without the capability
    assert put_timeline(repo, asset_id, body, ctx=worker(permissions=["assets:create"]))[0] == 403
    assert repo.find_meta_core("t1", asset_id).get("media_timeline") is None
    # unknown asset
    assert put_timeline(repo, "nope", body)[0] == 404


def test_concurrent_writer_is_retried_not_lost(repo):
    """A write that loses the conditional race re-reads and re-merges."""
    import api.routes.manage_media_timeline as route

    asset_id = _registered(repo)
    put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60)})
    real_put = repo.put_media_timeline
    calls = {"n": 0}

    def racing_put(tenant_id, aid, timeline, *, expected_revision):
        calls["n"] += 1
        if calls["n"] == 1:
            # another writer lands head=90 first
            real_put(
                tenant_id,
                aid,
                {**timeline, "head": ns(90)},
                expected_revision=expected_revision,
            )
            raise MediaTimelineRaced(aid)
        return real_put(tenant_id, aid, timeline, expected_revision=expected_revision)

    with patch.object(repo, "put_media_timeline", side_effect=racing_put):
        status, body, _ = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(120)})
    assert status == 200, body
    assert calls["n"] == 2
    stored = repo.find_meta_core("t1", asset_id)
    assert stored["media_timeline"]["head"] == ns(120)
    assert int(stored["media_timeline_rev"]) == 3
    assert route._ATTEMPTS >= 2


def test_repository_conditional_write_refuses_a_stale_revision(repo):
    asset_id = _registered(repo)
    timeline = {"start": ns(0), "head": ns(60), "head_updated_at": "2026-01-01T00:00:00Z"}
    assert repo.put_media_timeline("t1", asset_id, timeline, expected_revision=None) == 1
    with pytest.raises(MediaTimelineRaced):
        repo.put_media_timeline("t1", asset_id, timeline, expected_revision=None)
    with pytest.raises(MediaTimelineRaced):
        repo.put_media_timeline("t1", "missing-asset", timeline, expected_revision=None)
    assert repo.put_media_timeline("t1", asset_id, timeline, expected_revision=1) == 2


# --- reads -------------------------------------------------------------------------------


def test_asset_detail_exposes_timeline_source_and_safe_locator(repo):
    asset_id = _registered(repo)
    put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60), "segmentDuration": 6.0})
    status, body, _ = call(
        repo, viewer(), "GET", f"/assets/{asset_id}", path_params={"asset_id": asset_id}
    )
    assert status == 200, body
    data = body["data"]
    assert data["connectorId"] == "conn-1"
    assert data["sourceRef"] == SRC
    assert data["mediaTimeline"]["liveness"] == "live"
    assert data["mediaTimeline"]["end"] is None
    location = data["representations"][0]["components"][0]["locations"][0]
    assert location["provider"] == "source"
    assert location["locator"] == {"sourceRef": SRC, "endpoint": ENDPOINT, "flowId": FLOW}


def test_fields_core_reads_one_item_and_no_tree(repo):
    """R5 / task 0.10: ``?fields=core`` answers the asset's own fields from META#CORE
    alone — the media viewer check and stage-media-range's fallback need nothing else."""
    asset_id = _registered(repo)
    put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60), "segmentDuration": 6.0})
    calls: list[str] = []
    real_tree, real_core = repo.get_asset_tree, repo.find_meta_core
    repo.get_asset_tree = lambda *a, **k: (calls.append("tree"), real_tree(*a, **k))[1]
    repo.find_meta_core = lambda *a, **k: (calls.append("core"), real_core(*a, **k))[1]
    try:
        status, body, _ = call(
            repo,
            viewer(),
            "GET",
            f"/assets/{asset_id}",
            query={"fields": "core"},
            path_params={"asset_id": asset_id},
        )
    finally:
        repo.get_asset_tree, repo.find_meta_core = real_tree, real_core
    assert status == 200, body
    assert "tree" not in calls and calls.count("core") == 1
    data = body["data"]
    assert data["assetId"] == asset_id
    assert data["connectorId"] == "conn-1" and data["sourceRef"] == SRC
    assert data["mediaTimeline"]["start"] == ns(0) and data["mediaTimeline"]["liveness"] == "live"
    assert "representations" not in data
    status, _, _ = call(
        repo,
        viewer(),
        "GET",
        "/assets/nope",
        query={"fields": "core"},
        path_params={"asset_id": "nope"},
    )
    assert status == 404


# --- resolve -----------------------------------------------------------------------------


def _tams(value: str) -> str:
    return f"{int(value) // SEC}:{int(value) % SEC}"


def test_resolve_answers_a_live_tams_window_then_the_range_once_complete(repo):
    asset_id = _registered(repo)

    # registered, not yet observed: the sliding live hour
    status, body, _ = resolve(repo, asset_id)
    assert status == 200, body
    assert body["data"]["playback"] == {
        "kind": "tams",
        "url": f"media/tams/{asset_id}/sources/{SRC}",
        "live": True,
        "windowSeconds": 3600,
    }
    location = body["data"]["components"][0]["location"]
    assert location["delivery"] == "tams"
    assert "signed_url" not in location  # nothing is presigned for a source

    put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60)})
    _, body, _ = resolve(repo, asset_id)
    assert body["data"]["playback"]["live"] is True

    put_timeline(repo, asset_id, {"start": ns(0), "head": ns(60), "end": ns(60)})
    _, body, _ = resolve(repo, asset_id)
    assert body["data"]["playback"] == {
        "kind": "tams",
        "url": f"media/tams/{asset_id}/sources/{SRC}",
        "live": False,
        "origin": _tams(ns(0)),
        "timerange": f"[{_tams(ns(0))}_{_tams(ns(60))})",
    }


def test_resolve_of_a_live_source_follows_the_accepts_rules(repo):
    asset_id = _registered(repo)
    status, body, _ = resolve(repo, asset_id, accepts=("proxy/viewing",))
    assert status == 404
    status, body, _ = resolve(repo, asset_id, accepts=("proxy/viewing", "source/original"))
    assert status == 200 and body["data"]["playback"]["kind"] == "tams"


# --- S3 assets unchanged -----------------------------------------------------------------


def test_s3_asset_registration_read_and_resolve_are_unchanged(repo):
    s3 = {
        "source": "connector",
        "connectorId": "conn-1",
        "storageLocation": {"rootId": "r-bucket", "key": "clip.mp4"},
        "classification": {"mediaType": "video", "format": "mp4"},
        "checksum": {"value": "h1"},
    }
    status, body, events = call(repo, worker(), "POST", "/assets", s3)
    assert status == 201, body
    asset_id = body["data"]["assetId"]
    assert events and not any(e.suppress_triggers for e in events)

    status, body, _ = call(
        repo, viewer(), "GET", f"/assets/{asset_id}", path_params={"asset_id": asset_id}
    )
    data = body["data"]
    assert "mediaTimeline" not in data and "sourceRef" not in data
    location = data["representations"][0]["components"][0]["locations"][0]
    assert "locator" not in location

    status, body, _ = resolve(repo, asset_id)
    assert status == 200
    assert "playback" not in body["data"]
    location = body["data"]["components"][0]["location"]
    assert location["delivery"] == "presigned"
    assert location["signed_url"] == "https://signed/bucket/clip.mp4"

    # the media-timeline route is generic: an S3 asset of the same connector may carry one
    status, _, _ = put_timeline(repo, asset_id, {"start": ns(0), "head": ns(1)})
    assert status == 200
