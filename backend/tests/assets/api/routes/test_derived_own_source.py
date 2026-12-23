# ruff: noqa: F811 — the moto harness fixtures are imported from test_live_source_assets
"""A derived cut given its own source location (``derivedFrom`` + a source ``storageLocation``).

A live-source connector that copied a cut into its store re-registers the cut with the
new Source. Over a moto table through the real Lambda handler: the derivation resolves
as before, then the cut gains a source representation, its ``LOCPTR`` and a core
``source_ref`` naming its own Source, in one transaction.
"""

from __future__ import annotations

from domain.source_renditions import rendition_representation_id

from tests.assets.api.routes.test_derived_assets_and_windows import (
    _tams,
    derived_body,
    gns,
    service,
)
from tests.assets.api.routes.test_live_source_assets import (  # noqa: F401
    ENDPOINT,
    SRC,
    URI,
    call,
    register,
    repo,
    viewer,
    worker,
)

CUT_REF = "5a1d0000-0000-5000-8000-000000000003"
CUT_FLOW = "5a1d0000-0000-5000-8000-000000000004"
CUT_URI = f"source://store.example.test/{CUT_REF}"


def own_source(ref: str = CUT_REF, store: str = "store.example.test", **extra) -> dict:
    return {
        "connectorId": "conn-1",
        "storageLocation": {
            "provider": "source",
            "uri": f"source://{store}/{ref}",
            "locator": {"sourceRef": ref, "endpoint": ENDPOINT, "flowId": CUT_FLOW},
        },
        **extra,
    }


def _source(repo) -> str:
    _, body, _ = register(repo)
    return body["data"]["assetId"]


def _cut(repo, source_id: str) -> str:
    status, body, _ = call(
        repo, worker(), "POST", "/assets", derived_body(source_id, gns(1), gns(3))
    )
    assert status == 201, body
    return body["data"]["assetId"]


def attach(repo, source_id: str, ctx=None, **kw):
    body = {**derived_body(source_id, gns(1), gns(3)), **own_source(**kw)}
    return call(repo, ctx or worker(), "POST", "/assets", body)


def _resolve(repo, asset_id: str):
    return call(
        repo,
        viewer(),
        "POST",
        f"/assets/{asset_id}/resolve",
        {"accepts": ["proxy/viewing", "source/original"]},
        path_params={"asset_id": asset_id},
    )


def test_the_worker_attaches_its_cuts_own_source(repo):
    source_id = _source(repo)
    cut_id = _cut(repo, source_id)

    status, body, published = attach(repo, source_id)

    assert status == 200, body
    assert body["data"]["decision"] == "no_op"
    assert body["data"]["assetId"] == cut_id
    assert body["data"]["sourceLocationAttached"] is True
    core = repo.find_meta_core("t1", cut_id)
    assert core["source_ref"] == CUT_REF and core["source_location_attached_at"]
    # Unchanged: still the same cut of the same source by the same connector.
    assert core["source_asset_id"] == source_id and core["connector_id"] == "conn-1"
    assert core["derivation"]["start"] == gns(1)
    (location,) = repo.list_locations("t1", cut_id)
    assert location["provider"] == "source" and location["uri"] == CUT_URI
    assert location["identity"] is True
    # The attach writes the derived asset's one rendition: its external
    # id is the locator's flowId, source/original + proxy/viewing, produced by a
    # derived_source, with the core's renditions summary.
    rep_id = rendition_representation_id("t1", cut_id, CUT_FLOW)
    rep = repo.get_representation("t1", cut_id, rep_id)
    assert rep["purposes"] == ["source/original", "proxy/viewing"]
    assert rep["produced_by"] == {"kind": "derived_source", "connector_id": "conn-1"}
    assert rep["source_rendition"]["external_id"] == CUT_FLOW
    assert rep["source_rendition"]["playing"] is True
    assert rep["source_rendition"]["timerange"] == {"start": gns(1), "end": gns(3)}
    assert rep["provenance"]
    summary = core["source_renditions"]
    assert summary["playing_external_id"] == CUT_FLOW
    assert summary["identity_representation_id"] == rep_id
    # The identity rendition is the cut's source file.
    assert core["source_representation_id"] == rep_id
    assert "provider" not in summary and "observed_at_ms" not in summary
    # Only the renditions event: no representation trigger, attribution, lineage
    # projection or knowledge-base sync reacts to it.
    (event,) = published
    assert type(event).__name__ == "AssetSourceRenditionsChanged"
    assert event.added == [rep_id] and event.provider == ""
    assert event.suppress_triggers is True


def test_a_new_cut_can_be_minted_with_its_own_source_in_one_request(repo):
    source_id = _source(repo)

    status, body, _ = attach(repo, source_id)

    assert status == 201, body
    assert body["data"]["decision"] == "new_asset"
    assert body["data"]["sourceLocationAttached"] is True
    assert repo.find_meta_core("t1", body["data"]["assetId"])["source_ref"] == CUT_REF


def test_attaching_again_is_a_no_op(repo):
    source_id = _source(repo)
    _cut(repo, source_id)
    attach(repo, source_id)

    status, body, published = attach(repo, source_id)

    assert status == 200, body
    assert body["data"]["sourceLocationAttached"] is False
    assert published == []


def test_a_different_source_on_the_cut_is_a_conflict(repo):
    source_id = _source(repo)
    _cut(repo, source_id)
    attach(repo, source_id)

    status, body, _ = attach(repo, source_id, ref="5a1d0000-0000-5000-8000-0000000000aa")

    assert status == 409 and body["error"]["code"] == "SOURCE_LOCATION_CONFLICT"


def test_a_source_held_by_another_asset_is_a_conflict(repo):
    source_id = _source(repo)
    _cut(repo, source_id)

    # The origin's own Source is held by the origin asset.
    status, body, _ = attach(repo, source_id, ref=SRC)

    assert status == 409 and body["error"]["code"] == "SOURCE_LOCATION_CONFLICT"
    assert body["error"]["details"]["assetId"] == source_id


def test_a_held_source_is_refused_before_a_cut_is_minted(repo):
    source_id = _source(repo)

    status, body, _ = attach(repo, source_id, ref=SRC)

    assert status == 409 and body["error"]["code"] == "SOURCE_LOCATION_CONFLICT"
    assert repo.find_relationships_to("t1", source_id) == []


def test_only_the_cuts_connector_worker_attaches(repo):
    source_id = _source(repo)
    cut_id = _cut(repo, source_id)

    assert attach(repo, source_id, ctx=worker("conn-other"))[0] == 403
    assert attach(repo, source_id, ctx=service())[0] == 403
    assert attach(repo, source_id, ctx=viewer())[0] == 403
    assert repo.list_locations("t1", cut_id) == []


def test_a_trashed_cut_is_refused(repo):
    source_id = _source(repo)
    cut_id = _cut(repo, source_id)
    repo.update_meta_core("t1", cut_id, {"status": "trashed"})

    status, body, _ = attach(repo, source_id)

    assert status == 409 and body["error"]["code"] == "SOURCE_ASSET_DELETED"
    assert repo.find_locptr("t1", "source", CUT_URI) is None


def test_a_source_in_another_store_is_refused(repo):
    source_id = _source(repo)
    _cut(repo, source_id)

    status, body, _ = attach(repo, source_id, store="other-store.example.test")

    assert status == 400, body


def test_a_derivation_with_a_non_source_location_is_refused(repo):
    source_id = _source(repo)
    body = {
        **derived_body(source_id, gns(1), gns(3)),
        "connectorId": "conn-1",
        "storageLocation": {"provider": "s3", "uri": "s3://bucket/key.mp4"},
    }
    assert call(repo, worker(), "POST", "/assets", body)[0] in (400, 422)


def test_by_location_takes_no_source_uri_for_the_cut(repo):
    # By-location names an object by storage root and key; a cut's own source has no
    # object there, so a source URI is refused rather than looked up.
    source_id = _source(repo)
    _cut(repo, source_id)
    attach(repo, source_id)

    status, body, _ = call(
        repo,
        viewer(),
        "GET",
        "/assets/by-location",
        query={"provider": "source", "storageUri": CUT_URI},
    )

    assert status == 400, body


def test_resolve_plays_the_cut_from_its_own_source_over_its_own_range(repo):
    source_id = _source(repo)
    cut_id = _cut(repo, source_id)
    _, before, _ = _resolve(repo, cut_id)
    assert before["data"]["representationId"] is None
    assert before["data"]["playback"]["url"] == f"media/tams/{cut_id}/sources/{SRC}"

    attach(repo, source_id)
    status, after, _ = _resolve(repo, cut_id)

    assert status == 200, after
    assert after["data"]["representationId"] is not None
    (component,) = after["data"]["components"]
    playback = after["data"]["playback"]
    assert playback["url"] == f"media/tams/{cut_id}/sources/{CUT_REF}"
    assert playback["origin"] == _tams(gns(1)) == before["data"]["playback"]["origin"]
    assert playback["timerange"] == before["data"]["playback"]["timerange"]
    status, read, _ = call(
        repo, viewer(), "GET", f"/assets/{cut_id}", path_params={"asset_id": cut_id}
    )
    assert status == 200 and read["data"]["sourceRef"] == CUT_REF


def test_a_cut_without_its_own_source_still_plays_its_origin(repo):
    source_id = _source(repo)
    cut_id = _cut(repo, source_id)

    status, body, _ = _resolve(repo, cut_id)

    assert status == 200
    assert body["data"]["representationId"] is None and body["data"]["components"] == []
    assert body["data"]["playback"]["url"] == f"media/tams/{cut_id}/sources/{SRC}"


def test_a_cut_with_its_own_renditions_plays_its_playing_flow_over_its_own_range(repo):
    """Once the cut's own Source has a fresh renditions snapshot, the resolve names the
    playing rendition's flow, so the player skips the Source and its flow list."""
    from datetime import UTC, datetime, timedelta

    from tests.assets.api.routes.test_manage_source_renditions import muxed, put, snapshot

    source_id = _source(repo)
    cut_id = _cut(repo, source_id)
    _, before, _ = _resolve(repo, cut_id)
    attach(repo, source_id)
    observed = datetime.now(UTC) - timedelta(minutes=1)
    status, out, _ = put(
        repo,
        cut_id,
        snapshot(muxed(CUT_FLOW), sourceRef=CUT_REF, playing=CUT_FLOW, observed=observed),
    )
    assert status == 200, out

    status, after, _ = _resolve(repo, cut_id)

    assert status == 200, after
    playback = after["data"]["playback"]
    assert playback["url"] == f"media/tams/{cut_id}/flows/{CUT_FLOW}?include_timerange=true"
    assert playback["origin"] == before["data"]["playback"]["origin"]
    assert playback["timerange"] == before["data"]["playback"]["timerange"]
