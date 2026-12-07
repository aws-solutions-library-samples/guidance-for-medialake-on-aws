"""Storage tiering routes on the real repository.

Every test registers an asset through ``POST /assets`` on moto, moves its Location into
the storage state under test the way the Worker's PATCH would, and drives the tier,
retrieve and storage routes. What is asserted is what a client, the connector or S3
would observe: the status code and body, the command sent to the connector, the request
row's derived state after the Worker's PATCH lands.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from api.routes import storage_tiering, update_location
from domain.models import PatchLocationRequest
from domain.placement_requests import PLACEMENT_STALL_SECONDS
from domain.restore_requests import iso_before
from domain.storage_roots import Locator, StorageRoot
from infra import tiering_executor

from shared_utilities.exceptions import MediaLakeError
from shared_utilities.time_utils import utc_iso
from tests.assets.api.routes.test_overwrite_versioning import CTX, _ids, _register
from tests.assets.api.routes.test_overwrite_versioning import repo as _repo_fixture

repo = _repo_fixture

USER = SimpleNamespace(
    tenant_id="t1",
    user_id="usr-1",
    correlation_id="corr-1",
    is_service=False,
    has_permission=lambda _permission: True,
)


def _root(**overrides) -> StorageRoot:
    base = StorageRoot(
        root_id="r-intake",
        tenant_id="t1",
        locator=Locator(provider="s3", bucket="intake", region="us-east-1"),
        config_rev=1,
        upload_permission="read_write",
        tiering={"enabled": True},
    )
    return replace(base, **overrides)


def _set_location(repo, **fields):
    """Write storage facts straight onto the asset's Location (what a Worker PATCH leaves)."""
    loc, asset_id, rep_id = _ids(repo)
    repo.update_location(
        "t1", asset_id, rep_id, loc["component_id"], loc["location_id"], {**fields}
    )
    return asset_id, rep_id


def _patch_location(repo, body: dict):
    """The Worker's PATCH, through the real route."""
    loc, asset_id, _ = _ids(repo)
    req = PatchLocationRequest.model_validate(body)
    with (
        patch.object(update_location, "_repository", repo),
        patch.object(update_location, "get_current_context", return_value=CTX),
        patch.object(update_location, "parse_request_body", return_value=req),
        patch.object(update_location, "publish_event") as published,
        patch.object(update_location, "publish_committed"),
        patch.object(update_location, "reconcile_source_deletion", return_value=None),
        patch.object(update_location.tier_commands, "request_tier_object") as resent,
    ):
        update_location.patch_location.__wrapped__(asset_id, loc["location_id"])  # type: ignore[attr-defined]
    return published, resent


def _call(repo, fn, *args, body: dict | None = None, root=None, answer=(202, {}), ctx=USER):
    roots = MagicMock()
    roots.get.return_value = _root() if root is None else root
    patches = [
        patch.object(storage_tiering, "_repository", repo),
        patch.object(storage_tiering, "_roots", roots),
        patch.object(tiering_executor, "_repository", repo),
        patch.object(tiering_executor, "_roots", roots),
        patch.object(storage_tiering, "get_current_context", return_value=ctx),
        patch.object(storage_tiering, "publish_event"),
        patch.object(tiering_executor, "publish_event"),
        patch.object(tiering_executor.tier_commands, "request_tier_object", return_value=answer),
    ]
    if body is not None:
        model = (
            storage_tiering.RetrieveRequest
            if "retrieve" in fn.__name__
            else storage_tiering.TierRequest
        )
        patches.append(
            patch.object(
                storage_tiering, "parse_request_body", return_value=model.model_validate(body)
            )
        )
    sent = None
    try:
        for p in patches:
            started = p.start()
            if p.attribute == "request_tier_object":
                sent = started
        response = fn.__wrapped__(*args)  # type: ignore[attr-defined]
    finally:
        for p in patches:
            p.stop()
    return json.loads(response.body)["data"], response.status_code, sent


def _retrieve(repo, body=None, **kw):
    _, asset_id, rep_id = _ids(repo)
    return _call(
        repo, storage_tiering.retrieve_representation, asset_id, rep_id, body=body or {}, **kw
    )


def _tier_rep(repo, body, **kw):
    _, asset_id, rep_id = _ids(repo)
    return _call(repo, storage_tiering.tier_representation, asset_id, rep_id, body=body, **kw)


def _tier_asset(repo, body, **kw):
    _, asset_id, _ = _ids(repo)
    return _call(repo, storage_tiering.tier_asset, asset_id, body=body, **kw)


def _storage(repo, **kw):
    _, asset_id, _ = _ids(repo)
    return _call(repo, storage_tiering.get_storage, asset_id, **kw)


def _raises(repo, call, *args, **kw) -> MediaLakeError:
    with pytest.raises(MediaLakeError) as info:
        call(repo, *args, **kw)
    return info.value


# ---------------------------------------------------------------------------
# GET /assets/{id}/storage
# ---------------------------------------------------------------------------


def test_storage_reads_the_derived_tier_and_readability(repo):
    _register(size=10, checksum="h", object_version_id="ov-1")
    _set_location(repo, storage_class="DEEP_ARCHIVE")

    data, status, _ = _storage(repo)

    assert status == 200
    assert data["storageTier"] == "offline"
    rep = data["representations"][0]
    assert rep["storageClass"] == "DEEP_ARCHIVE"
    assert rep["readability"] == "offline"
    assert [o["retrievalTier"] for o in rep["retrievalOptions"]] == ["Standard", "Bulk"]
    assert rep["retrievalOptions"][0]["waitMinutes"] == {"low": 60, "high": 720}
    assert data["tiering"] == {
        "enabled": True,
        "classes": {"online": "STANDARD", "nearline": "GLACIER_IR", "offline": "DEEP_ARCHIVE"},
        "writable": True,
    }


def test_a_retrieved_object_copied_onto_itself_reads_offline_again(repo):
    """S3 keeps a restored copy per OBJECT VERSION. Copying a retrieved GLACIER object
    onto itself (the usual way to change its metadata) writes a new version that is
    archived again, with no restored copy. Registration sees the same bytes and records a
    touch; found live, the Location kept the old version's ``restore_completed`` and
    expiry, so the catalog said Retrieved, the Files rail hid Retrieve, and resolve signed
    a URL whose GET failed with InvalidObjectState."""
    from tests.assets.api.routes.test_overwrite_versioning import URI
    from tests.assets.location_helpers import wire_loc

    _register(size=10, checksum="h", object_version_id="ov-1")
    _set_location(
        repo,
        storage_class="GLACIER",
        storage_status="restore_completed",
        restore_expiry="2999-01-01T00:00:00Z",
    )
    data, _, _ = _storage(repo)
    assert data["representations"][0]["readability"] == "retrieved"

    # The copy: same bytes, a new S3 object version, still GLACIER.
    _register(
        size=10,
        checksum="h",
        storageLocation=wire_loc(URI, storageClass="GLACIER", objectVersionId="ov-2"),
    )

    data, _, _ = _storage(repo)
    rep = data["representations"][0]
    loc, _, _ = _ids(repo)
    assert loc["object_version_id"] == "ov-2"
    assert rep["readability"] == "offline"
    assert rep["storageTier"] == "offline"
    assert rep["retrievalOptions"], "Retrieve must be offered again"


def test_a_redelivery_of_the_restored_version_keeps_it_retrieved(repo):
    """The reset is for a NEW object version only. An event for the version that holds
    the restored copy (a redelivery) must not throw the retrieval away."""
    from tests.assets.api.routes.test_overwrite_versioning import URI
    from tests.assets.location_helpers import wire_loc

    _register(size=10, checksum="h", object_version_id="ov-1")
    _set_location(
        repo,
        storage_class="GLACIER",
        storage_status="restore_completed",
        restore_expiry="2999-01-01T00:00:00Z",
    )

    _register(
        size=10,
        checksum="h",
        storageLocation=wire_loc(URI, storageClass="GLACIER", objectVersionId="ov-1"),
    )

    data, _, _ = _storage(repo)
    assert data["representations"][0]["readability"] == "retrieved"


def test_storage_shows_an_intelligent_tiering_archive_tier_as_offline(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="INTELLIGENT_TIERING", access_tier="ARCHIVE_ACCESS")

    data, _, _ = _storage(repo)

    rep = data["representations"][0]
    assert (rep["storageTier"], rep["readability"], rep["accessTier"]) == (
        "offline",
        "offline",
        "ARCHIVE_ACCESS",
    )
    # S3 takes no Days for an Intelligent-Tiering archive restore.
    assert all(o["takesDays"] is False for o in rep["retrievalOptions"])


# ---------------------------------------------------------------------------
# POST …/retrieve
# ---------------------------------------------------------------------------


def test_retrieve_queues_a_restore_and_answers_the_request(repo):
    _register(size=10, checksum="h", object_version_id="ov-1")
    asset_id, rep_id = _set_location(repo, storage_class="GLACIER")

    data, status, sent = _retrieve(repo, {"retrievalTier": "Bulk", "days": 3})

    assert status == 202
    assert data["status"] == "requested" and data["duplicate"] is False
    assert data["retrievalTier"] == "Bulk" and data["days"] == 3
    assert data["estimatedWaitMinutes"] == {"low": 300, "high": 720}
    command = sent.call_args.kwargs["body"]
    assert command["command"] == "restore_archived"
    assert command["key"] == "shared/default/uploads/cut.edl"
    assert command["objectVersionId"] == "ov-1"
    assert command["retrievalTier"] == "Bulk" and command["days"] == 3
    assert command["requestId"] == data["requestId"]
    assert sent.call_args.kwargs["connector_id"] == "r-intake"
    row = repo.get_placement_request("t1", asset_id, rep_id)
    assert row["kind"] == "retrieve" and row["status"] == "requested"
    assert row["requested_by"] == "usr-1"


def test_retrieve_defaults_to_standard_for_seven_days(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="DEEP_ARCHIVE")

    data, _, sent = _retrieve(repo, {})

    assert (data["retrievalTier"], data["days"]) == ("Standard", 7)
    assert sent.call_args.kwargs["body"]["days"] == 7


def test_a_second_retrieve_is_answered_from_the_first(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="DEEP_ARCHIVE")

    first, _, sent1 = _retrieve(repo, {})
    second, status, sent2 = _retrieve(repo, {"retrievalTier": "Bulk"})

    assert status == 202 and second["duplicate"] is True
    assert second["requestId"] == first["requestId"]
    sent1.assert_called_once()
    sent2.assert_not_called()


def test_retrieve_of_readable_bytes_sends_nothing(repo):
    _register(size=10, checksum="h")
    for cls in ("STANDARD", "GLACIER_IR"):
        _set_location(repo, storage_class=cls)
        data, status, sent = _retrieve(repo, {})
        assert status == 200 and data["status"] == "already_readable", cls
        sent.assert_not_called()


def test_retrieve_is_allowed_on_a_read_only_connector(repo):
    """A retrieval writes no bytes: RestoreObject makes a temporary copy S3 owns."""
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="GLACIER")

    _, status, sent = _retrieve(repo, {}, root=_root(upload_permission="read_only"))

    assert status == 202
    sent.assert_called_once()


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"retrievalTier": "Expedited"}, "INVALID_RETRIEVAL_TIER"),  # not on DEEP_ARCHIVE
        ({"retrievalTier": "fast"}, "INVALID_RETRIEVAL_TIER"),
        ({"days": 31}, "INVALID_RETRIEVAL_DAYS"),
    ],
)
def test_retrieve_rejects_bad_choices(repo, body, code):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="DEEP_ARCHIVE")

    exc = _raises(repo, _retrieve, body)

    assert (exc.status_code, exc.error_code) == (400, code)


def test_retrieve_rejects_days_on_an_intelligent_tiering_archive(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="INTELLIGENT_TIERING", access_tier="DEEP_ARCHIVE_ACCESS")

    exc = _raises(repo, _retrieve, {"days": 7})
    assert exc.error_code == "INVALID_RETRIEVAL_DAYS"

    data, _, sent = _retrieve(repo, {})
    assert data["days"] is None
    assert (
        "days" not in sent.call_args.kwargs["body"] or sent.call_args.kwargs["body"]["days"] is None
    )


def test_retrieve_is_refused_on_a_managed_root(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="GLACIER", root_id="managed:derived")

    exc = _raises(repo, _retrieve, {})

    assert (exc.status_code, exc.error_code) == (422, "MANAGED_ROOT_NOT_TIERABLE")


def test_retrieve_is_refused_on_a_purging_asset(repo):
    _register(size=10, checksum="h")
    asset_id, _ = _set_location(repo, storage_class="GLACIER")
    repo.update_meta_core("t1", asset_id, {"status": "purging"})

    exc = _raises(repo, _retrieve, {})

    assert (exc.status_code, exc.error_code) == (409, "INVALID_STATE")


def test_a_refused_connector_call_releases_the_slot(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="GLACIER")

    exc = _raises(
        repo,
        _retrieve,
        {},
        answer=(422, {"error": {"code": "CONNECTOR_NOT_PROVISIONED", "message": "no queue"}}),
    )

    assert (exc.status_code, exc.error_code) == (422, "CONNECTOR_NOT_PROVISIONED")
    row = repo.get_placement_request("t1", asset_id, rep_id)
    assert row["status"] == "failed" and row["error"] == "CONNECTOR_NOT_PROVISIONED"
    # The slot is free again: the next attempt sends.
    _, status, sent = _retrieve(repo, {})
    assert status == 202
    sent.assert_called_once()


def test_the_workers_restore_completed_patch_completes_the_retrieval(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="DEEP_ARCHIVE")
    data, _, _ = _retrieve(repo, {})

    published, _ = _patch_location(
        repo,
        {
            "change": "storage-status",
            "status": "restore_completed",
            "restoreExpiry": "2999-01-01T00:00:00Z",
        },
    )

    names = [type(c.args[0]).__name__ for c in published.call_args_list]
    assert "ArchiveRetrievalCompleted" in names
    completed = next(
        c.args[0]
        for c in published.call_args_list
        if type(c.args[0]).__name__ == "ArchiveRetrievalCompleted"
    )
    assert completed.request_id == data["requestId"]
    assert completed.restore_expiry == "2999-01-01T00:00:00Z"
    storage, _, _ = _storage(repo)
    rep = storage["representations"][0]
    assert rep["readability"] == "retrieved"
    assert rep["request"]["status"] == "completed"
    # Off the open index: the sweep has nothing to re-check.
    assert repo.list_open_placement_requests() == []


def test_an_expired_restore_puts_the_representation_offline_again(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="DEEP_ARCHIVE")
    _retrieve(repo, {})
    _patch_location(repo, {"change": "storage-status", "status": "restore_completed"})

    published, _ = _patch_location(repo, {"change": "storage-status", "status": "restore_expired"})

    assert "ArchiveRetrievalExpired" in [type(c.args[0]).__name__ for c in published.call_args_list]
    storage, _, _ = _storage(repo)
    rep = storage["representations"][0]
    assert rep["readability"] == "offline"
    assert rep["request"]["status"] == "expired"
    # The slot is free: a new retrieval sends.
    _, status, sent = _retrieve(repo, {})
    assert status == 202
    sent.assert_called_once()


# ---------------------------------------------------------------------------
# POST …/tier
# ---------------------------------------------------------------------------


def test_tier_colder_tags_through_the_connector_and_derives_completion(repo):
    _register(size=10, checksum="h", object_version_id="ov-1")
    asset_id, rep_id = _set_location(repo, storage_class="STANDARD")

    data, status, sent = _tier_rep(repo, {"tier": "offline"})

    assert status == 202
    (item,) = data["items"]
    assert item["outcome"] == "queued"
    assert item["targetStorageClass"] == "DEEP_ARCHIVE" and item["direction"] == "colder"
    assert [w["code"] for w in item["warnings"]] == ["MINIMUM_STORAGE_DURATION"]
    command = sent.call_args.kwargs["body"]
    assert command["command"] == "set_tier" and command["storageClass"] == "DEEP_ARCHIVE"
    assert data["summary"]["queued"] == 1

    # The Worker's set_tier PATCH records the tag; the lifecycle landing completes it.
    _patch_location(
        repo, {"change": "storage-class", "storageClass": "STANDARD", "tierTag": "DEEP_ARCHIVE"}
    )
    storage, _, _ = _storage(repo)
    assert storage["representations"][0]["locations"][0]["tierTag"] == "DEEP_ARCHIVE"
    assert storage["representations"][0]["request"]["status"] == "requested"

    published, _ = _patch_location(
        repo, {"change": "storage-class", "storageClass": "DEEP_ARCHIVE"}
    )
    names = [type(c.args[0]).__name__ for c in published.call_args_list]
    assert "StorageTierChanged" in names
    storage, _, _ = _storage(repo)
    rep = storage["representations"][0]
    assert rep["storageTier"] == "offline"
    assert rep["request"]["status"] == "completed"
    assert rep["locations"][0]["tierTag"] is None
    assert repo.list_open_placement_requests() == []


def test_tier_accepts_an_exact_class_behind_the_mapping(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="STANDARD")

    data, _, sent = _tier_rep(repo, {"storageClass": "standard_ia"})

    assert data["items"][0]["targetStorageClass"] == "STANDARD_IA"
    assert data["items"][0]["targetTier"] == "nearline"
    assert sent.call_args.kwargs["body"]["storageClass"] == "STANDARD_IA"


def test_tier_uses_the_connectors_mapping(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="STANDARD")

    data, _, _ = _tier_rep(
        repo,
        {"tier": "offline"},
        root=_root(tiering={"enabled": True, "classes": {"offline": "GLACIER"}}),
    )

    assert data["items"][0]["targetStorageClass"] == "GLACIER"


def test_dry_run_decides_everything_and_sends_nothing(repo):
    """The size a registration records lives on the Component row, never on the
    Location; the small-object warning must read it from there. (An earlier version
    of this test planted ``size_bytes`` on the Location, which is how the warning
    shipped reading the wrong row and never fired on a deployment.)"""
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="STANDARD")
    assert all("size_bytes" not in loc for loc in repo.list_locations("t1", asset_id))
    assert repo.get_components("t1", asset_id, rep_id)[0]["size_bytes"] == 10

    data, status, sent = _tier_rep(repo, {"storageClass": "STANDARD_IA", "dryRun": True})

    assert status == 200 and data["dryRun"] is True
    (item,) = data["items"]
    assert item["outcome"] == "queued"
    assert sorted(w["code"] for w in item["warnings"]) == [
        "MINIMUM_STORAGE_DURATION",
        "SMALL_OBJECT",
    ]
    sent.assert_not_called()
    assert repo.get_placement_request("t1", asset_id, rep_id) is None


def test_already_in_class_is_an_outcome_not_a_command(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="GLACIER_IR")

    data, status, sent = _tier_rep(repo, {"tier": "nearline"})

    assert status == 202
    assert data["items"][0]["outcome"] == "already_in_class"
    sent.assert_not_called()


def test_colder_is_refused_when_the_connector_has_not_opted_in(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="STANDARD")

    data, _, sent = _tier_rep(repo, {"tier": "offline"}, root=_root(tiering={}))

    item = data["items"][0]
    assert (item["outcome"], item["reason"]) == ("refused", "TIERING_NOT_ENABLED")
    sent.assert_not_called()


def test_warmer_needs_no_opt_in_and_copies(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="DEEP_ARCHIVE")

    data, _, sent = _tier_rep(repo, {"tier": "online"}, root=_root(tiering={}))

    item = data["items"][0]
    assert (item["outcome"], item["direction"]) == ("queued", "warmer")
    assert sent.call_args.kwargs["body"]["command"] == "copy_class"


def test_a_warmer_placement_is_copied_once_its_restore_completes(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="DEEP_ARCHIVE")
    data, _, _ = _tier_rep(repo, {"tier": "online"})

    _, resent = _patch_location(repo, {"change": "storage-status", "status": "restore_completed"})

    body = resent.call_args.kwargs["body"]
    assert body["command"] == "copy_class" and body["storageClass"] == "STANDARD"
    assert body["requestId"] == data["items"][0]["request"]["requestId"]


@pytest.mark.parametrize(
    ("root", "reason"),
    [
        (_root(upload_permission="read_only"), "CONNECTOR_READ_ONLY"),
        (None, "ROOT_NOT_FOUND"),
    ],
)
def test_tier_refusals_name_their_reason(repo, root, reason):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="STANDARD")
    roots = MagicMock()
    roots.get.return_value = root
    _, asset_id, rep_id = _ids(repo)
    with (
        patch.object(storage_tiering, "_repository", repo),
        patch.object(storage_tiering, "_roots", roots),
        patch.object(tiering_executor, "_repository", repo),
        patch.object(tiering_executor, "_roots", roots),
        patch.object(storage_tiering, "get_current_context", return_value=USER),
        patch.object(storage_tiering, "publish_event"),
        patch.object(tiering_executor, "publish_event"),
        patch.object(
            storage_tiering,
            "parse_request_body",
            return_value=storage_tiering.TierRequest.model_validate({"tier": "offline"}),
        ),
    ):
        response = storage_tiering.tier_representation.__wrapped__(asset_id, rep_id)  # type: ignore[attr-defined]
    item = json.loads(response.body)["data"]["items"][0]
    assert (item["outcome"], item["reason"]) == ("refused", reason)


def test_tier_is_refused_on_a_managed_root(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="STANDARD", root_id="managed:derived")

    data, _, _ = _tier_rep(repo, {"tier": "offline"})

    assert data["items"][0]["reason"] == "MANAGED_ROOT_NOT_TIERABLE"


def test_a_different_change_in_flight_is_a_conflict(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="GLACIER")
    _retrieve(repo, {})

    data, _, sent = _tier_rep(repo, {"tier": "online"})

    item = data["items"][0]
    assert (item["outcome"], item["reason"]) == ("refused", "TIER_CHANGE_CONFLICT")
    sent.assert_not_called()


def test_the_same_change_in_flight_is_answered_from_it(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="STANDARD")
    first, _, sent1 = _tier_rep(repo, {"tier": "offline"})

    second, _, sent2 = _tier_rep(repo, {"tier": "offline"})

    assert second["items"][0]["outcome"] == "queued"
    assert second["items"][0]["request"]["requestId"] == first["items"][0]["request"]["requestId"]
    sent2.assert_not_called()


def test_a_stalled_request_frees_the_slot(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="STANDARD")
    _tier_rep(repo, {"tier": "offline"})
    row = repo.get_placement_request("t1", asset_id, rep_id)
    repo.settle_placement_request(
        "t1",
        asset_id,
        rep_id,
        request_id=row["request_id"],
        updates={"requested_at": iso_before(utc_iso(), PLACEMENT_STALL_SECONDS + 60)},
    )

    storage, _, _ = _storage(repo)
    assert storage["representations"][0]["request"]["status"] == "stalled"

    data, _, sent = _tier_rep(repo, {"tier": "nearline"})
    assert data["items"][0]["outcome"] == "queued"
    sent.assert_called_once()


def test_tier_rejects_both_or_neither_selector(repo):
    _register(size=10, checksum="h")
    with pytest.raises(ValueError):
        storage_tiering.TierRequest.model_validate({"tier": "offline", "storageClass": "GLACIER"})
    with pytest.raises(ValueError):
        storage_tiering.TierRequest.model_validate({})


def test_tier_rejects_an_unknown_class(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="STANDARD")

    exc = _raises(repo, _tier_rep, {"storageClass": "REDUCED_REDUNDANCY"})

    assert (exc.status_code, exc.error_code) == (400, "INVALID_STORAGE_CLASS")


def test_asset_level_moves_sources_only_unless_asked(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="STANDARD")
    # A derived proxy beside the source.
    repo.update_representation("t1", asset_id, rep_id, {"purposes": ["source/original"]})
    proxy = {
        **repo.get_representation("t1", asset_id, rep_id),
        "representation_id": "rep-proxy",
        "purposes": ["proxy/viewing"],
    }
    repo._table.put_item(
        Item={
            **{k: v for k, v in proxy.items() if k not in ("PK", "SK")},
            "PK": f"TENANT#t1#ASSET#{asset_id}",
            "SK": "REP#rep-proxy#META",
        }
    )

    sources, _, _ = _tier_asset(repo, {"tier": "offline", "dryRun": True})
    everything, _, _ = _tier_asset(
        repo, {"tier": "offline", "dryRun": True, "includeDerived": True}
    )

    assert [i["representationId"] for i in sources["items"]] == [rep_id]
    assert {i["representationId"] for i in everything["items"]} == {rep_id, "rep-proxy"}


def test_a_proxy_location_sorted_first_does_not_decide_the_sources_root(repo):
    """Found live: the asset's first Location in catalog order was a proxy in
    ``managed:derived`` (no tiering block), and the whole asset was decided against that
    root, so the source on an opted-in connector was refused ``TIERING_NOT_ENABLED``
    and ``nearline`` resolved against the platform defaults instead of the connector's
    mapping. Each representation must be decided on its own root, and the tier name
    must resolve against the source's."""
    _register(size=10, checksum="h")
    loc, asset_id, rep_id = _ids(repo)
    repo.update_representation("t1", asset_id, rep_id, {"purposes": ["source/original"]})
    _set_location(repo, storage_class="STANDARD", root_id="r-intake")
    # A proxy whose rep id and location sort BEFORE the source's rows.
    proxy_rep = "rep-0000proxy"
    proxy = {
        **repo.get_representation("t1", asset_id, rep_id),
        "representation_id": proxy_rep,
        "purposes": ["proxy/viewing"],
    }
    repo._table.put_item(
        Item={
            **{k: v for k, v in proxy.items() if k not in ("PK", "SK")},
            "PK": f"TENANT#t1#ASSET#{asset_id}",
            "SK": f"REP#{proxy_rep}#META",
        }
    )
    proxy_loc = {
        **loc,
        "representation_id": proxy_rep,
        "location_id": "loc-0000proxy",
        "root_id": "managed:derived",
        "uri": "s3://derived/tenant/t1/proxy.mp4",
        "storage_class": "STANDARD",
        "SK": loc["SK"].replace(rep_id, proxy_rep).replace(loc["location_id"], "loc-0000proxy"),
    }
    repo._table.put_item(Item=proxy_loc)
    current = [
        r for r in repo.list_locations("t1", asset_id) if r.get("storage_status") != "superseded"
    ]
    assert current[0]["root_id"] == "managed:derived", "the fixture must put the proxy first"

    connector_root = _root(tiering={"enabled": True, "classes": {"nearline": "STANDARD_IA"}})
    derived_root = _root(root_id="managed:derived", tiering=None)
    roots = MagicMock()
    roots.get.side_effect = lambda _t, rid: (
        derived_root if rid == "managed:derived" else connector_root
    )
    with (
        patch.object(storage_tiering, "_repository", repo),
        patch.object(storage_tiering, "_roots", roots),
        patch.object(tiering_executor, "_repository", repo),
        patch.object(tiering_executor, "_roots", roots),
        patch.object(storage_tiering, "get_current_context", return_value=USER),
        patch.object(storage_tiering, "publish_event"),
        patch.object(tiering_executor, "publish_event"),
        patch.object(tiering_executor.tier_commands, "request_tier_object", return_value=(202, {})),
        patch.object(
            storage_tiering,
            "parse_request_body",
            return_value=storage_tiering.TierRequest.model_validate(
                {"tier": "nearline", "dryRun": True}
            ),
        ),
    ):
        response = storage_tiering.tier_asset.__wrapped__(asset_id)  # type: ignore[attr-defined]
    data = json.loads(response.body)["data"]

    # Only the source is selected; it is decided on ITS root (opted in) and the tier
    # name resolved against the connector's mapping, not the derived root's defaults.
    assert [i["representationId"] for i in data["items"]] == [rep_id]
    assert data["items"][0]["outcome"] == "queued", data["items"][0]
    assert data["targetStorageClass"] == "STANDARD_IA"


def test_a_trashed_asset_may_still_be_tiered(repo):
    _register(size=10, checksum="h")
    asset_id, _ = _set_location(repo, storage_class="STANDARD")
    repo.update_meta_core("t1", asset_id, {"status": "trashed"})

    data, status, _ = _tier_rep(repo, {"tier": "offline"})

    assert status == 202 and data["items"][0]["outcome"] == "queued"


# ---------------------------------------------------------------------------
# GET /assets/retrievals (the /me card)
# ---------------------------------------------------------------------------

OTHER_USER = SimpleNamespace(**{**USER.__dict__, "user_id": "usr-2"})
SERVICE = SimpleNamespace(**{**USER.__dict__, "user_id": "svc-pipeline", "is_service": True})


def _mine(repo, query=None, ctx=USER):
    app = storage_tiering.app
    had = "current_event" in app.__dict__
    before = app.__dict__.get("current_event")
    app.current_event = SimpleNamespace(query_string_parameters=query or {})
    try:
        return _call(repo, storage_tiering.list_my_retrievals, ctx=ctx)
    finally:
        if had:
            app.current_event = before
        else:
            del app.__dict__["current_event"]


def test_my_retrievals_list_the_one_i_asked_for_with_its_wait(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="GLACIER")
    asked, _, _ = _retrieve(repo, {"retrievalTier": "Bulk", "days": 3})

    data, status, _ = _mine(repo)

    assert status == 200 and data["nextCursor"] is None
    [item] = data["items"]
    assert (item["assetId"], item["representationId"]) == (asset_id, rep_id)
    assert item["readability"] == "offline"
    assert item["request"]["status"] == "requested"
    assert item["request"]["requestId"] == asked["requestId"]
    assert item["request"]["retrievalTier"] == "Bulk" and item["request"]["days"] == 3
    # Bulk from Glacier Flexible Retrieval: up to 12 hours after the request.
    requested_at = item["request"]["requestedAt"]
    assert item["estimatedReadyBy"] == iso_before(requested_at, -720 * 60)


def test_my_retrievals_show_a_completed_retrieval_with_its_expiry(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="DEEP_ARCHIVE")
    _retrieve(repo, {})
    _patch_location(
        repo,
        {
            "change": "storage-status",
            "status": "restore_completed",
            "restoreExpiry": "2999-01-01T00:00:00Z",
        },
    )

    data, _, _ = _mine(repo)

    [item] = data["items"]
    assert item["readability"] == "retrieved"
    assert item["restoreExpiry"] == "2999-01-01T00:00:00Z"
    assert item["request"]["status"] == "completed"


def test_my_retrievals_are_mine_only(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="GLACIER")
    _retrieve(repo, {})

    data, _, _ = _mine(repo, ctx=OTHER_USER)

    assert data["items"] == []


def test_a_second_user_asking_for_the_same_retrieval_sees_it_too(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="GLACIER")
    first, _, _ = _retrieve(repo, {})
    _retrieve(repo, {}, ctx=OTHER_USER)

    data, _, _ = _mine(repo, ctx=OTHER_USER)

    [item] = data["items"]
    assert item["request"]["requestId"] == first["requestId"]


def test_a_service_retrieval_writes_no_pointer(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="GLACIER")
    _retrieve(repo, {}, ctx=SERVICE)

    rows, _ = repo.list_user_retrievals("t1", "svc-pipeline")

    assert rows == []


def test_a_pointer_to_a_replaced_request_is_left_out(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="GLACIER")
    _retrieve(repo, {})
    repo.put_user_retrieval(
        "t1",
        "usr-1",
        asset_id=asset_id,
        rep_id=rep_id,
        request_id="tr-older",
        requested_at="2000-01-01T00:00:00Z",
        purge_at=1,
    )

    data, _, _ = _mine(repo)

    live = repo.get_placement_request("t1", asset_id, rep_id)["request_id"]
    assert [i["request"]["requestId"] for i in data["items"]] == [live]


def test_my_retrievals_page_newest_first(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="GLACIER")
    _retrieve(repo, {})
    request_id = repo.get_placement_request("t1", asset_id, rep_id)["request_id"]
    # An older pointer to the same live request (a re-ask under an earlier timestamp).
    repo.put_user_retrieval(
        "t1",
        "usr-1",
        asset_id=asset_id,
        rep_id=rep_id,
        request_id=request_id,
        requested_at="2000-01-01T00:00:00Z",
        purge_at=1,
    )

    first, _, _ = _mine(repo, {"limit": "1"})
    second, _, _ = _mine(repo, {"limit": "1", "cursor": first["nextCursor"]})

    assert len(first["items"]) == 1 and first["nextCursor"]
    assert len(second["items"]) == 1
    assert first["items"][0]["request"]["requestedAt"] > "2000"


def test_the_pointer_expires_once_the_retrieval_cannot_be_readable(repo):
    _register(size=10, checksum="h")
    _set_location(repo, storage_class="GLACIER")
    _retrieve(repo, {"days": 3})

    [row], _ = repo.list_user_retrievals("t1", "usr-1")

    started = int(datetime.fromisoformat(row["requested_at"].replace("Z", "+00:00")).timestamp())
    assert row["purge_at"] == started + PLACEMENT_STALL_SECONDS + 3 * 86400 + 86400
