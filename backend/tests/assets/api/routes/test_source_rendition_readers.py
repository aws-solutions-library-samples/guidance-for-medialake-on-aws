# ruff: noqa: F811 — the moto harness fixtures are imported from test_live_source_assets
"""What reads a source's renditions.

Over a moto table through the real Lambda handler:

* the asset read: ``sourceRenditions`` (playing fields gated), the typed rendition
  blocks, provider facts as the provider said them, versions skipped;
* AC 20: after the first snapshot the read and the search document keep the
  provenance stamp, the "⭑ original" marker is on the playing rendition only, and the
  stopped rendition's duration never bounds a segment;
* a derived asset's ``originSourceRenditions`` and a source asset's ``derivedRanges``;
* resolve: the tie-break (live: the rendition; complete: the file), ``maxHeight`` on
  ``technical.video.height``, the entry component and identity location first, the
  descriptor naming the playing rendition's flow only while the gate holds;
* the storage rollup skips rendition locations.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from domain.original_source import derive_original_source, select_tier1_representation
from domain.segment_service import resolve_asset_duration_seconds
from domain.source_renditions import rendition_representation_id
from domain.storage_service import recompute_effective_storage
from infra.tree import assemble_tree

from shared_utilities.request_context import RequestContext
from tests.assets.api.routes.test_derived_assets_and_windows import derived_body, gns
from tests.assets.api.routes.test_live_source_assets import (  # noqa: F401
    SRC,
    call,
    register,
    repo,
    viewer,
    worker,
)
from tests.assets.api.routes.test_manage_source_renditions import (
    ROOT,
    STOPPED,
    muxed,
    put,
    snapshot,
)

NOW = datetime.now(UTC) - timedelta(minutes=1)


def _live(repo, *, observed=None, extra=()) -> str:
    _, body, _ = register(repo)
    asset_id = body["data"]["assetId"]
    stopped = muxed(STOPPED, playing=False, state="stopped")
    stopped["technical"]["general"]["duration_seconds"] = 649149
    status, out, _ = put(
        repo, asset_id, snapshot(muxed(), stopped, *extra, observed=observed or NOW)
    )
    assert status == 200, out
    return asset_id


def read(repo, asset_id, query=None):
    status, body, _ = call(
        repo,
        viewer(),
        "GET",
        f"/assets/{asset_id}",
        query=query,
        path_params={"asset_id": asset_id},
    )
    assert status == 200, body
    return body["data"]


def resolve(repo, asset_id, accepts=("proxy/viewing", "source/original"), **extra):
    return call(
        repo,
        viewer(),
        "POST",
        f"/assets/{asset_id}/resolve",
        {"accepts": list(accepts), **extra},
        path_params={"asset_id": asset_id},
    )


def _rep(data, external_id):
    return next(
        r
        for r in data["representations"]
        if (r.get("sourceRendition") or {}).get("externalId") == external_id
    )


# --- the asset read -------------------------------------------------------------------------


def test_the_read_carries_the_summary_and_the_typed_blocks(repo):
    asset_id = _live(repo)
    data = read(repo, asset_id)

    summary = data["sourceRenditions"]
    assert summary["provider"] == "tams" and summary["revision"] == 1
    assert summary["playingExternalId"] == ROOT
    assert summary["playingRepresentationId"] == rendition_representation_id("t1", asset_id, ROOT)
    assert (summary["representationCount"], summary["removedCount"]) == (2, 0)
    playing = _rep(data, ROOT)
    assert playing["status"] == "active" and playing["structure"] == "multi_track_package"
    block = playing["sourceRendition"]
    assert block["state"] == "growing" and block["playing"] is True
    assert block["playbackRef"] == ROOT and block["label"] == "tams1"
    # What the provider said is shown as it said it.
    assert block["providerFacts"]["data"]["store_status"] == "ingesting"
    assert playing["technical"]["video"]["providerFacts"]["data"]["scope"] == "member"
    (comp,) = playing["components"]
    assert comp["role"] == f"video.{ROOT}" and comp["status"] == "active"
    assert comp["sourceRendition"]["externalId"] == ROOT
    assert "derivedRanges" in data and data["derivedRanges"] == []


def test_versions_skip_renditions(repo):
    asset_id = _live(repo)
    data = read(repo, asset_id, query={"include": "versions"})
    assert {r["versionCount"] for r in data["representations"]} == {0}


@pytest.mark.parametrize(
    "core",
    [
        {"connector_deleted_id": "conn-1"},  # keep_assets
        {"connector_id": None},  # orphaned
        {"connector_id": "conn-2"},  # adopted, no snapshot of its own yet
    ],
)
def test_the_playing_fields_close_with_the_gate(repo, core):
    asset_id = _live(repo)
    repo.update_meta_core("t1", asset_id, core)
    summary = read(repo, asset_id)["sourceRenditions"]
    assert summary["playingExternalId"] is None and summary["playingRepresentationId"] is None
    status, body, _ = resolve(repo, asset_id)
    assert status == 200, body
    # The playing rendition still resolves; the descriptor plays the Source (or, with
    # no connector to read through, there is none).
    assert body["data"]["representationId"] == rendition_representation_id("t1", asset_id, ROOT)
    playback = body["data"].get("playback")
    assert playback is None or playback["url"] == f"media/tams/{asset_id}/sources/{SRC}"


def test_a_snapshot_older_than_twice_its_interval_closes_the_gate(repo):
    asset_id = _live(repo, observed=datetime.now(UTC) - timedelta(hours=3))
    assert read(repo, asset_id)["sourceRenditions"]["playingExternalId"] is None
    status, body, _ = resolve(repo, asset_id)
    assert status == 200
    assert body["data"]["playback"]["url"] == f"media/tams/{asset_id}/sources/{SRC}"
    assert body["data"]["representationId"] == rendition_representation_id("t1", asset_id, ROOT)


# --- AC 20 -------------------------------------------------------------------------------------


def test_provenance_marker_and_duration_after_the_first_snapshot(repo):
    _, body, _ = register(repo)
    asset_id = body["data"]["assetId"]
    stamp = read(repo, asset_id)["representations"][0]["provenance"]
    assert stamp

    stopped = muxed(STOPPED, playing=False, state="stopped")
    stopped["technical"]["general"]["duration_seconds"] = 649149
    put(repo, asset_id, snapshot(muxed(), stopped, observed=NOW))

    data = read(repo, asset_id)
    marked = [r for r in data["representations"] if r.get("originalSource")]
    assert [r["sourceRendition"]["externalId"] for r in marked] == [ROOT]
    assert marked[0]["originalSource"]["provider"] == "source"
    assert marked[0]["originalSource"]["connectorId"] == "conn-1"
    assert marked[0]["provenance"] == stamp

    # The search document's provenance facets come from the same representation.
    tree = assemble_tree(repo.get_asset_tree("t1", asset_id))
    tier1 = select_tier1_representation(tree["representations"])
    assert tier1["source_rendition"]["external_id"] == ROOT
    from workers.index_assets.logic import _asset_provenance

    assert _asset_provenance(tree["representations"]) != {}

    # The stopped run's 7.5 days never bound a segment: a live asset has no bound.
    core = repo.find_meta_core("t1", asset_id)
    assert resolve_asset_duration_seconds(core, tree["representations"]) is None


def test_a_derived_source_rendition_carries_the_marker_and_tier1():
    rep = {
        "representation_id": "rep-rend-x",
        "purposes": ["source/original", "proxy/viewing"],
        "produced_by": {"kind": "derived_source", "connector_id": "conn-1"},
        "source_rendition": {"external_id": "f"},
        "components": [{"locations": [{"provider": "source", "connector_id": "conn-1"}]}],
    }
    other = {
        **rep,
        "representation_id": "rep-rend-y",
        "produced_by": {"kind": "source_observation"},
    }
    assert select_tier1_representation([other, rep]) is rep
    assert derive_original_source(rep)["connector_id"] == "conn-1"
    assert derive_original_source(other) is None


# --- derived assets ------------------------------------------------------------------------------


def test_a_derived_asset_shows_its_origin_renditions_and_the_source_its_ranges(repo):
    asset_id = _live(repo)
    # An hour inside the renditions' store range.
    start = str(1791564353192999936 + 3600 * 10**9)
    end = str(1791564353192999936 + 7200 * 10**9)
    body = derived_body(asset_id, start, end)
    body["derivedFrom"]["originRendition"] = {"externalId": ROOT}
    status, out, _ = call(repo, worker(), "POST", "/assets", body)
    assert status == 201, out
    derived_id = out["data"]["assetId"]

    data = read(repo, derived_id)
    origin = data["originSourceRenditions"]
    assert origin["originAssetId"] == asset_id and origin["provider"] == "tams"
    reps = {r["sourceRendition"]["externalId"]: r for r in origin["representations"]}
    assert set(reps) == {ROOT, STOPPED}
    assert reps[ROOT]["madeFrom"] is True and reps[STOPPED]["madeFrom"] is False
    # The growing rendition is open-ended.
    assert reps[ROOT]["coversRange"] is True
    assert reps[ROOT]["coveredRange"] == {"start": start, "end": end}
    assert "derivedRanges" not in data

    ranges = read(repo, asset_id)["derivedRanges"]
    assert ranges == [{"ruleId": "hourly", "from": start, "until": end}]


def test_a_trashed_origin_is_omitted(repo):
    asset_id = _live(repo)
    status, out, _ = call(repo, worker(), "POST", "/assets", derived_body(asset_id, gns(1), gns(3)))
    derived_id = out["data"]["assetId"]
    assert "originSourceRenditions" in read(repo, derived_id)
    repo.update_meta_core("t1", asset_id, {"status": "trashed"})
    assert "originSourceRenditions" not in read(repo, derived_id)


# --- resolve ---------------------------------------------------------------------------------


def test_resolve_plays_the_playing_renditions_flow_from_its_identity_location(repo):
    asset_id = _live(repo)
    status, body, _ = resolve(repo, asset_id)
    assert status == 200, body
    data = body["data"]
    assert data["representationId"] == rendition_representation_id("t1", asset_id, ROOT)
    assert data["playback"]["url"] == f"media/tams/{asset_id}/flows/{ROOT}?include_timerange=true"
    # The entry component reports the identity form first, as the intake did.
    assert data["components"][0]["location"]["uri"] == f"source://store.example.test/{SRC}"
    # source/original alone resolves the playing rendition too.
    _, body, _ = resolve(repo, asset_id, accepts=("source/original",))
    assert body["data"]["representationId"] == data["representationId"]


def test_max_height_reads_the_video_object(repo):
    asset_id = _live(repo)
    status, _, _ = resolve(repo, asset_id, constraints={"maxHeight": 720})
    assert status == 404
    status, _, _ = resolve(repo, asset_id, constraints={"maxHeight": 1080, "container": "mpegts"})
    assert status == 200


def test_a_ladder_rung_plays_its_playback_ref(repo):
    rung = muxed("1c991a81-0000-4000-8000-000000000009", playing=False)
    rung["purposes"] = ["source/original", "proxy/web"]
    rung["playbackRef"] = ROOT
    asset_id = _live(repo, extra=(rung,))
    status, body, _ = resolve(repo, asset_id, accepts=("proxy/web",))
    assert status == 200, body
    assert body["data"]["representationId"] == rendition_representation_id(
        "t1", asset_id, "1c991a81-0000-4000-8000-000000000009"
    )
    assert (
        body["data"]["playback"]["url"]
        == f"media/tams/{asset_id}/flows/{ROOT}?include_timerange=true"
    )


def _managed_proxy(repo, asset_id):
    repo.put_representation(
        "t1",
        asset_id,
        {
            "representation_id": "rep-proxy01",
            "asset_id": asset_id,
            "purposes": ["proxy/viewing"],
            "structure": "single_file",
            "status": "active",
            "version": 1,
            "technical": {"format": "mp4"},
        },
    )
    repo.put_component(
        "t1",
        asset_id,
        "rep-proxy01",
        {"component_id": "comp-proxy001", "kind": "video", "role": "primary", "layout": "single"},
    )
    repo.put_location(
        "t1",
        asset_id,
        "rep-proxy01",
        "comp-proxy001",
        {
            "location_id": "loc-proxy001",
            "component_id": "comp-proxy001",
            "provider": "s3",
            "uri": "s3://derived/proxy.mp4",
            "origin": "managed",
            "storage_class": "STANDARD",
            "storage_status": "available",
        },
    )


def test_the_tie_break_prefers_the_rendition_while_live_and_the_file_once_complete(repo):
    asset_id = _live(repo)
    _managed_proxy(repo, asset_id)
    rendition = rendition_representation_id("t1", asset_id, ROOT)
    status, body, _ = resolve(repo, asset_id, accepts=("proxy/viewing",))
    assert status == 200 and body["data"]["representationId"] == rendition

    timeline = {"start": "1", "head": "2", "end": "2", "head_updated_at": NOW.isoformat()}
    repo.update_meta_core("t1", asset_id, {"media_timeline": timeline})
    status, body, _ = resolve(repo, asset_id, accepts=("proxy/viewing",))
    assert status == 200 and body["data"]["representationId"] == "rep-proxy01"


# --- storage rollup --------------------------------------------------------------------------


class _Repo:
    def __init__(self, locations):
        self.locations = locations
        self.reps: dict = {}
        self.core: dict = {}

    def list_locations(self, tenant_id, asset_id):
        return self.locations

    def update_representation(self, tenant_id, asset_id, rep_id, updates):
        self.reps[rep_id] = updates

    def update_meta_core(self, tenant_id, asset_id, updates):
        self.core = updates


def test_the_rollup_skips_rendition_locations_and_writes_nothing_on_renditions():
    repo = _Repo(
        [
            {
                "representation_id": "rep-rend-a",
                "storage_class": "STANDARD",
                "storage_status": "available",
                "identity": True,
            },
            {
                "representation_id": "rep-rend-a",
                "storage_class": "GLACIER",
                "storage_status": "deleted",
                "rendition_external_id": "x",
            },
            {
                "representation_id": "rep-proxy",
                "storage_class": "STANDARD",
                "storage_status": "available",
            },
        ]
    )
    result = recompute_effective_storage(repo, tenant_id="t1", asset_id="a1")
    assert set(repo.reps) == {"rep-proxy"}
    assert result["asset_status"] == "available" and result["asset_class"] == "STANDARD"


def test_the_service_worker_permissions_are_not_needed_for_reads(repo):
    """A reader holds assets:read only; nothing on the read needs a writer capability."""
    asset_id = _live(repo)
    ctx = RequestContext(
        tenant_id="t1", user_id="u2", correlation_id="c", permissions=["assets:read"]
    )
    status, _, _ = call(repo, ctx, "GET", f"/assets/{asset_id}", path_params={"asset_id": asset_id})
    assert status == 200
