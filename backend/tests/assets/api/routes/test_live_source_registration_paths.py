# ruff: noqa: F811 — the moto harness fixtures are imported from test_live_source_assets
"""Registration paths around source renditions.

Over a moto table through the real Lambda handler:

* a re-registration and an adoption after the identity location moved onto a rendition;
* ``derivedFrom.originRendition`` recorded on the ``DERIVED_FROM`` edge and the core,
  once, at mint;
* a live-source node minting a derived asset, attaching its own store Source (one
  ``derived_source`` rendition, only ``AssetSourceRenditionsChanged``), writing its
  renditions and its timeline — and refused for any other connector or a source asset;
* a repeated attach after the asset's renditions were written stays a no-op;
* ``connector_type`` stamped from the caller and copied onto a derived asset;
* every other writer refused on a rendition (one test per route).
"""

from __future__ import annotations

from datetime import timedelta

from domain.source_renditions import rendition_representation_id

from shared_utilities.request_context import RequestContext
from tests.assets.api.routes.test_derived_assets_and_windows import derived_body, gns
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
from tests.assets.api.routes.test_manage_source_renditions import (
    ROOT,
    STOPPED,
    T0,
    muxed,
    node,
    put,
    renditions_worker,
    snapshot,
)

DERIVED_REF = "5a1d0000-0000-5000-8000-000000000003"
DERIVED_FLOW = "5a1d0000-0000-5000-8000-000000000004"
DERIVED_URI = f"source://store.example.test/{DERIVED_REF}"


def typed_worker(connector_id="conn-1", connector_type="tams") -> RequestContext:
    ctx = worker(connector_id)
    ctx.raw_claims = {"callerConnectorId": connector_id, "callerConnectorType": connector_type}
    return ctx


def _source(repo, ctx=None) -> str:
    _, body, _ = register(repo, ctx=ctx or typed_worker())
    return body["data"]["assetId"]


def _snapshotted(repo) -> str:
    asset_id = _source(repo)
    status, body, _ = put(
        repo, asset_id, snapshot(muxed(), muxed(STOPPED, playing=False, state="stopped"))
    )
    assert status == 200, body
    return asset_id


def own_source(**extra) -> dict:
    return {
        "connectorId": "conn-1",
        "storageLocation": {
            "provider": "source",
            "uri": DERIVED_URI,
            "locator": {"sourceRef": DERIVED_REF, "endpoint": ENDPOINT, "flowId": DERIVED_FLOW},
        },
        **extra,
    }


def mint(repo, source_id, ctx=None, *, origin=ROOT, attach=False, connector="conn-1"):
    body = derived_body(source_id, gns(1), gns(3))
    if origin is not None:
        body["derivedFrom"]["originRendition"] = {"externalId": origin}
    if attach:
        body.update(own_source())
    body["connectorId"] = connector
    return call(repo, ctx or node(), "POST", "/assets", body)


# --- re-registration and adoption on the moved identity ----------------------------------


def test_registering_again_after_the_move_is_the_same_asset_and_refreshes_the_locator(repo):
    asset_id = _snapshotted(repo)
    status, body, _ = register(repo, ctx=typed_worker(), flow=STOPPED)
    assert status == 200 and body["data"]["assetId"] == asset_id
    moved = repo.find_by_location("t1", "source", URI)
    assert moved["identity"] is True and moved["locator"]["flowId"] == STOPPED
    assert body["data"]["representationId"] == rendition_representation_id("t1", asset_id, ROOT)


def test_an_adopter_takes_the_moved_identity_and_rewrites_the_renditions(repo):
    asset_id = _snapshotted(repo)
    repo.update_meta_core("t1", asset_id, {"connector_deleted_id": "conn-1"})

    status, body, published = register(repo, ctx=typed_worker("conn-2", "tams"), connector="conn-2")

    assert status == 200 and body["data"]["assetId"] == asset_id
    core = repo.find_meta_core("t1", asset_id)
    assert core["connector_id"] == "conn-2" and core["connector_type"] == "tams"
    assert repo.find_by_location("t1", "source", URI)["connector_id"] == "conn-2"
    # The deleted connector can no longer write the renditions; the adopter can, and
    # its snapshot rewrites every row's connector_id.
    later = snapshot(
        muxed(),
        muxed(STOPPED, playing=False, state="stopped"),
        observed=T0 + timedelta(minutes=1),
    )
    assert put(repo, asset_id, later)[0] == 403
    status, body, _ = put(repo, asset_id, later, ctx=renditions_worker("conn-2"))
    assert status == 200 and body["data"]["changed"] is True
    rows = repo.list_rep_rows("t1", asset_id)
    assert {r["connector_id"] for r in rows if r.get("connector_id")} == {"conn-2"}


# --- connector type -------------------------------------------------------------------------


def test_registration_stamps_the_callers_connector_type_and_a_derived_asset_copies_it(repo):
    source_id = _source(repo)
    assert repo.find_meta_core("t1", source_id)["connector_type"] == "tams"

    status, body, _ = mint(repo, source_id)

    assert status == 201, body
    assert repo.find_meta_core("t1", body["data"]["assetId"])["connector_type"] == "tams"


def test_a_role_without_the_tag_stamps_no_type(repo):
    source_id = _source(repo, ctx=worker())
    assert "connector_type" not in repo.find_meta_core("t1", source_id)


# --- the origin rendition ---------------------------------------------------------------------


def test_the_origin_rendition_is_recorded_on_the_edge_and_the_core(repo):
    source_id = _snapshotted(repo)

    status, body, published = mint(repo, source_id)

    assert status == 201, body
    derived_id = body["data"]["assetId"]
    origin = {
        "external_id": ROOT,
        "representation_id": rendition_representation_id("t1", source_id, ROOT),
        "label": "tams1",
    }
    assert repo.find_meta_core("t1", derived_id)["derivation"]["origin_rendition"] == origin
    (edge,) = repo.list_relationships("t1", derived_id)
    assert edge["metadata"]["origin_rendition"] == origin
    added = next(e for e in published if type(e).__name__ == "AssetRelationshipAdded")
    assert added.metadata["origin_rendition"] == origin

    # A replayed mint is a no_op and does not rewrite it.
    status, body, _ = mint(repo, source_id, origin=STOPPED)
    assert status == 200 and body["data"]["decision"] == "no_op"
    assert repo.find_meta_core("t1", derived_id)["derivation"]["origin_rendition"] == origin


def test_an_origin_rendition_before_the_first_snapshot_names_the_rendition_to_come(repo):
    source_id = _source(repo)
    status, body, _ = mint(repo, source_id)
    assert status == 201
    core = repo.find_meta_core("t1", body["data"]["assetId"])
    assert core["derivation"]["origin_rendition"] == {
        "external_id": ROOT,
        "representation_id": rendition_representation_id("t1", source_id, ROOT),
    }


def test_an_invalid_origin_rendition_is_refused(repo):
    source_id = _source(repo)
    assert mint(repo, source_id, origin="bad\x01id")[0] == 400


# --- a live-source node's derived asset -----------------------------------------------------------


def test_a_node_mints_attaches_and_writes_the_derived_assets_rendition(repo):
    source_id = _snapshotted(repo)

    status, body, published = mint(repo, source_id, attach=True)

    assert status == 201, body
    derived_id = body["data"]["assetId"]
    assert body["data"]["sourceLocationAttached"] is True
    rep_id = rendition_representation_id("t1", derived_id, DERIVED_FLOW)
    rep = repo.get_representation("t1", derived_id, rep_id)
    assert rep["produced_by"]["kind"] == "derived_source"
    attach_events = [e for e in published if type(e).__name__ == "AssetSourceRenditionsChanged"]
    assert len(attach_events) == 1
    assert not [
        e
        for e in published
        if type(e).__name__ in ("RepresentationRegistered", "ComponentLocationAdded")
    ]

    # The node then describes the Source it created; nothing is retired.
    derived_snapshot = {
        **snapshot(
            {
                **muxed(DERIVED_FLOW, state="stopped"),
                "timerange": {"start": gns(1), "end": gns(3)},
            },
            playing=DERIVED_FLOW,
            connectorId="conn-1",
        ),
        "sourceRef": DERIVED_REF,
        "refreshIntervalSeconds": 86400,
    }
    status, body, published = put(repo, derived_id, derived_snapshot, ctx=node())
    assert status == 200, body
    assert body["data"]["updated"] == [rep_id] and published[0].retired_representation_id is None
    rep = repo.get_representation("t1", derived_id, rep_id)
    assert rep["produced_by"] == {"kind": "derived_source", "connector_id": "conn-1"}
    assert rep["provenance"], "the attach's stamp stays on the identity rendition"

    # A repeated attach (a retry after a timeout) meets the rendition location first
    # and is still a no-op.
    status, body, published = mint(repo, source_id, attach=True)
    assert status == 200, body
    assert body["data"]["sourceLocationAttached"] is False
    assert published == []


def test_a_node_for_another_connector_is_refused(repo):
    source_id = _snapshotted(repo)
    status, _, _ = mint(repo, source_id, attach=True, connector="conn-other")
    assert status == 403
    assert repo.find_locptr("t1", "source", DERIVED_URI) is None


def test_a_node_never_registers_a_source_asset(repo):
    status, body, _ = call(
        repo,
        node(),
        "POST",
        "/assets",
        {
            "source": "connector",
            "connectorId": "conn-1",
            "storageLocation": {
                "provider": "source",
                "uri": URI,
                "locator": {"sourceRef": SRC, "endpoint": ENDPOINT, "flowId": ROOT},
            },
            "classification": {"mediaType": "video"},
        },
    )
    assert status == 403, body


def test_an_attach_needs_the_derived_sources_flow(repo):
    source_id = _snapshotted(repo)
    body = derived_body(source_id, gns(1), gns(3))
    body.update(own_source())
    del body["storageLocation"]["locator"]["flowId"]
    assert call(repo, node(), "POST", "/assets", body)[0] == 400


def test_a_node_writes_the_media_timeline_for_the_assets_connector_only(repo):
    asset_id = _source(repo)
    obs = {"start": "1000", "head": "2000"}
    status, body, _ = call(
        repo,
        node(),
        "PUT",
        f"/assets/{asset_id}/media-timeline",
        {**obs, "connectorId": "conn-1"},
        path_params={"asset_id": asset_id},
    )
    assert status == 200, body
    for connector in ("conn-other", None):
        payload = {**obs, **({"connectorId": connector} if connector else {})}
        status, _, _ = call(
            repo,
            node(),
            "PUT",
            f"/assets/{asset_id}/media-timeline",
            payload,
            path_params={"asset_id": asset_id},
        )
        assert status == 403


# --- other writers refused -------------------------------------------------


def _rendition_ids(repo, asset_id):
    rep_id = rendition_representation_id("t1", asset_id, ROOT)
    rows = repo.list_rep_rows("t1", asset_id)
    comp = next(
        r for r in rows if r["entity_type"] == "component" and r["representation_id"] == rep_id
    )
    loc = next(r for r in rows if r.get("rendition_external_id") == ROOT)
    identity = next(r for r in rows if r.get("identity"))
    return rep_id, comp["component_id"], loc["location_id"], identity["location_id"]


def _editor():
    return RequestContext(
        tenant_id="t1", user_id="u1", correlation_id="c1", permissions=["assets:*"]
    )


def test_registering_a_rendition_by_hand_is_refused(repo):
    asset_id = _snapshotted(repo)
    path = f"/assets/{asset_id}/representations"
    for body in (
        {"purposes": ["proxy/web"], "representationId": "rep-rend-0123456789abcdef0123"},
        {"purposes": ["proxy/web"], "producedBy": {"kind": "source_observation"}},
        {"purposes": ["proxy/web"], "producedBy": {"kind": "derived_source"}},
        {"purposes": ["proxy/web"], "sourceRendition": {"externalId": ROOT}},
    ):
        status, out, _ = call(
            repo, _editor(), "POST", path, body, path_params={"asset_id": asset_id}
        )
        assert status in (400, 422), (body, out)


def test_reclassifying_a_rendition_is_refused(repo):
    asset_id = _snapshotted(repo)
    rep_id, _, _, _ = _rendition_ids(repo, asset_id)
    status, body, _ = call(
        repo,
        _editor(),
        "PATCH",
        f"/assets/{asset_id}/representations/{rep_id}",
        {"addPurposes": ["proxy/web"]},
        path_params={"asset_id": asset_id, "rep_id": rep_id},
    )
    assert status == 409 and body["error"]["code"] == "SOURCE_RENDITION_READ_ONLY"


def test_adding_or_removing_a_renditions_component_is_refused(repo):
    asset_id = _snapshotted(repo)
    rep_id, comp_id, _, _ = _rendition_ids(repo, asset_id)
    status, body, _ = call(
        repo,
        _editor(),
        "POST",
        f"/assets/{asset_id}/representations/{rep_id}/components",
        {"kind": "audio", "role": "audio.extra", "locations": []},
        path_params={"asset_id": asset_id, "rep_id": rep_id},
    )
    assert status == 409 and body["error"]["code"] == "SOURCE_RENDITION_READ_ONLY"
    status, body, _ = call(
        repo,
        _editor(),
        "DELETE",
        f"/assets/{asset_id}/representations/{rep_id}/components/{comp_id}",
        path_params={"asset_id": asset_id, "rep_id": rep_id, "component_id": comp_id},
    )
    assert status == 409 and body["error"]["code"] == "SOURCE_RENDITION_READ_ONLY"


def test_restoring_a_rendition_version_is_refused(repo):
    asset_id = _snapshotted(repo)
    rep_id, _, _, _ = _rendition_ids(repo, asset_id)
    status, body, _ = call(
        repo,
        _editor(),
        "POST",
        f"/assets/{asset_id}/representations/{rep_id}/versions/ver-1/restore",
        path_params={"asset_id": asset_id, "rep_id": rep_id, "version_id": "ver-1"},
    )
    assert status == 409 and body["error"]["code"] == "SOURCE_RENDITION_READ_ONLY"


def test_patching_a_rendition_location_is_refused_and_the_identity_stays_patchable(repo):
    asset_id = _snapshotted(repo)
    _, _, loc_id, identity_id = _rendition_ids(repo, asset_id)
    change = {"change": "storage-status", "status": "available"}
    status, body, _ = call(
        repo,
        _editor(),
        "PATCH",
        f"/assets/{asset_id}/locations/{loc_id}",
        change,
        path_params={"asset_id": asset_id, "location_id": loc_id},
    )
    assert status == 409 and body["error"]["code"] == "SOURCE_RENDITION_READ_ONLY"
    status, body, _ = call(
        repo,
        _editor(),
        "PATCH",
        f"/assets/{asset_id}/locations/{identity_id}",
        change,
        path_params={"asset_id": asset_id, "location_id": identity_id},
    )
    assert status == 200, body


def test_an_attach_declaring_a_rendition_producer_is_refused(repo):
    source_id = _snapshotted(repo)
    body = derived_body(source_id, gns(1), gns(3))
    body.update(own_source(producedBy={"kind": "derived_source"}))
    assert call(repo, worker(), "POST", "/assets", body)[0] == 400
