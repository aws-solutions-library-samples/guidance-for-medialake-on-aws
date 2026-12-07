# ruff: noqa: F811 — the moto harness fixtures are imported from test_live_source_assets
"""Derived assets through ``POST /assets`` and media windows from the timeline write.

Over a moto table through the real Lambda handler (the harness of
``test_live_source_assets``):

* a range of a source becomes an asset (``derivedFrom``): idempotent on
  ``(source, ruleId, range.start)``, refused on a changed range, one transaction
  (core + claim + ``DERIVED_FROM`` edge), starts no pipelines;
* who may register one (the source's connector Worker or a platform service);
* the source's timeline write announces ``MediaWindowReady`` per window, placed on the
  derived asset covering it or on the source, with deterministic ids and a cursor;
* a derived asset's own timeline write announces nothing and its completion event says
  it is derived.
"""

from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import patch

from shared_utilities.request_context import RequestContext
from tests.assets.api.routes.test_live_source_assets import (  # noqa: F401
    SEC,
    SRC,
    S,
    call,
    ns,
    register,
    repo,
    source_registration,
    viewer,
    worker,
)

W = 60 * SEC
#: ``S`` is not on the 60 s grid; the first grid line at or after it.
G0 = -(-S // W) * W


def _tams(value: str) -> str:
    """An ns string as a TAMS timestamp."""
    return f"{int(value) // SEC}:{int(value) % SEC}"


def gns(k: int, extra_seconds: int = 0) -> str:
    """The k-th grid line after G0, plus seconds, as an ns string."""
    return str(G0 + k * W + extra_seconds * SEC)


def service() -> RequestContext:
    """A platform service (a pipeline node) with no connector identity."""
    return RequestContext(
        tenant_id="t1",
        user_id="",
        correlation_id="c1",
        principal_type="service",
        principal_id="pipeline-node",
        permissions=["assets:create", "assets:read"],
        raw_claims={},
    )


def derived_body(source_id: str, start: str, end: str, rule="hourly", **extra) -> dict:
    body = {
        "derivedFrom": {
            "assetId": source_id,
            "ruleId": rule,
            "method": "interval",
            "range": {"start": start, "end": end},
            "label": "Hour 14:00",
        },
    }
    body.update(extra)
    return body


def put_timeline(repo, asset_id, body, ctx=None):
    """PUT the timeline, capturing the ``MediaWindowReady`` details announced."""
    announced: list[dict] = []
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "api.routes.manage_media_timeline.publish_detail",
                side_effect=lambda **kw: announced.append(kw["detail"]) or "evt",
            )
        )
        status, data, published = call(
            repo,
            ctx or worker(),
            "PUT",
            f"/assets/{asset_id}/media-timeline",
            body,
            path_params={"asset_id": asset_id},
        )
    return status, data, published, announced


def _source(repo) -> str:
    _, body, _ = register(repo)
    return body["data"]["assetId"]


# --- registration --------------------------------------------------------------------------


def test_a_range_of_a_source_registers_as_a_derived_asset(repo):
    source_id = _source(repo)
    status, body, published = call(
        repo, worker(), "POST", "/assets", derived_body(source_id, gns(1), gns(3))
    )
    assert status == 201, body
    data = body["data"]
    assert data["decision"] == "new_asset"
    derived_id = data["assetId"]
    assert data["derivation"] == {
        "rule_id": "hourly",
        "method": "interval",
        "start": gns(1),
        "end": gns(3),
        "label": "Hour 14:00",
        "sourceAssetId": source_id,
    }
    core = repo.find_meta_core("t1", derived_id)
    assert core["asset_type"] == "video" and core["connector_id"] == "conn-1"
    assert core["source_asset_id"] == source_id
    assert core["title"] == "Studio A — Hour 14:00"
    (edge,) = repo.find_relationships_to("t1", source_id)
    assert edge["edge_type"] == "DERIVED_FROM" and edge["source_asset_id"] == derived_id
    assert edge["metadata"]["start"] == gns(1)
    # No object: its registration starts no pipelines.
    assert {type(e).__name__ for e in published} == {"AssetCreated", "AssetRelationshipAdded"}
    assert all(e.suppress_triggers for e in published)
    status, body, _ = call(
        repo, viewer(), "GET", f"/assets/{derived_id}", path_params={"asset_id": derived_id}
    )
    assert status == 200 and body["data"]["assetId"] == derived_id
    assert body["data"]["sourceAssetId"] == source_id
    assert body["data"]["derivation"] == {
        "ruleId": "hourly",
        "method": "interval",
        "range": {"start": gns(1), "end": gns(3)},
        "label": "Hour 14:00",
    }


def test_the_same_derivation_is_the_same_asset_and_a_changed_range_is_refused(repo):
    source_id = _source(repo)
    _, first, _ = call(repo, worker(), "POST", "/assets", derived_body(source_id, gns(1), gns(3)))
    status, again, published = call(
        repo, worker(), "POST", "/assets", derived_body(source_id, gns(1), gns(3))
    )
    assert status == 200 and again["data"] == {
        "decision": "no_op",
        "assetId": first["data"]["assetId"],
    }
    assert published == []
    status, conflict, _ = call(
        repo, worker(), "POST", "/assets", derived_body(source_id, gns(1), gns(4))
    )
    assert status == 409
    assert conflict["error"]["code"] == "DERIVATION_CONFLICT"
    assert conflict["error"]["details"]["assetId"] == first["data"]["assetId"]
    # Another rule starting at the same position is another asset.
    status, other, _ = call(
        repo, worker(), "POST", "/assets", derived_body(source_id, gns(1), gns(2), rule="half")
    )
    assert status == 201 and other["data"]["assetId"] != first["data"]["assetId"]


def test_who_may_register_a_derived_asset(repo):
    source_id = _source(repo)
    body = derived_body(source_id, gns(1), gns(3))
    assert call(repo, viewer(), "POST", "/assets", body)[0] == 403
    assert call(repo, worker("conn-other"), "POST", "/assets", body)[0] == 403
    status, data, _ = call(repo, service(), "POST", "/assets", body)
    assert status == 201, data


def test_a_derived_registration_names_one_identity_and_no_object(repo):
    source_id = _source(repo)
    # A derivation takes a storageLocation only when it is the cut's own SOURCE
    # (test_derived_own_source); an object location is refused.
    object_location = {
        **source_registration(),
        "storageLocation": {"provider": "s3", "uri": "s3://bucket/key.mp4"},
    }
    both = {**derived_body(source_id, gns(1), gns(3)), **object_location}
    assert call(repo, worker(), "POST", "/assets", both)[0] in (400, 422)
    with_checksum = derived_body(source_id, gns(1), gns(3), checksum={"value": "abc"})
    assert call(repo, worker(), "POST", "/assets", with_checksum)[0] in (400, 422)
    neither = {"classification": {"mediaType": "video"}}
    assert call(repo, worker(), "POST", "/assets", neither)[0] in (400, 422)
    status, body, _ = call(
        repo, worker(), "POST", "/assets", derived_body("missing", gns(1), gns(3))
    )
    assert status == 404, body
    bad_range = derived_body(source_id, gns(3), gns(1))
    status, body, _ = call(repo, worker(), "POST", "/assets", bad_range)
    assert status == 400 and "range.end" in body["error"]["message"]
    other_type = derived_body(source_id, gns(1), gns(3), classification={"mediaType": "audio"})
    assert call(repo, worker(), "POST", "/assets", other_type)[0] == 400


def test_a_derived_asset_on_air_plays_its_source(repo):
    """A cut of a live source has no media of its own until it completes and a pipeline
    stages it; meanwhile it plays the source over its own timeline. The core carries the
    source's ``source_ref`` (the media Lambda's viewer check reads ``sourceRef`` +
    ``connectorId``) and the resolve answers the HLS descriptor with no representation."""
    source_id = _source(repo)
    status, body, _ = call(
        repo, worker(), "POST", "/assets", derived_body(source_id, gns(1), gns(3))
    )
    assert status == 201, body
    derived_id = body["data"]["assetId"]
    status, body, _ = call(
        repo, viewer(), "GET", f"/assets/{derived_id}", path_params={"asset_id": derived_id}
    )
    assert status == 200 and body["data"]["sourceRef"] == SRC
    assert body["data"]["connectorId"] == "conn-1"

    status, body, _ = call(
        repo,
        viewer(),
        "POST",
        f"/assets/{derived_id}/resolve",
        {"accepts": ["proxy/viewing", "source/original"]},
        path_params={"asset_id": derived_id},
    )
    assert status == 200, body
    data = body["data"]
    assert data["representationId"] is None and data["components"] == []
    assert data["purpose"] == "source/original"
    # On air: start-over from the cut's own start; the media Lambda ends it at the
    # cut's end.
    assert data["playback"] == {
        "kind": "tams",
        "url": f"media/tams/{derived_id}/sources/{SRC}",
        "live": True,
        "origin": _tams(gns(1)),
        "timerange": f"[{_tams(gns(1))}_",
    }
    # Without source/original among the accepts there is nothing to play: the usual 404.
    status, body, _ = call(
        repo,
        viewer(),
        "POST",
        f"/assets/{derived_id}/resolve",
        {"accepts": ["proxy/viewing"]},
        path_params={"asset_id": derived_id},
    )
    assert status == 404 and body["error"]["code"] == "REPRESENTATION_UNAVAILABLE"


def test_a_derived_asset_keeps_playing_its_source_once_it_has_a_proxy(repo):
    """Once complete, pipelines give the cut representations of its own (the staged
    media, a viewing proxy). The player still plays the store: the resolve that prefers
    the proxy answers the proxy's bytes AND the source's TAMS descriptor over the
    derived asset's own range."""
    source_id = _source(repo)
    status, body, _ = call(
        repo, worker(), "POST", "/assets", derived_body(source_id, gns(1), gns(3))
    )
    derived_id = body["data"]["assetId"]
    status, _, _, _ = put_timeline(
        repo, derived_id, {"start": gns(1), "head": gns(3), "end": gns(3), "segmentDuration": 6}
    )
    assert status in (200, 201)
    repo.put_representation(
        "t1",
        derived_id,
        {
            "representation_id": "rep-proxy",
            "version": 1,
            "purposes": ["proxy/viewing"],
            "structure": "single_file",
        },
    )
    repo.put_component("t1", derived_id, "rep-proxy", {"component_id": "c1", "kind": "video"})
    repo.put_location(
        "t1",
        derived_id,
        "rep-proxy",
        "c1",
        {
            "location_id": "l1",
            "component_id": "c1",
            "uri": "s3://derived/proxy.mp4",
            "provider": "s3",
            "storage_status": "available",
        },
    )
    status, body, _ = call(
        repo,
        viewer(),
        "POST",
        f"/assets/{derived_id}/resolve",
        {"accepts": ["proxy/viewing", "source/original"]},
        path_params={"asset_id": derived_id},
    )
    assert status == 200, body
    assert body["data"]["representationId"] == "rep-proxy"
    assert body["data"]["playback"] == {
        "kind": "tams",
        "url": f"media/tams/{derived_id}/sources/{SRC}",
        "live": False,
        "origin": _tams(gns(1)),
        "timerange": f"[{_tams(gns(1))}_{_tams(gns(3))})",
    }


# --- windows -------------------------------------------------------------------------------


def test_an_open_source_is_analysed_from_now_and_announces_windows_once_with_a_cursor(repo):
    source_id = _source(repo)
    # Met while open, with two and a half windows of history: nothing of the history is
    # announced; the cursor sits on the grid line at or before the head.
    status, data, _, announced = put_timeline(
        repo, source_id, {"start": ns(0), "head": gns(2, 30), "windowSeconds": 60}
    )
    assert status == 200, data
    assert announced == []
    assert data["data"]["mediaTimeline"]["windowSeconds"] == 60
    assert repo.find_meta_core("t1", source_id)["media_timeline"]["window_cursor"] == gns(2)

    # A head advance inside the window announces nothing; reaching its end announces the
    # first window to complete since watching began.
    _, _, _, none = put_timeline(repo, source_id, {"start": ns(0), "head": gns(2, 59)})
    assert none == []
    _, _, _, more = put_timeline(repo, source_id, {"start": ns(0), "head": gns(4, 10)})
    assert [(a["range"]["start"], a["range"]["end"]) for a in more] == [
        (gns(2), gns(3)),
        (gns(3), gns(4)),
    ]
    first = more[0]
    assert first["asset_id"] == source_id and first["source_asset_id"] == source_id
    assert first["connector_id"] == "conn-1" and first["source_ref"] == SRC
    assert first["media_type"] == "video" and first["first_window"] is True
    assert first["event_id"] == f"evt-{first['window_id']}"
    # No pre-minted name: each window pipeline's trigger names its own run from
    # event_id, so the runs of one window never share an execution row.
    assert "execution_name" not in first
    assert "rule_id" not in first
    # What stage-media-range needs without reading the asset (R9).
    assert first["timeline_start"] == ns(0) and first["live"] is True
    assert first["derived"] is False
    assert more[1]["first_window"] is False
    assert repo.find_meta_core("t1", source_id)["media_timeline"]["window_cursor"] == gns(4)
    # The same write again announces nothing (the cursor moved).
    _, _, _, again = put_timeline(repo, source_id, {"start": ns(0), "head": gns(4, 10)})
    assert again == []


def test_the_answer_says_how_many_windows_the_write_announced_and_the_cursor(repo):
    source_id = _source(repo)
    _, first, _, _ = put_timeline(
        repo, source_id, {"start": ns(0), "head": gns(2, 30), "windowSeconds": 60}
    )
    assert (first["data"]["windowsAnnounced"], first["data"]["windowCursor"]) == (0, gns(2))
    _, grown, _, announced = put_timeline(repo, source_id, {"start": ns(0), "head": gns(4, 10)})
    assert len(announced) == 2
    assert (grown["data"]["windowsAnnounced"], grown["data"]["windowCursor"]) == (2, gns(4))
    _, same, _, _ = put_timeline(repo, source_id, {"start": ns(0), "head": gns(4, 10)})
    assert (same["data"]["windowsAnnounced"], same["data"]["windowCursor"]) == (0, gns(4))
    # A derived asset announces nothing and keeps no cursor of its own.
    _, body, _ = call(repo, worker(), "POST", "/assets", derived_body(source_id, gns(1), gns(3)))
    derived_id = body["data"]["assetId"]
    _, derived, _, _ = put_timeline(repo, derived_id, {"start": gns(1), "head": gns(2)})
    assert (derived["data"]["windowsAnnounced"], derived["data"]["windowCursor"]) == (0, None)


def test_a_source_complete_on_first_contact_is_announced_whole(repo):
    source_id = _source(repo)
    _, _, _, announced = put_timeline(
        repo, source_id, {"start": ns(0), "head": gns(2, 30), "end": gns(2, 30)}
    )
    assert [(a["range"]["start"], a["range"]["end"]) for a in announced] == [
        (gns(0), gns(1)),
        (gns(1), gns(2)),
        (gns(2), gns(2, 30)),
    ]
    assert announced[0]["first_window"] is True


def test_windows_are_placed_on_the_derived_asset_covering_them(repo):
    source_id = _source(repo)
    _, body, _ = call(repo, worker(), "POST", "/assets", derived_body(source_id, gns(1), gns(3)))
    derived_id = body["data"]["assetId"]
    # Watched from the first grid line, then grown through the derived asset's range.
    put_timeline(repo, source_id, {"start": ns(0), "head": gns(0)})
    _, _, _, announced = put_timeline(repo, source_id, {"start": ns(0), "head": gns(4)})
    placed = [
        (a["asset_id"], a["range"]["start"], a["range"]["end"], a.get("rule_id"), a["first_window"])
        for a in announced
    ]
    assert [a["derived"] for a in announced] == [False, True, True, False]
    # A derived window's zero is the cut's start; the source's is its timeline start.
    assert [a["timeline_start"] for a in announced] == [ns(0), gns(1), gns(1), ns(0)]
    assert placed == [
        (source_id, gns(0), gns(1), None, True),
        (derived_id, gns(1), gns(2), "hourly", True),
        (derived_id, gns(2), gns(3), "hourly", False),
        (source_id, gns(3), gns(4), None, False),
    ]
    assert all(a["source_asset_id"] == source_id for a in announced)
    assert len({a["window_id"] for a in announced}) == 4


def test_a_complete_source_announces_its_partial_tail_once(repo):
    source_id = _source(repo)
    put_timeline(repo, source_id, {"start": ns(0), "head": gns(0)})
    put_timeline(repo, source_id, {"start": ns(0), "head": gns(1)})
    _, _, _, announced = put_timeline(
        repo, source_id, {"start": ns(0), "head": gns(1, 20), "end": gns(1, 20)}
    )
    assert [(a["range"]["start"], a["range"]["end"]) for a in announced] == [(gns(1), gns(1, 20))]
    _, _, _, again = put_timeline(
        repo, source_id, {"start": ns(0), "head": gns(1, 20), "end": gns(1, 20)}
    )
    assert again == []


def test_a_derived_timeline_announces_nothing_and_its_completion_says_derived(repo):
    source_id = _source(repo)
    _, body, _ = call(repo, worker(), "POST", "/assets", derived_body(source_id, gns(1), gns(3)))
    derived_id = body["data"]["assetId"]
    status, _, published, announced = put_timeline(
        repo, derived_id, {"start": gns(1), "head": gns(3), "end": gns(3)}
    )
    assert status == 200
    assert announced == []
    (changed,) = published
    assert type(changed).__name__ == "AssetMediaTimelineChanged"
    assert changed.state == "complete" and changed.derived is True
    assert changed.source_asset_id == source_id
    # Only the connector that owns the source may write the derived asset's timeline.
    status, _, _, _ = put_timeline(
        repo, derived_id, {"start": gns(1), "head": gns(3), "end": gns(3)}, ctx=worker("conn-2")
    )
    assert status == 403


def test_the_clock_is_kept_on_the_timeline(repo):
    source_id = _source(repo)
    status, data, _, _ = put_timeline(
        repo,
        source_id,
        {"start": ns(0), "head": ns(5), "clock": {"kind": "epoch_tai", "offsetSeconds": -37}},
    )
    assert status == 200, data
    assert data["data"]["mediaTimeline"]["clock"] == {"kind": "epoch_tai", "offsetSeconds": -37.0}
    status, data, _, _ = put_timeline(
        repo, source_id, {"start": ns(0), "head": ns(6), "clock": {"kind": "sidereal"}}
    )
    assert status == 400


def test_incoming_relationships_page_and_narrow_by_type(repo):
    """R1 / task 0.17: a source gains one incoming DERIVED_FROM per derived asset for as
    long as it is watched, so the incoming read pages and narrows by key prefix."""
    source_id = _source(repo)
    for k in range(5):
        status, body, _ = call(
            repo, worker(), "POST", "/assets", derived_body(source_id, gns(k), gns(k + 1))
        )
        assert status == 201, body
    path = f"/assets/{source_id}/relationships"
    status, body, _ = call(
        repo,
        viewer(),
        "GET",
        path,
        query={"direction": "incoming", "limit": "2"},
        path_params={"asset_id": source_id},
    )
    assert status == 200, body
    first = body["data"]
    assert len(first["relationships"]) == 2 and first["nextCursor"]
    seen = [r["sourceAssetId"] for r in first["relationships"]]
    cursor = first["nextCursor"]
    while cursor:
        status, body, _ = call(
            repo,
            viewer(),
            "GET",
            path,
            query={"direction": "incoming", "limit": "2", "cursor": cursor},
            path_params={"asset_id": source_id},
        )
        assert status == 200
        seen += [r["sourceAssetId"] for r in body["data"]["relationships"]]
        cursor = body["data"]["nextCursor"]
    assert len(seen) == 5 and len(set(seen)) == 5
    # the type narrows by key prefix: nothing of another type comes back
    status, body, _ = call(
        repo,
        viewer(),
        "GET",
        path,
        query={"direction": "incoming", "type": "VERSION_OF"},
        path_params={"asset_id": source_id},
    )
    assert status == 200 and body["data"]["relationships"] == []
    status, _, _ = call(
        repo,
        viewer(),
        "GET",
        path,
        query={"direction": "incoming", "limit": "0"},
        path_params={"asset_id": source_id},
    )
    assert status == 400
    status, _, _ = call(
        repo,
        viewer(),
        "GET",
        path,
        query={"direction": "incoming", "cursor": "not-a-cursor"},
        path_params={"asset_id": source_id},
    )
    assert status == 400


def test_placement_reads_the_claims_by_rule_and_time_not_the_edges(repo):
    """R7 / task 0.12: placement lists the source's DERIVEDRULE# rows and reads each
    rule's DERIVED# claims by time range, strongly consistent; the incoming edges —
    one per derived asset the source ever had — are never read."""
    from infra import keys

    source_id = _source(repo)
    for k in range(6):
        status, _, _ = call(
            repo, worker(), "POST", "/assets", derived_body(source_id, gns(k), gns(k + 1))
        )
        assert status == 201
    # the claims sort by time: padded starts
    rows = repo._query_all(
        KeyConditionExpression=__import__("boto3")
        .dynamodb.conditions.Key("PK")
        .eq(keys.asset_pk("t1", source_id))
        & __import__("boto3").dynamodb.conditions.Key("SK").begins_with("DERIVED#hourly#")
    )
    assert [r["SK"] for r in rows] == sorted(r["SK"] for r in rows)
    assert all(len(r["SK"].rsplit("#", 1)[1]) == keys.DERIVED_CLAIM_START_WIDTH for r in rows)
    assert repo.list_derived_rules("t1", source_id) == ["hourly"]

    reads: list[dict] = []
    real_query, real_edges = repo._table.query, repo.find_relationships_to
    repo.find_relationships_to = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("placement read the incoming edges")
    )

    def _query(**kwargs):
        reads.append(kwargs)
        return real_query(**kwargs)

    repo._table.query = _query
    try:
        put_timeline(repo, source_id, {"start": ns(0), "head": gns(0)})
        reads.clear()
        _, _, _, announced = put_timeline(repo, source_id, {"start": ns(0), "head": gns(3)})
    finally:
        repo._table.query, repo.find_relationships_to = real_query, real_edges
    placed = [
        (a["asset_id"] != source_id, a["range"]["start"], a["range"]["end"]) for a in announced
    ]
    assert placed == [(True, gns(0), gns(1)), (True, gns(1), gns(2)), (True, gns(2), gns(3))]
    # the claim reads: the only descending queries of the write, strongly consistent
    claim_reads = [r for r in reads if r.get("ScanIndexForward") is False]
    assert len(claim_reads) == 1  # one rule, one bounded range read
    assert all(r.get("ConsistentRead") for r in claim_reads)
    # no GSI read at all during placement
    assert not any(r.get("IndexName") for r in reads)


def test_claim_range_read_stops_at_the_first_claim_at_or_before_the_window(repo):
    source_id = _source(repo)
    for k in range(10):
        call(repo, worker(), "POST", "/assets", derived_body(source_id, gns(k), gns(k + 1)))
    met = repo.find_derived_claims_meeting(
        "t1", source_id, rule_id="hourly", start=int(gns(4)) + 5, end=int(gns(6)) - 5
    )
    assert [(c["start"], c["end"]) for c in met] == [(gns(4), gns(5)), (gns(5), gns(6))]
    # a window entirely before the first cut: nothing, and nothing at all for an unknown rule
    assert (
        repo.find_derived_claims_meeting(
            "t1", source_id, rule_id="hourly", start=0, end=int(gns(0))
        )
        == []
    )
    assert (
        repo.find_derived_claims_meeting("t1", source_id, rule_id="daily", start=0, end=int(gns(9)))
        == []
    )
