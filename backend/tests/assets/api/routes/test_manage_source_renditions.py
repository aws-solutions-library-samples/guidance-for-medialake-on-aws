# ruff: noqa: F811 — the moto harness fixtures are imported from test_live_source_assets
"""PUT /assets/{id}/source-renditions over a moto table, through the real Lambda handler.

Design cases: the first snapshot retires the intake representation and moves the
identity location (and its ``LOCPTR``) with the provenance stamp; a repeat is a no-op
that advances ``observed_at``; an older snapshot is refused; renditions are removed,
restored, dropped and purged after the asset trash hold (never under a legal hold); the
identity follows a new playing rendition; the transaction limit; every caller rule,
including a live-source node acting for the asset's connector; and a second provider
that plugs in through the registry (AC 19).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from domain.provider_facts import (
    PROVIDERS,
    FactsLevel,
    ProviderDefinition,
    ProviderFactsSchema,
    build_registry,
)
from domain.source_renditions import rendition_representation_id
from pydantic import BaseModel, ConfigDict

from shared_utilities.request_context import RequestContext
from tests.assets.api.routes import test_live_source_assets as harness
from tests.assets.api.routes.test_live_source_assets import (  # noqa: F401
    ENDPOINT,
    SRC,
    URI,
    register,
    repo,
    viewer,
    worker,
)

ROOT = "087bd52b-0000-4000-8000-000000000001"  # the playing muxed root
STOPPED = "1dad986b-0000-4000-8000-000000000002"
VIDEO = "86430d89-0000-4000-8000-000000000003"
AUDIO = "f5e4ac2e-0000-4000-8000-000000000004"
COLLECTOR = "c0110c70-0000-4000-8000-000000000005"
STORE = "store.example.test"
T0 = datetime(2026, 11, 10, 17, 59, 52, tzinfo=UTC)


def call(repo, ctx, method, path, body=None, path_params=None):
    return harness.call(repo, ctx, method, path, body, path_params=path_params)


def put(repo, asset_id, body, ctx=None):
    return call(
        repo,
        ctx or renditions_worker(),
        "PUT",
        f"/assets/{asset_id}/source-renditions",
        body,
        path_params={"asset_id": asset_id},
    )


def renditions_worker(connector_id="conn-1", permissions=None) -> RequestContext:
    return worker(
        connector_id,
        permissions=permissions
        if permissions is not None
        else ["assets:create", "assets:read", "assets.source-renditions:write"],
    )


def node(connector_id_claim: str | None = None, permissions=None, tenant="t1") -> RequestContext:
    """A live-source node: a pipeline role with ``assets.live-sources:write``."""
    return RequestContext(
        tenant_id=tenant,
        user_id="",
        correlation_id="c1",
        principal_type="service",
        principal_id="live-source-node",
        permissions=permissions
        if permissions is not None
        else ["assets:read", "assets:create", "assets.live-sources:write"],
        raw_claims={} if connector_id_claim is None else {"callerConnectorId": connector_id_claim},
    )


def facts(flow_id: str, **data) -> dict:
    return {"provider": "tams", "schema": "tams.flow/1", "data": {"flow_id": flow_id, **data}}


def muxed(external_id=ROOT, *, playing=True, state="growing", end="1794333353426999936"):
    purposes = ["source/original", "proxy/viewing"] if playing else ["source/original"]
    return {
        "externalId": external_id,
        "purposes": purposes,
        "label": "tams1",
        "state": state,
        "timerange": {"start": "1791564353192999936", "end": end},
        "technical": {
            "format": "mpegts",
            "container": "video/mp2t",
            "general": {"avg_bit_rate": 5711200, "segment_duration_seconds": 7},
            "video": {
                "codec": "video/h264",
                "width": 1920,
                "height": 1080,
                "frame_rate": 29.97,
                "track_id": VIDEO,
                "component_external_id": external_id,
                "provider_facts": facts(VIDEO, scope="member"),
            },
            "audio": [
                {
                    "codec": "audio/aac",
                    "channels": 2,
                    "track_id": AUDIO,
                    "component_external_id": external_id,
                }
            ],
        },
        "components": [{"externalId": external_id, "kind": "video", "format": "mpegts"}],
        "providerFacts": facts(external_id, scope="source", store_status="ingesting"),
    }


def split(external_id=COLLECTOR, members=(VIDEO, AUDIO), *, playing=True):
    components = [{"externalId": m, "kind": "video" if m == VIDEO else "audio"} for m in members]
    technical: dict = {"format": "mpegts"}
    if VIDEO in members:
        technical["video"] = {"codec": "video/h264", "component_external_id": VIDEO}
    technical["audio"] = [
        {"codec": "audio/aac", "component_external_id": AUDIO} for m in members if m == AUDIO
    ]
    return {
        "externalId": external_id,
        "purposes": ["source/original", "proxy/viewing"] if playing else ["source/original"],
        "state": "growing",
        "timerange": {"start": "1791564353192999936"},
        "technical": technical,
        "components": components,
    }


def snapshot(*renditions, observed=T0, playing=ROOT, **extra) -> dict:
    return {
        "provider": "tams",
        "sourceRef": SRC,
        "store": STORE,
        "endpoint": ENDPOINT,
        "observedAt": observed.isoformat().replace("+00:00", "Z"),
        "refreshIntervalSeconds": 3600,
        "complete": True,
        "playingExternalId": playing,
        "renditions": list(renditions) or [muxed()],
        **extra,
    }


def _source(repo) -> str:
    _, body, _ = register(repo)
    return body["data"]["assetId"]


def _rows(repo, asset_id) -> dict:
    return {r["SK"]: r for r in repo.list_rep_rows("t1", asset_id)}


def _rep(asset_id, external_id) -> str:
    return rendition_representation_id("t1", asset_id, external_id)


# --- the first snapshot ------------------------------------------------------------------


def test_the_first_snapshot_retires_the_intake_and_moves_the_identity(repo):
    asset_id = _source(repo)
    intake = repo.find_by_location("t1", "source", URI)
    intake_rep = intake["representation_id"]
    stamp = repo.get_representation("t1", asset_id, intake_rep)["provenance"]

    status, body, published = put(
        repo, asset_id, snapshot(muxed(), muxed(STOPPED, playing=False, state="stopped"))
    )

    assert status == 200, body
    data = body["data"]
    playing_rep, stopped_rep = _rep(asset_id, ROOT), _rep(asset_id, STOPPED)
    assert data["changed"] is True and data["revision"] == 1
    assert sorted(data["added"]) == sorted([playing_rep, stopped_rep])
    rows = _rows(repo, asset_id)
    assert not any(intake_rep in sk for sk in rows), "the intake representation is retired"
    meta = rows[f"REP#{playing_rep}#META"]
    assert meta["purposes"] == ["source/original", "proxy/viewing"]
    assert meta["structure"] == "multi_track_package"
    assert meta["produced_by"] == {"kind": "source_observation", "connector_id": "conn-1"}
    assert meta["source_rendition"]["playing"] is True
    assert meta["provenance"] == stamp, "the stamp moves with the identity"
    assert "provenance" not in rows[f"REP#{stopped_rep}#META"]
    # The entry's component_id is computed from component_external_id.
    (comp,) = [
        r
        for r in rows.values()
        if r["entity_type"] == "component" and r["representation_id"] == playing_rep
    ]
    assert meta["technical"]["video"]["component_id"] == comp["component_id"]
    assert "component_external_id" not in meta["technical"]["video"]
    # The identity location now sits on the playing rendition's entry component, and
    # the pointer names it.
    pointer = repo.find_locptr("t1", "source", URI)
    assert (pointer["representation_id"], pointer["component_id"]) == (
        playing_rep,
        comp["component_id"],
    )
    moved = repo.find_by_location("t1", "source", URI)
    assert moved["identity"] is True and moved["uri"] == URI
    assert moved["locator"]["flowId"]
    renditions = [r for r in rows.values() if r.get("rendition_external_id") == ROOT]
    assert len(renditions) == 1
    assert renditions[0]["uri"] == f"source://{STORE}/{SRC}/renditions/{ROOT}"
    assert repo.find_locptr("t1", "source", renditions[0]["uri"]) is None
    core = repo.find_meta_core("t1", asset_id)
    summary = core["source_renditions"]
    assert summary["playing_external_id"] == ROOT
    assert summary["identity_representation_id"] == playing_rep
    assert summary["retired_intake_representation_id"] == intake_rep
    assert summary["representation_count"] == 2 and summary["removed_count"] == 0
    # The pointer to the source file follows the identity rendition.
    assert core["source_representation_id"] == playing_rep
    (event,) = published
    assert type(event).__name__ == "AssetSourceRenditionsChanged"
    assert sorted(event.added) == sorted(data["added"])
    assert event.retired_representation_id == intake_rep
    assert event.provider == "tams" and event.revision == 1


def test_a_repeat_changes_nothing_and_advances_observed_at(repo):
    asset_id = _source(repo)
    put(repo, asset_id, snapshot())
    later = T0 + timedelta(minutes=10)

    status, body, published = put(repo, asset_id, snapshot(observed=later))

    assert status == 200 and body["data"] == {"changed": False, "revision": 1}
    assert published == []
    core = repo.find_meta_core("t1", asset_id)
    assert core["source_renditions"]["observed_at_ms"] == int(later.timestamp() * 1000)
    # An advance keeps the pointer to the identity rendition.
    assert (
        core["source_representation_id"] == core["source_renditions"]["identity_representation_id"]
    )


def test_an_older_snapshot_is_refused_and_the_same_time_is_accepted(repo):
    asset_id = _source(repo)
    put(repo, asset_id, snapshot())

    status, body, _ = put(repo, asset_id, snapshot(observed=T0 - timedelta(seconds=1)))
    assert status == 409 and body["error"]["code"] == "SOURCE_RENDITIONS_STALE"

    changed = muxed()
    changed["label"] = "renamed"
    status, body, _ = put(repo, asset_id, snapshot(changed))
    assert status == 200 and body["data"]["updated"] == [_rep(asset_id, ROOT)]


# --- remove, restore, drop, purge ---------------------------------------------------------


def test_a_rendition_no_longer_reported_is_removed_then_restored(repo):
    asset_id = _source(repo)
    stopped = muxed(STOPPED, playing=False, state="stopped")
    put(repo, asset_id, snapshot(muxed(), stopped))
    rep = _rep(asset_id, STOPPED)

    status, body, published = put(repo, asset_id, snapshot(observed=T0 + timedelta(minutes=1)))
    assert status == 200 and body["data"]["removed"] == [rep]
    rows = _rows(repo, asset_id)
    meta = rows[f"REP#{rep}#META"]
    assert meta["status"] == "removed" and meta["removed_at"]
    assert meta["technical"]["video"]["width"] == 1920, "facts are kept"
    comps = [
        r
        for r in rows.values()
        if r["entity_type"] == "component" and r["representation_id"] == rep
    ]
    assert comps and all(c["status"] == "removed" for c in comps)
    locs = [
        r for r in rows.values() if r["entity_type"] == "location" and r["representation_id"] == rep
    ]
    assert locs and all(loc["storage_status"] == "available" for loc in locs)
    summary = repo.find_meta_core("t1", asset_id)["source_renditions"]
    assert summary["removed_count"] == 1 and summary["representation_count"] == 2
    assert published[0].removed == [rep]

    status, body, _ = put(
        repo, asset_id, snapshot(muxed(), stopped, observed=T0 + timedelta(minutes=2))
    )
    assert status == 200 and body["data"]["restored"] == [rep]
    meta = _rows(repo, asset_id)[f"REP#{rep}#META"]
    assert meta["status"] == "active" and "removed_at" not in meta


def _age_removed(repo, asset_id, rep, days):
    old = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    repo.update_representation("t1", asset_id, rep, {"removed_at": old})


@pytest.mark.parametrize(
    ("days", "legal_hold", "purged"), [(31, False, True), (29, False, False), (31, True, False)]
)
def test_a_removed_rendition_is_purged_after_the_trash_hold(repo, days, legal_hold, purged):
    asset_id = _source(repo)
    put(repo, asset_id, snapshot(muxed(), muxed(STOPPED, playing=False, state="stopped")))
    put(repo, asset_id, snapshot(observed=T0 + timedelta(minutes=1)))
    rep = _rep(asset_id, STOPPED)
    _age_removed(repo, asset_id, rep, days)
    if legal_hold:
        # main's lifecycle model: a hold is an entry in ``holds`` (``legal_hold`` is gone).
        repo.update_meta_core("t1", asset_id, {"holds": {"h1": {"kind": "legal"}}})

    status, body, _ = put(repo, asset_id, snapshot(observed=T0 + timedelta(minutes=2)))

    assert status == 200
    gone = not any(rep in sk for sk in _rows(repo, asset_id))
    assert gone is purged
    assert body["data"].get("purged", []) == ([rep] if purged else [])


def test_a_component_the_provider_stops_reporting_is_dropped(repo):
    asset_id = _source(repo)
    put(repo, asset_id, snapshot(split(), playing=COLLECTOR))
    rep = _rep(asset_id, COLLECTOR)
    assert len([r for r in _rows(repo, asset_id).values() if r["entity_type"] == "component"]) == 2

    status, body, _ = put(
        repo,
        asset_id,
        snapshot(split(members=(VIDEO,)), playing=COLLECTOR, observed=T0 + timedelta(minutes=1)),
    )

    assert status == 200 and body["data"]["updated"] == [rep]
    rows = _rows(repo, asset_id)
    comps = [r for r in rows.values() if r["entity_type"] == "component"]
    assert [c["source_rendition"]["external_id"] for c in comps] == [VIDEO]
    assert not [
        r for r in rows.values() if (r.get("locator") or {}).get("componentExternalId") == AUDIO
    ]
    # The identity location stayed on the video entry component.
    assert repo.find_by_location("t1", "source", URI)["component_id"] == comps[0]["component_id"]


def test_the_identity_follows_a_new_playing_rendition(repo):
    asset_id = _source(repo)
    put(repo, asset_id, snapshot(muxed(), muxed(STOPPED, playing=False, state="stopped")))

    status, body, published = put(
        repo,
        asset_id,
        snapshot(
            muxed(ROOT, playing=False, state="stopped"),
            muxed(STOPPED),
            playing=STOPPED,
            observed=T0 + timedelta(minutes=1),
        ),
    )

    assert status == 200, body
    new_rep, old_rep = _rep(asset_id, STOPPED), _rep(asset_id, ROOT)
    pointer = repo.find_locptr("t1", "source", URI)
    assert pointer["representation_id"] == new_rep
    rows = _rows(repo, asset_id)
    identity = [r for r in rows.values() if r.get("identity")]
    assert len(identity) == 1 and identity[0]["representation_id"] == new_rep
    assert rows[f"REP#{new_rep}#META"].get("provenance")
    assert "provenance" not in rows[f"REP#{old_rep}#META"]
    assert published[0].previous_playing_external_id == ROOT
    assert published[0].playing_external_id == STOPPED


def test_a_snapshot_over_the_transaction_limit_writes_nothing(repo):
    asset_id = _source(repo)
    orphans = [
        muxed(f"0000{i:04d}-0000-4000-8000-000000000000", playing=i == 0, state="stopped")
        for i in range(32)
    ]
    status, body, published = put(
        repo, asset_id, snapshot(*orphans, playing="00000000-0000-4000-8000-000000000000")
    )
    assert status == 413 and body["error"]["code"] == "SOURCE_RENDITIONS_TOO_LARGE"
    assert published == []
    assert "source_renditions" not in repo.find_meta_core("t1", asset_id)

    status, _, _ = put(
        repo, asset_id, snapshot(*orphans[:31], playing="00000000-0000-4000-8000-000000000000")
    )
    assert status == 200


# --- callers -----------------------------------------------------------------------------


def test_only_the_assets_connector_writes(repo):
    asset_id = _source(repo)
    assert put(repo, asset_id, snapshot(), ctx=viewer())[0] == 403
    assert put(repo, asset_id, snapshot(), ctx=renditions_worker("conn-other"))[0] == 403
    assert (
        put(repo, asset_id, snapshot(), ctx=renditions_worker(permissions=["assets:read"]))[0]
        == 403
    )
    assert put(repo, asset_id, snapshot(connectorId="conn-other"))[0] == 403
    assert "source_renditions" not in repo.find_meta_core("t1", asset_id)


def _tams_asset(repo) -> str:
    asset_id = _source(repo)
    repo.update_meta_core("t1", asset_id, {"connector_type": "tams"})
    return asset_id


def test_a_live_source_node_writes_for_the_assets_connector(repo):
    asset_id = _tams_asset(repo)
    status, body, _ = put(repo, asset_id, snapshot(connectorId="conn-1"), ctx=node())
    assert status == 200, body
    summary = repo.find_meta_core("t1", asset_id)["source_renditions"]
    assert summary["connector_id"] == "conn-1"


@pytest.mark.parametrize(
    ("ctx", "connector", "core"),
    [
        (lambda: node(), "conn-other", {}),  # another connector
        (lambda: node(), None, {}),  # names none
        (lambda: node(permissions=["assets:read"]), "conn-1", {}),  # no capability
        (lambda: node(), "conn-1", {"connector_type": "s3"}),  # not a TAMS connector
        (lambda: node(), "conn-1", {"connector_deleted_id": "conn-1"}),  # deleted
    ],
)
def test_a_live_source_node_is_refused_otherwise(repo, ctx, connector, core):
    asset_id = _tams_asset(repo)
    if core:
        repo.update_meta_core("t1", asset_id, core)
    body = snapshot(**({"connectorId": connector} if connector else {}))
    assert put(repo, asset_id, body, ctx=ctx())[0] == 403


def test_a_node_of_another_tenant_finds_no_asset(repo):
    asset_id = _tams_asset(repo)
    assert put(repo, asset_id, snapshot(connectorId="conn-1"), ctx=node(tenant="t2"))[0] == 404


# --- what is refused ---------------------------------------------------------------------


def _video_list():
    r = muxed()
    r["technical"]["video"] = [r["technical"]["video"]]
    return r


def _sent_component_id():
    r = muxed()
    r["technical"]["video"]["component_id"] = "comp-00000000"
    return r


def _unknown_component():
    r = muxed()
    r["technical"]["audio"][0]["component_external_id"] = "not-a-component"
    return r


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (lambda: snapshot(renditions=[]), "SOURCE_RENDITIONS_EMPTY"),
        (lambda: snapshot(complete=False), "VALIDATION_ERROR"),
        (lambda: snapshot(muxed(), muxed(STOPPED, state="stopped")), "RENDITION_PURPOSES_INVALID"),
        (lambda: snapshot(provider="hls"), "PROVIDER_FACTS_INVALID"),
        (lambda: snapshot(_video_list()), "VALIDATION_ERROR"),
        (lambda: snapshot(_sent_component_id()), "VALIDATION_ERROR"),
        (lambda: snapshot(_unknown_component()), "VALIDATION_ERROR"),
        (lambda: snapshot(endpoint="https://other.example.test/Prod"), "VALIDATION_ERROR"),
        (lambda: snapshot(endpoint="http://store.example.test/Prod"), "VALIDATION_ERROR"),
        (lambda: snapshot(store="other.example.test"), "VALIDATION_ERROR"),
        (lambda: snapshot(sourceRef="another-source"), "VALIDATION_ERROR"),
        (lambda: snapshot(playing="not-a-rendition"), "VALIDATION_ERROR"),
        (lambda: snapshot(observed=datetime.now(UTC) + timedelta(hours=1)), "VALIDATION_ERROR"),
    ],
)
def test_an_invalid_snapshot_is_refused(repo, body, code):
    asset_id = _source(repo)
    status, out, published = put(repo, asset_id, body())
    assert status == 400, out
    if code != "VALIDATION_ERROR":
        assert out["error"]["code"] == code
    assert published == []
    assert "source_renditions" not in repo.find_meta_core("t1", asset_id)


def test_a_trashed_asset_and_an_asset_without_a_source(repo):
    asset_id = _source(repo)
    repo.update_meta_core("t1", asset_id, {"status": "trashed"})
    assert put(repo, asset_id, snapshot())[0] == 404

    other = _source_free(repo)
    status, body, _ = put(repo, other, snapshot())
    assert status == 409 and body["error"]["code"] == "SOURCE_RENDITIONS_NOT_A_SOURCE"


def _source_free(repo) -> str:
    """A file asset of the same connector (no ``source_ref``)."""
    repo.put_meta_core(
        "t1",
        "file-asset",
        {
            "asset_id": "file-asset",
            "status": "active",
            "connector_id": "conn-1",
            "asset_type": "video",
        },
    )
    return "file-asset"


def test_a_derived_asset_without_its_own_source_is_refused(repo):
    source_id = _source(repo)
    repo.put_meta_core(
        "t1",
        "derived-1",
        {
            "asset_id": "derived-1",
            "status": "active",
            "connector_id": "conn-1",
            "source_ref": SRC,
            "source_asset_id": source_id,
        },
    )
    status, body, _ = put(repo, "derived-1", snapshot())
    assert status == 409 and body["error"]["code"] == "SOURCE_RENDITIONS_NOT_A_SOURCE"


# --- a second provider (AC 19) -----------------------------------------------------------


class _StubFacts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    variant: str


def test_a_second_provider_plugs_in_through_the_registry(repo):
    stub = ProviderDefinition(
        name="stub",
        schemas=(
            ProviderFactsSchema(
                "stub.variant/1",
                frozenset({FactsLevel.RENDITION, FactsLevel.COMPONENT}),
                _StubFacts,
            ),
        ),
        playback=None,
    )
    registry = build_registry((*PROVIDERS, stub))
    asset_id = _source(repo)
    rendition = {
        "externalId": "variant-720p",
        "purposes": ["source/original", "proxy/viewing"],
        "state": "growing",
        "timerange": {"start": "0"},
        "technical": {"format": "mpegts", "video": {"codec": "video/h264", "height": 720}},
        "components": [
            {
                "externalId": "variant-720p",
                "kind": "video",
                "providerFacts": {
                    "provider": "stub",
                    "schema": "stub.variant/1",
                    "data": {"variant": "v"},
                },
            }
        ],
        "providerFacts": {
            "provider": "stub",
            "schema": "stub.variant/1",
            "data": {"variant": "720p"},
        },
    }
    recent = datetime.now(UTC) - timedelta(minutes=1)
    with (
        patch("domain.provider_facts.REGISTRY", registry),
        patch("domain.technical.REGISTRY", registry),
    ):
        status, body, published = put(
            repo,
            asset_id,
            snapshot(rendition, provider="stub", playing="variant-720p", observed=recent),
        )
        assert status == 200, body
        # Its asset's descriptor names the source URL: the stub declares no playback.
        status, resolved, _ = call(
            repo,
            viewer(),
            "POST",
            f"/assets/{asset_id}/resolve",
            {"accepts": ["proxy/viewing", "source/original"]},
            path_params={"asset_id": asset_id},
        )
    assert status == 200, resolved
    assert resolved["data"]["representationId"] == _rep(asset_id, "variant-720p")
    assert resolved["data"]["playback"]["url"] == f"media/tams/{asset_id}/sources/{SRC}"
    meta = _rows(repo, asset_id)[f"REP#{_rep(asset_id, 'variant-720p')}#META"]
    assert meta["source_rendition"]["provider_facts"]["data"] == {"variant": "720p"}
    assert published[0].provider == "stub"
    assert registry.playback("stub") is None
