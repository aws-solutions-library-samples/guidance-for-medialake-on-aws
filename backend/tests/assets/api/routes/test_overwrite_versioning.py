"""An overwritten object becomes exactly one new version — through the real route.

Observed live: an EDL registered without a hash (no native checksum was readable) and then
overwritten with 530 bytes still recorded 651 bytes and no version after every re-ingest —
there was nothing to compare against, so every registration was a ``no_op``. Fixing that
alone was not enough: after a ``new_version`` the Component and the Location kept the
replaced bytes' hash and size, and those are what the next registration of the uri is
compared against, so each further re-ingest of the same new bytes minted another version.

Every step below goes through ``POST /assets`` with the real repository on moto.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import pytest
from api.routes import create_asset
from domain.link_service import LinkNotAllowed, LinkRefused, link_as_version
from domain.register_request import RegisterAssetRequest
from domain.versions import (
    VersionNotRestorableError,
    labelled,
    restore_target,
    summary_view,
    version_listing,
)
from moto import mock_aws

from shared_utilities.exceptions import ConflictError, MediaLakeError
from tests.assets.location_helpers import wire_loc

TABLE = "test-assets-table"
URI = "s3://intake/shared/default/uploads/cut.edl"
CTX = SimpleNamespace(
    tenant_id="t1",
    user_id="connector-worker",
    correlation_id="corr-1",
    is_service=True,
    has_permission=lambda _permission: True,
)


def _create_table():
    boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName=TABLE,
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


@pytest.fixture
def repo():
    with mock_aws():
        _create_table()
        import infra.repositories as repo_module

        repo_module._dynamodb = None
        repository = repo_module.AssetRepository(TABLE)
        with (
            patch.object(create_asset, "_repository", repository),
            patch.object(create_asset, "publish_event"),
            patch.object(create_asset, "get_current_context", return_value=CTX),
        ):
            yield repository


def _ts(n: int) -> str:
    """The storage time of the n-th write: orders versions deterministically."""
    return f"2026-01-01T00:{n // 60:02d}:{n % 60:02d}Z"


def _register(
    *,
    size: int,
    checksum: str | None = None,
    object_version_id: str | None = None,
    sequencer: str | None = None,
    e_tag: str | None = None,
    native: list[dict] | None = None,
    at: int | None = None,
    **body_extra,
) -> dict:
    """Register ``URI`` through the route; ``at`` is the storage time of the write."""
    body = {
        "source": "connector",
        "storageLocation": wire_loc(
            URI,
            storageClass="STANDARD",
            **({"objectVersionId": object_version_id} if object_version_id else {}),
        ),
        "classification": {"mediaType": "document", "format": "edl"},
        "connectorId": "conn-1",
        "size": size,
        **body_extra,
    }
    if checksum:
        body["checksum"] = {"algorithm": "CRC64NVME", "value": checksum}
    if sequencer:
        body["sequencer"] = sequencer
    if e_tag:
        body["eTag"] = e_tag
    if native:
        body["nativeChecksums"] = native
    if at is not None:
        body["objectModifiedAt"] = _ts(at)
    req = RegisterAssetRequest.model_validate(body)
    with patch.object(create_asset, "parse_request_body", return_value=req):
        response = create_asset.register_asset.__wrapped__()  # type: ignore[attr-defined]
    return json.loads(response.body)["data"]


def _ids(repo):
    location = repo.find_by_location("t1", "s3", URI)
    return location, location["PK"].split("#ASSET#", 1)[1], location["representation_id"]


def _versions(repo) -> list[dict]:
    """Every version of the representation at ``URI``, the current one included, in
    storage order with its ``label``."""
    _, asset_id, rep_id = _ids(repo)
    return labelled(repo.list_representation_versions("t1", asset_id, rep_id))


def _current_version_id(repo) -> str:
    _, asset_id, rep_id = _ids(repo)
    return repo.get_representation("t1", asset_id, rep_id)["current_version_id"]


def _object_version(row: dict) -> str | None:
    """The object version a version row captured."""
    return next(
        (
            loc["object_version_id"]
            for loc in row.get("component_locations") or []
            if loc.get("object_version_id")
        ),
        None,
    )


def _state(repo) -> dict:
    location, asset_id, rep_id = _ids(repo)
    component = repo.get_component("t1", asset_id, rep_id, location["component_id"])
    return {
        "location_hash": location.get("content_hash"),
        "pointer_hash": repo.find_locptr("t1", "s3", URI).get("content_hash"),
        "component_hash": component.get("content_hash"),
        "component_size": component.get("size_bytes"),
        "versions": len(repo.list_representation_versions("t1", asset_id, rep_id)),
    }


def _summary_matches_listing(repo, asset_id: str | None = None, rep_id: str | None = None) -> dict:
    """The stored version summary is valid and says what the version list says."""
    if asset_id is None:
        _, asset_id, rep_id = _ids(repo)
    meta = repo.get_representation("t1", asset_id, rep_id)
    view = summary_view(meta)
    assert view is not None, meta
    listing = version_listing(meta, repo.list_representation_versions("t1", asset_id, rep_id), [])
    assert view == {
        "current_label": listing["current_detail"].get("label"),
        "version_count": len(listing["versions"]),
    }
    return view


def test_a_hashless_object_overwritten_with_other_bytes_is_one_new_version(repo):
    assert _register(size=651, at=1)["decision"] == "new_asset"

    first = _register(size=530, checksum="hash-new", at=2)
    assert first["decision"] == "new_version"
    v1, v2 = _versions(repo)
    assert (v1["label"], v2["label"]) == ("v1", "v2")
    assert (first["previousVersionId"], first["versionId"]) == (v1["version_id"], v2["version_id"])
    assert _current_version_id(repo) == first["versionId"]

    # The same bytes again — a sync re-relay, a duplicate S3 event — add no version
    # ("touched": only the last-seen fields move).
    again = _register(size=530, checksum="hash-new", at=2)
    assert again["decision"] == "touched"
    assert "hashAttached" not in again

    state = _state(repo)
    assert state == {
        "location_hash": "hash-new",
        "pointer_hash": "hash-new",
        "component_hash": "hash-new",
        "component_size": 530,
        "versions": 2,  # the replaced bytes' row and the current one
    }


def test_a_hash_for_the_registered_bytes_is_attached_once(repo):
    """The deferred checksum of the object as registered: same size, no version."""
    _register(size=651, at=1)

    attached = _register(size=651, checksum="hash-original", at=1)
    assert attached["decision"] == "no_op"
    assert attached["hashAttached"] is True

    plain = _register(size=651, checksum="hash-original", at=1)
    assert plain["decision"] == "touched"
    assert "hashAttached" not in plain

    state = _state(repo)
    assert state["location_hash"] == state["pointer_hash"] == state["component_hash"]
    assert state["versions"] == 1  # only the current version's row
    hits = repo.find_components_by_hash("t1", "CRC64NVME", "hash-original")
    assert len(hits) == 1


def test_after_the_attach_an_overwrite_is_a_new_version(repo):
    _register(size=651, at=1)
    _register(size=651, checksum="hash-original", at=1)

    assert _register(size=530, checksum="hash-new", at=2)["decision"] == "new_version"
    assert _register(size=530, checksum="hash-new", at=2)["decision"] == "touched"
    assert _state(repo)["versions"] == 2


def test_a_hashed_object_versions_once_per_change(repo):
    """The hashed path had the same repeat: the Location kept the first hash."""
    _register(size=651, checksum="hash-1", at=1)

    assert _register(size=530, checksum="hash-2", at=2)["decision"] == "new_version"
    assert _register(size=530, checksum="hash-2", at=2)["decision"] == "touched"
    assert _register(size=700, checksum="hash-3", at=3)["decision"] == "new_version"
    assert _register(size=700, checksum="hash-3", at=3)["decision"] == "touched"

    state = _state(repo)
    assert state["versions"] == 3
    assert state["location_hash"] == "hash-3"
    # by-checksum dedup finds the component under its current bytes only.
    assert repo.find_components_by_hash("t1", "CRC64NVME", "hash-1") == []
    assert len(repo.find_components_by_hash("t1", "CRC64NVME", "hash-3")) == 1


def test_a_hashless_reingest_stays_a_plain_no_op(repo):
    _register(size=651, at=1)
    again = _register(size=651, at=1)
    assert again["decision"] == "no_op"
    assert "hashAttached" not in again
    assert _state(repo)["location_hash"] is None


# ---------------------------------------------------------------------------
# Versioned buckets, through the
# real repository
# ---------------------------------------------------------------------------


def test_each_new_s3_version_with_new_bytes_is_a_restorable_version(repo):
    new = _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    assert new["decision"] == "new_asset"
    assert _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="02", at=2)[
        "decision"
    ] == ("new_version")
    location, _, _ = _ids(repo)
    assert location["object_version_id"] == "ov-2"
    assert location["known_object_version_ids"] == ["ov-1", "ov-2"]
    assert location["last_sequencer"] == "02"

    v1, v2 = _versions(repo)
    assert v1["version_id"] == new["versionId"]
    assert v1["restorable"] is True
    assert (_object_version(v1), _object_version(v2)) == ("ov-1", "ov-2")
    assert _current_version_id(repo) == v2["version_id"]
    assert _summary_matches_listing(repo) == {"current_label": "v2", "version_count": 2}


def test_a_redelivered_s3_version_is_a_no_op(repo):
    _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="02", at=2)
    redelivered = _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="02", at=2)
    assert redelivered["decision"] == "no_op"
    assert (
        _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)[
            "decision"
        ]
        == "no_op"
    )
    assert len(_versions(repo)) == 2


def test_same_bytes_as_a_new_s3_version_is_touched_and_moves_the_location(repo):
    _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    before = _current_version_id(repo)
    touched = _register(size=1, checksum="h-1", object_version_id="ov-2", sequencer="02", at=2)
    assert touched["decision"] == "touched"
    location, asset_id, rep_id = _ids(repo)
    assert location["object_version_id"] == "ov-2"
    assert location["last_seen_at"]
    rep = repo.get_representation("t1", asset_id, rep_id)
    assert rep["last_seen_object_version_id"] == "ov-2"
    # No new version: the current one is still the only row.
    assert rep["current_version_id"] == before
    assert len(_versions(repo)) == 1


def test_an_event_older_than_the_applied_one_is_recorded_before_the_current_version(repo):
    first = _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="0A", at=1)
    newest = _register(size=3, checksum="h-3", object_version_id="ov-3", sequencer="0C", at=3)

    late = _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="0B", at=2)

    assert (late["decision"], late["recorded"]) == ("late_version", True)
    location, _, _ = _ids(repo)
    assert location["object_version_id"] == "ov-3"
    # The late version sits between the two, by storage order; the current one is
    # still the newest.
    rows = _versions(repo)
    assert [_object_version(r) for r in rows] == ["ov-1", "ov-2", "ov-3"]
    assert [r["version_id"] for r in rows] == [
        first["versionId"],
        late["versionId"],
        newest["versionId"],
    ]
    assert _current_version_id(repo) == newest["versionId"]
    assert rows[1]["late"] is True
    # The late row moved the current version from v2 to v3.
    assert _summary_matches_listing(repo) == {"current_label": "v3", "version_count": 3}

    # Its redelivery is recognised, not recorded twice.
    again = _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="0B", at=2)
    assert again["decision"] == "no_op"
    assert len(_versions(repo)) == 3


def test_a_late_event_with_the_bytes_of_a_recorded_version_adds_no_row(repo):
    _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="0A", at=1)
    _register(size=3, checksum="h-3", object_version_id="ov-3", sequencer="0C", at=3)
    recorded = _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="0B", at=2)
    assert recorded["recorded"] is True

    # Another object version with the bytes of the one just recorded.
    same = _register(size=2, checksum="h-2", object_version_id="ov-4", sequencer="00B", at=2)

    assert (same["decision"], same["recorded"]) == ("late_version", False)
    assert same["versionId"] == recorded["versionId"]
    assert len(_versions(repo)) == 3


def test_a_late_event_with_the_bytes_of_the_first_version_adds_no_row(repo):
    _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="0A", at=1)
    _register(size=3, checksum="h-3", object_version_id="ov-3", sequencer="0C", at=3)

    late = _register(size=1, checksum="h-1", object_version_id="ov-2", sequencer="0B", at=2)

    assert (late["decision"], late["recorded"]) == ("late_version", False)
    assert len(_versions(repo)) == 2


def test_an_unversioned_overwrite_keeps_history_that_cannot_be_restored(repo):
    _register(size=1, checksum="h-1", at=1)
    assert _register(size=2, checksum="h-2", at=2)["decision"] == "new_version"
    v1, v2 = _versions(repo)
    assert v1["restorable"] is False
    assert v2["restorable"] is True
    _, asset_id, rep_id = _ids(repo)
    with pytest.raises(VersionNotRestorableError, match="cannot be restored"):
        restore_target(
            repo, tenant_id="t1", asset_id=asset_id, rep_id=rep_id, version_id=v1["version_id"]
        )


def _call_restore(repo, asset_id: str, rep_id: str, version_id: str, *, answer=(202, {})):
    from api.routes import manage_versions

    with (
        patch.object(manage_versions, "_repository", repo),
        patch.object(manage_versions, "get_current_context", return_value=CTX),
        patch.object(manage_versions, "_request_restore_copy", return_value=answer) as request,
    ):
        response = manage_versions.restore_version.__wrapped__(  # type: ignore[attr-defined]
            asset_id, rep_id, version_id
        )
    return response, request


def test_restoring_version_1_asks_the_connector_to_copy_its_object_version_back(repo):
    _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="02", at=2)
    v1, v2 = _versions(repo)
    location, asset_id, rep_id = _ids(repo)

    response, request = _call_restore(repo, asset_id, rep_id, v1["version_id"])

    assert response.status_code == 202
    data = json.loads(response.body)["data"]
    assert (data["connectorId"], data["objectVersionId"]) == ("r-intake", "ov-1")
    assert data["versionId"] == v1["version_id"]
    request.assert_called_once()
    assert request.call_args.kwargs["object_version_id"] == "ov-1"
    assert request.call_args.kwargs["key"] == location["key"]
    # Restore writes nothing in the catalog: the copy's storage event does.
    after = repo.find_by_location("t1", "s3", URI)
    assert (after["object_version_id"], after["content_hash"]) == ("ov-2", "h-2")
    assert _current_version_id(repo) == v2["version_id"]
    assert len(_versions(repo)) == 2


def test_the_restore_copy_arriving_is_a_new_version_restored_from_the_old_one(repo):
    _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="02", at=2)
    _register(size=3, checksum="h-3", object_version_id="ov-3", sequencer="03", at=3)
    _, v2, _ = _versions(repo)

    # The copy is a new object version holding version 2's bytes.
    copy = _register(size=2, checksum="h-2", object_version_id="ov-4", sequencer="04", at=4)

    assert copy["decision"] == "new_version"
    assert copy["restoredFrom"] == v2["version_id"]
    rows = _versions(repo)
    assert len(rows) == 4
    assert rows[3]["version_id"] == copy["versionId"]
    assert rows[3]["restored_from"] == v2["version_id"]
    assert _summary_matches_listing(repo) == {"current_label": "v4", "version_count": 4}
    # An ordinary new version names no source.
    plain = _register(size=5, checksum="h-5", object_version_id="ov-5", sequencer="05", at=5)
    assert "restoredFrom" not in plain


def test_the_copy_of_the_first_version_is_restored_from_it(repo):
    _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="02", at=2)
    v1, _ = _versions(repo)

    copy = _register(size=1, checksum="h-1", object_version_id="ov-3", sequencer="03", at=3)

    assert copy["decision"] == "new_version"
    assert copy["restoredFrom"] == v1["version_id"]


def test_restore_refuses_a_version_whose_bytes_are_gone(repo):
    _register(size=1, checksum="h-1", at=1)
    _register(size=2, checksum="h-2", at=2)
    v1, _ = _versions(repo)
    _, asset_id, rep_id = _ids(repo)

    with pytest.raises(ConflictError):
        _call_restore(repo, asset_id, rep_id, v1["version_id"])


def _remove_version(repo, object_version_id: str):
    from api.routes import update_location
    from domain.models import PatchLocationRequest

    location, asset_id, _ = _ids(repo)
    body = PatchLocationRequest.model_validate(
        {"change": "version-removed", "objectVersionId": object_version_id}
    )
    with (
        patch.object(update_location, "_repository", repo),
        patch.object(update_location, "get_current_context", return_value=CTX),
        patch.object(update_location, "parse_request_body", return_value=body),
        patch.object(update_location, "publish_event") as published,
    ):
        response = update_location.patch_location.__wrapped__(  # type: ignore[attr-defined]
            asset_id, location["location_id"]
        )
    return json.loads(response.body)["data"], published


def test_a_noncurrent_object_version_removed_is_marked_not_restorable(repo):
    _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="02", at=2)
    v1, _ = _versions(repo)

    data, published = _remove_version(repo, "ov-1")

    assert data["markedVersions"] == [v1["version_id"]]
    assert data["currentRemoved"] is False
    v1_after = _versions(repo)[0]
    assert v1_after["restorable"] is False and v1_after["removed_at"]
    # A removed object version keeps its row, so no label moves.
    assert _summary_matches_listing(repo) == {"current_label": "v2", "version_count": 2}
    assert repo.find_by_location("t1", "s3", URI)["object_version_id"] == "ov-2"
    (event,) = [c.args[0] for c in published.call_args_list]
    assert type(event).__name__ == "RepresentationVersionPruned"
    assert (event.versions, event.reason, event.object_version_id) == (
        [v1["version_id"]],
        "object_removed",
        "ov-1",
    )


def test_removing_the_current_object_version_marks_it_and_restores_nothing(repo):
    _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="02", at=2)
    _, v2 = _versions(repo)

    data, _published = _remove_version(repo, "ov-2")

    assert data["markedVersions"] == [v2["version_id"]]
    assert data["currentRemoved"] is True
    # The catalog does not guess what storage serves now: the next storage event for
    # the key registers it. The live rows and the current version are untouched.
    location = repo.find_by_location("t1", "s3", URI)
    assert (location["object_version_id"], location["content_hash"]) == ("ov-2", "h-2")
    assert _current_version_id(repo) == v2["version_id"]
    assert _versions(repo)[1]["restorable"] is False
    assert _versions(repo)[0]["restorable"] is True
    assert _summary_matches_listing(repo) == {"current_label": "v2", "version_count": 2}


def test_a_hashless_new_s3_version_takes_its_deferred_checksum(repo):
    """The checksum compute re-registers the SAME version with its hash: attached."""
    _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    assert _register(size=2, object_version_id="ov-2", sequencer="02", at=2)["decision"] == (
        "new_version"
    )
    state = _state(repo)
    assert (state["location_hash"], state["component_hash"], state["pointer_hash"]) == (
        None,
        None,
        None,
    )
    attached = _register(size=2, checksum="h-2", object_version_id="ov-2", sequencer="02", at=2)
    assert (attached["decision"], attached["hashAttached"]) == ("no_op", True)
    assert _state(repo)["component_hash"] == "h-2"
    assert repo.find_components_by_hash("t1", "CRC64NVME", "h-1") == []


def _register_with_retention(n: int, max_versions: int, **extra) -> dict:
    return _register(
        size=n,
        checksum=f"h-{n}",
        object_version_id=f"ov-{n}",
        sequencer=f"{n:02d}",
        at=n,
        versionRetention={"maxVersions": max_versions, "source": "connector"},
        **extra,
    )


def _put_derived_representation(repo, asset_id: str, source_rep_id: str, rep_id: str) -> None:
    """A derived representation of ``source_rep_id`` (its META row is enough)."""
    from infra import keys

    repo._table.put_item(
        Item={
            "PK": keys.asset_pk("t1", asset_id),
            "SK": keys.sk_representation(rep_id),
            "entity_type": "representation",
            "tenant_id": "t1",
            "representation_id": rep_id,
            "purposes": ["viewing/proxy"],
            "derived_from": {"representation_id": source_rep_id},
        }
    )


def test_retention_keeps_the_newest_versions_by_order_including_the_current(repo):
    for n in range(1, 6):
        body = _register(
            size=n, checksum=f"h-{n}", object_version_id=f"ov-{n}", sequencer=f"0{n}", at=n
        )
    assert body["decision"] == "new_version"
    assert [_object_version(v) for v in _versions(repo)] == [f"ov-{n}" for n in range(1, 6)]

    _, asset_id, rep_id = _ids(repo)
    _put_derived_representation(repo, asset_id, rep_id, "rep-proxy")
    for v in _versions(repo):
        repo.put_derivative_slot(
            "t1",
            asset_id,
            "rep-proxy",
            {"source_version_id": v["version_id"], "rendered_at": _ts(10)},
        )

    with patch.object(create_asset, "publish_event") as published:
        sixth = _register_with_retention(6, 3)

    # 3 kept: the current version and the two newest before it.
    rows = _versions(repo)
    assert [_object_version(v) for v in rows] == ["ov-4", "ov-5", "ov-6"]
    assert [v["label"] for v in rows] == ["v1", "v2", "v3"]
    assert _current_version_id(repo) == sixth["versionId"] == rows[-1]["version_id"]
    # Pruning moved every label down: the current version is v3 of 3, not v6.
    assert _summary_matches_listing(repo) == {"current_label": "v3", "version_count": 3}
    rep = repo.get_representation("t1", asset_id, rep_id)
    # The applied policy is recorded, so the version list can say what it keeps.
    assert rep["version_retention"] == {"max_versions": 3, "source": "connector"}

    # The derivative's slots follow their source versions.
    kept = {v["version_id"] for v in rows}
    slots = repo.list_derivative_slots("t1", asset_id, "rep-proxy")
    assert {s["source_version_id"] for s in slots} == kept - {sixth["versionId"]}
    events = [c.args[0] for c in published.call_args_list]
    pruned = {
        e.representation_id: (e.reason, len(e.versions))
        for e in events
        if type(e).__name__ == "RepresentationVersionPruned"
    }
    assert pruned == {rep_id: ("retention", 3), "rep-proxy": ("source_pruned", 3)}


def test_retention_never_drops_the_current_version_when_it_is_not_the_newest(repo):
    """A late older version never becomes current, and retention counts it by order."""
    _register_with_retention(1, 2)
    _register_with_retention(3, 2)
    late = _register_with_retention(2, 2)

    assert late["decision"] == "late_version"
    # Kept: the current ov-3 and the newest other, ov-2; ov-1 was pruned.
    assert [_object_version(v) for v in _versions(repo)] == ["ov-2", "ov-3"]
    assert _versions(repo)[-1]["version_id"] == _current_version_id(repo)
    assert _summary_matches_listing(repo) == {"current_label": "v2", "version_count": 2}


def test_the_deploy_default_is_ten(repo, monkeypatch):
    monkeypatch.delenv("ASSET_VERSIONS_DEFAULT_MAX", raising=False)
    for n in range(1, 13):
        _register(
            size=n, checksum=f"h-{n}", object_version_id=f"ov-{n}", sequencer=f"{n:02d}", at=n
        )
    assert len(_versions(repo)) == 10
    _, asset_id, rep_id = _ids(repo)
    assert repo.get_representation("t1", asset_id, rep_id)["version_retention"] == {
        "max_versions": 10,
        "source": "deploy_default",
    }


def test_retention_zero_keeps_everything(repo, monkeypatch):
    monkeypatch.setenv("ASSET_VERSIONS_DEFAULT_MAX", "0")
    for n in range(1, 13):
        _register(
            size=n, checksum=f"h-{n}", object_version_id=f"ov-{n}", sequencer=f"{n:02d}", at=n
        )
    assert len(_versions(repo)) == 12


def test_a_first_registration_with_history_slots_older_versions_behind_it(repo):
    data = _register(
        size=3,
        checksum="h-3",
        object_version_id="ov-3",
        at=3,
        history=[
            {"objectVersionId": "ov-1", "size": 1, "lastModified": _ts(1)},
            {"objectVersionId": "ov-2", "size": 2, "lastModified": _ts(2)},
        ],
    )
    assert (data["decision"], data["historyVersions"]) == ("new_asset", 2)

    location, asset_id, rep_id = _ids(repo)
    rows = _versions(repo)
    assert [(r["label"], _object_version(r)) for r in rows] == [
        ("v1", "ov-1"),
        ("v2", "ov-2"),
        ("v3", "ov-3"),
    ]
    # The registered version is the current one; the imported ones are behind it.
    assert data["versionId"] == rows[2]["version_id"] == _current_version_id(repo)
    assert _summary_matches_listing(repo) == {"current_label": "v3", "version_count": 3}
    assert (rows[1]["size_bytes"], rows[1]["imported"]) == (2, True)
    assert location["known_object_version_ids"] == ["ov-1", "ov-2", "ov-3"]
    # An event for an imported version is recognised, not a new version.
    assert _register(size=1, checksum="h-1", object_version_id="ov-1", at=1)["decision"] == "no_op"


def test_a_first_registration_stores_v1_of_1_with_the_mint(repo):
    _register(size=1, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    _, asset_id, rep_id = _ids(repo)
    assert repo.get_representation("t1", asset_id, rep_id)["versions_rev"] == 1
    assert _summary_matches_listing(repo) == {"current_label": "v1", "version_count": 1}


def test_history_found_for_a_known_asset_moves_the_current_label(repo):
    _register(size=3, checksum="h-3", object_version_id="ov-3", at=3)
    assert _summary_matches_listing(repo) == {"current_label": "v1", "version_count": 1}

    again = _register(
        size=3,
        checksum="h-3",
        object_version_id="ov-3",
        at=3,
        history=[
            {"objectVersionId": "ov-1", "size": 1, "lastModified": _ts(1)},
            {"objectVersionId": "ov-2", "size": 2, "lastModified": _ts(2)},
        ],
    )

    assert again["decision"] in {"no_op", "touched"}
    assert [_object_version(r) for r in _versions(repo)] == ["ov-1", "ov-2", "ov-3"]
    assert _summary_matches_listing(repo) == {"current_label": "v3", "version_count": 3}


def test_a_link_copies_derived_representations_with_their_own_summary(repo):
    target = _register_at(URI, checksum="t-1")
    standalone = _register_at(OTHER, checksum="o-1", size=7, at=2)
    _put_derived_representation(
        repo, standalone["assetId"], standalone["representationId"], "rep-proxy"
    )
    for n in (1, 2):
        repo.put_representation_version(
            "t1",
            standalone["assetId"],
            "rep-proxy",
            {"version_id": f"pv-{n}", "order_key": f"{_ts(n)}#", "purposes": ["viewing/proxy"]},
        )
    repo.update_representation(
        "t1", standalone["assetId"], "rep-proxy", {"current_version_id": "pv-2"}
    )

    link_as_version(
        repo,
        tenant_id="t1",
        source_asset_id=standalone["assetId"],
        target_asset_id=target["assetId"],
        target_rep_id=target["representationId"],
        user_id="u",
    )

    assert _summary_matches_listing(repo, target["assetId"], "rep-proxy") == {
        "current_label": "v2",
        "version_count": 2,
    }
    assert _summary_matches_listing(repo, target["assetId"], target["representationId"]) == {
        "current_label": "v2",
        "version_count": 2,
    }


# ---------------------------------------------------------------------------
# Link-as-version
# ---------------------------------------------------------------------------

OTHER = "s3://intake/shared/default/uploads/cut-v2.edl"
OUTSIDE = "s3://elsewhere/shared/default/uploads/cut-v3.edl"


def _register_at(
    uri: str,
    *,
    checksum: str,
    version_of: dict | None = None,
    size: int = 5,
    at: int = 1,
) -> dict:
    body = {
        "source": "connector",
        "storageLocation": wire_loc(uri, storageClass="STANDARD", objectVersionId=f"{checksum}-ov"),
        "classification": {"mediaType": "document", "format": "edl"},
        "connectorId": "conn-1",
        "size": size,
        "checksum": {"algorithm": "CRC64NVME", "value": checksum},
        "objectModifiedAt": _ts(at),
    }
    if version_of:
        body["versionOf"] = version_of
    req = RegisterAssetRequest.model_validate(body)
    with patch.object(create_asset, "parse_request_body", return_value=req):
        response = create_asset.register_asset.__wrapped__()  # type: ignore[attr-defined]
    return json.loads(response.body)["data"]


def _annotation(target: dict) -> dict:
    return {
        "assetId": target["assetId"],
        "representationId": target["representationId"],
        "carrier": "annotation",
    }


def test_a_link_after_registration_merges_and_deletes_the_standalone_asset(repo):
    target = _register_at(URI, checksum="t-1")
    standalone = _register_at(OTHER, checksum="o-1", size=7, at=2)
    assert standalone["assetId"] != target["assetId"]

    # The annotation arrives later; the connector re-registers with the link.
    out = _register_at(OTHER, checksum="o-1", size=7, at=2, version_of=_annotation(target))

    assert (out["decision"], out["mergedAssetId"]) == ("link_as_version", standalone["assetId"])
    assert out["previousVersionId"] == target["versionId"]
    assert repo.find_meta_core("t1", standalone["assetId"]) is None
    hit = repo.find_by_location("t1", "s3", OTHER)
    assert hit["PK"].endswith(target["assetId"])
    rows = repo.get_representation_subtree("t1", target["assetId"], target["representationId"])
    current = [
        r
        for r in rows
        if r.get("entity_type") == "location" and r.get("storage_status") == "available"
    ]
    assert [r["uri"] for r in current] == [OTHER]
    component = next(r for r in rows if r.get("entity_type") == "component")
    assert (component["content_hash"], component["size_bytes"]) == ("o-1", 7)
    rep = repo.get_representation("t1", target["assetId"], target["representationId"])
    assert rep["current_version_id"] == out["versionId"]
    # The first version still names the target's original bytes.
    first, second = labelled(
        repo.list_representation_versions("t1", target["assetId"], target["representationId"])
    )
    assert first["version_id"] == target["versionId"]
    assert first["component_locations"][0]["uri"] == URI
    assert second["version_id"] == out["versionId"]
    assert _summary_matches_listing(repo, target["assetId"], target["representationId"]) == {
        "current_label": "v2",
        "version_count": 2,
    }
    # A later event for the merged object resolves to the target.
    again = _register_at(OTHER, checksum="o-1", size=7, at=2, version_of=_annotation(target))
    assert again["decision"] in {"no_op", "touched"}


def test_an_annotation_on_a_new_object_makes_it_the_next_version_of_the_target(repo):
    target = _register_at(URI, checksum="t-1")

    out = _register_at(OTHER, checksum="o-1", size=7, at=2, version_of=_annotation(target))

    assert out["decision"] == "version_of"
    assert (out["assetId"], out["previousVersionId"]) == (target["assetId"], target["versionId"])
    rep = repo.get_representation("t1", target["assetId"], target["representationId"])
    assert rep["current_version_id"] == out["versionId"]
    assert (
        len(repo.list_representation_versions("t1", target["assetId"], rep["representation_id"]))
        == 2
    )
    # The object is registered to the target, not to an asset of its own.
    assert repo.find_by_location("t1", "s3", OTHER)["PK"].endswith(target["assetId"])


def test_an_annotation_naming_an_asset_in_another_root_is_refused(repo):
    target = _register_at(URI, checksum="t-1")

    with pytest.raises(MediaLakeError) as exc:
        _register_at(OUTSIDE, checksum="x-1", at=2, version_of=_annotation(target))

    assert exc.value.status_code == 422
    assert exc.value.error_code == "LINK_OUTSIDE_ROOT"
    assert repo.find_by_location("t1", "s3", OUTSIDE) is None


def test_a_declared_version_of_intent_links_the_object_even_across_roots(repo):
    target = _register_at(URI, checksum="t-1")
    repo.put_provenance_declaration(
        "t1",
        OUTSIDE,
        stamp={},
        declared_by="u",
        ttl_seconds=600,
        intent={
            "intent": "version_of",
            "assetId": target["assetId"],
            "representationId": target["representationId"],
        },
    )

    out = _register_at(OUTSIDE, checksum="x-1", at=2)

    assert out["decision"] == "version_of"
    assert (out["assetId"], out["previousVersionId"]) == (target["assetId"], target["versionId"])


def test_the_version_of_tag_is_no_longer_read(repo):
    target = _register_at(URI, checksum="t-1")
    body = {
        "source": "connector",
        "storageLocation": wire_loc(OTHER, storageClass="STANDARD", objectVersionId="o-1-ov"),
        "classification": {"mediaType": "document", "format": "edl"},
        "connectorId": "conn-1",
        "size": 5,
        "checksum": {"algorithm": "CRC64NVME", "value": "o-1"},
        "objectTags": {"medialake-version-of": f"{target['assetId']}/{target['representationId']}"},
    }
    req = RegisterAssetRequest.model_validate(body)
    with patch.object(create_asset, "parse_request_body", return_value=req):
        response = create_asset.register_asset.__wrapped__()  # type: ignore[attr-defined]
    data = json.loads(response.body)["data"]

    assert data["decision"] == "new_asset"
    assert data["assetId"] != target["assetId"]


def test_linking_an_asset_to_itself_is_refused(repo):
    target = _register_at(URI, checksum="t-1")
    with pytest.raises(LinkRefused):
        link_as_version(
            repo,
            tenant_id="t1",
            source_asset_id=target["assetId"],
            target_asset_id=target["assetId"],
            target_rep_id=target["representationId"],
            user_id="u",
        )


def test_the_link_route_needs_delete_authority_and_merges(repo):
    from api.routes import link_as_version as route

    from shared_utilities.exceptions import ForbiddenError

    target = _register_at(URI, checksum="t-1")
    standalone = _register_at(OTHER, checksum="o-1", at=2)
    body = route.LinkAsVersionRequest.model_validate(
        {"targetAssetId": target["assetId"], "representationId": target["representationId"]}
    )
    no_delete = SimpleNamespace(
        tenant_id="t1", user_id="u", has_permission=lambda p: p != "assets:delete"
    )
    with (
        patch.object(route, "_repository", repo),
        patch.object(route, "parse_request_body", return_value=body),
        patch.object(route, "publish_event") as published,
    ):
        with patch.object(route, "get_current_context", return_value=no_delete):
            with pytest.raises(ForbiddenError):
                route.link_asset_as_version.__wrapped__(standalone["assetId"])  # type: ignore[attr-defined]
        with patch.object(route, "get_current_context", return_value=CTX):
            response = route.link_asset_as_version.__wrapped__(standalone["assetId"])  # type: ignore[attr-defined]
    data = json.loads(response.body)["data"]
    rep = repo.get_representation("t1", target["assetId"], target["representationId"])
    assert data["versionId"] == rep["current_version_id"]
    assert (data["previousVersionId"], data["mergedAssetId"]) == (
        target["versionId"],
        standalone["assetId"],
    )
    types = [type(c.args[0]).__name__ for c in published.call_args_list]
    assert types == ["RepresentationSuperseded", "AssetPermanentlyDeleted"]
    superseded = published.call_args_list[0].args[0]
    assert (superseded.version_id, superseded.previous_version_id) == (
        data["versionId"],
        target["versionId"],
    )
    assert repo.find_meta_core("t1", standalone["assetId"]) is None
    assert _summary_matches_listing(repo, target["assetId"], target["representationId"]) == {
        "current_label": "v2",
        "version_count": 2,
    }


def test_the_link_route_defaults_to_the_targets_source_representation(repo):
    """The UI names only the target asset; the route picks its one source representation."""
    from api.routes import link_as_version as route

    target = _register_at(URI, checksum="t-2")
    standalone = _register_at(OTHER, checksum="o-2", at=2)
    body = route.LinkAsVersionRequest.model_validate({"targetAssetId": target["assetId"]})
    with (
        patch.object(route, "_repository", repo),
        patch.object(route, "parse_request_body", return_value=body),
        patch.object(route, "publish_event"),
        patch.object(route, "get_current_context", return_value=CTX),
    ):
        response = route.link_asset_as_version.__wrapped__(standalone["assetId"])  # type: ignore[attr-defined]
    data = json.loads(response.body)["data"]
    assert data["representationId"] == target["representationId"]
    assert data["previousVersionId"] == target["versionId"]


@pytest.mark.parametrize("role", ["source", "target"])
@pytest.mark.parametrize("state", ["archived", "trashed"])
def test_linking_refuses_an_asset_that_is_not_active(repo, role, state):
    """Linking deletes the source, so it respects lifecycle like a delete does."""
    target = _register_at(URI, checksum=f"t-{role}-{state}")
    standalone = _register_at(OTHER, checksum=f"o-{role}-{state}", at=2)
    asset_id = standalone["assetId"] if role == "source" else target["assetId"]
    repo.update_meta_core("t1", asset_id, {"status": state})
    with pytest.raises(LinkNotAllowed) as exc:
        link_as_version(
            repo,
            tenant_id="t1",
            source_asset_id=standalone["assetId"],
            target_asset_id=target["assetId"],
            target_rep_id=target["representationId"],
            user_id="u",
        )
    assert exc.value.state == state
    assert repo.find_meta_core("t1", standalone["assetId"]) is not None


def test_linking_never_deletes_a_held_asset(repo):
    target = _register_at(URI, checksum="t-held")
    standalone = _register_at(OTHER, checksum="o-held", at=2)
    repo.update_meta_core(
        "t1", standalone["assetId"], {"holds": {"h-1": {"kind": "legal", "placed_by": "u"}}}
    )
    with pytest.raises(LinkNotAllowed):
        link_as_version(
            repo,
            tenant_id="t1",
            source_asset_id=standalone["assetId"],
            target_asset_id=target["assetId"],
            target_rep_id=target["representationId"],
            user_id="u",
        )
    assert repo.find_meta_core("t1", standalone["assetId"]) is not None


def test_the_link_route_answers_409_for_a_held_source(repo):
    from api.routes import link_as_version as route

    target = _register_at(URI, checksum="t-held-route")
    standalone = _register_at(OTHER, checksum="o-held-route", at=2)
    repo.update_meta_core(
        "t1", standalone["assetId"], {"holds": {"h-1": {"kind": "legal", "placed_by": "u"}}}
    )
    body = route.LinkAsVersionRequest.model_validate({"targetAssetId": target["assetId"]})
    with (
        patch.object(route, "_repository", repo),
        patch.object(route, "parse_request_body", return_value=body),
        patch.object(route, "publish_event") as published,
        patch.object(route, "get_current_context", return_value=CTX),
        pytest.raises(MediaLakeError) as exc,
    ):
        route.link_asset_as_version.__wrapped__(standalone["assetId"])  # type: ignore[attr-defined]
    assert exc.value.status_code == 409
    assert not published.called


def test_uris_named_on_asset_covers_live_locations_and_version_rows(repo):
    """The guard that keeps retention from deleting bytes something still names."""
    _register(size=1, checksum="u-1", object_version_id="ov-1", sequencer="01", at=1)
    _register(size=2, checksum="u-2", object_version_id="ov-2", sequencer="02", at=2)
    _, asset_id, _ = _ids(repo)
    named = repo.uris_named_on_asset("t1", asset_id)
    # The live location, and the first version's row of the same key.
    assert URI in named
    assert _versions(repo)[0]["component_locations"][0]["uri"] in named


def test_retention_deletes_pruned_derived_bytes_and_never_a_connector_object(repo, monkeypatch):
    """The Derived bucket's orphaned bytes go; the connector's object never does."""
    deleted: list[tuple[str, str]] = []

    class _S3:
        def delete_object(self, *, Bucket, Key):  # noqa: N803
            deleted.append((Bucket, Key))

    monkeypatch.setattr(create_asset, "_DERIVED_BUCKET", "derived-b")
    monkeypatch.setattr(create_asset, "_get_s3", lambda: _S3())
    rows = [
        {
            "component_locations": [
                {"uri": "s3://derived-b/a/proxy-v1.mp4", "origin": "managed"},
                {"uri": URI, "origin": "connector"},
            ]
        }
    ]
    create_asset._delete_orphaned_derivative_bytes(CTX, "no-such-asset", rows)
    assert deleted == [("derived-b", "a/proxy-v1.mp4")]


# ---------------------------------------------------------------------------
# Hashless versions: no CRC64NVME on the incoming version. Undecidable
# without reading the bytes, the registration is always held.
# ---------------------------------------------------------------------------

CRC32 = [{"algorithm": "CRC32", "type": "FULL_OBJECT", "value": "AAAAAQ=="}]


def test_a_hashless_same_size_version_is_held_and_nothing_is_written(repo):
    _register(size=5, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    before = repo.find_by_location("t1", "s3", URI)

    held = _register(size=5, object_version_id="ov-2", sequencer="02", at=2)

    assert held["decision"] == "hash_pending"
    assert "deferHashless" not in held
    assert (held["priorObjectVersionId"], held["priorHashed"]) == ("ov-1", True)
    assert repo.find_by_location("t1", "s3", URI) == before
    assert len(_versions(repo)) == 1


def test_an_event_that_cannot_wait_for_its_hash_is_kept_as_a_new_version(repo):
    """``checksumUnavailable``: the adapter could not compute the hash; never lost."""
    _register(size=5, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)

    kept = _register(
        size=5, object_version_id="ov-2", sequencer="02", at=2, checksumUnavailable=True
    )

    assert kept["decision"] == "new_version"
    assert len(_versions(repo)) == 2


def test_the_held_version_back_with_the_same_hash_is_touched(repo):
    _register(size=5, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    _register(size=5, object_version_id="ov-2", sequencer="02", at=2)

    back = _register(size=5, checksum="h-1", object_version_id="ov-2", sequencer="02", at=2)

    assert back["decision"] == "touched"
    assert len(_versions(repo)) == 1
    assert repo.find_by_location("t1", "s3", URI)["object_version_id"] == "ov-2"


def test_the_held_version_back_with_another_hash_is_a_new_version(repo):
    first = _register(size=5, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    _register(size=5, object_version_id="ov-2", sequencer="02", at=2)

    back = _register(size=5, checksum="h-2", object_version_id="ov-2", sequencer="02", at=2)

    assert back["decision"] == "new_version"
    assert back["previousVersionId"] == first["versionId"]
    assert len(_versions(repo)) == 2


def test_a_hashless_version_of_another_size_is_new_at_once(repo):
    _register(size=5, checksum="h-1", object_version_id="ov-1", sequencer="01", at=1)
    assert _register(size=6, object_version_id="ov-2", sequencer="02", at=2)["decision"] == (
        "new_version"
    )


def test_an_equal_native_checksum_is_the_same_bytes_without_a_read(repo):
    _register(size=5, object_version_id="ov-1", sequencer="01", native=CRC32, at=1)
    assert repo.find_by_location("t1", "s3", URI)["native_checksums"] == CRC32

    same = _register(size=5, object_version_id="ov-2", sequencer="02", native=CRC32, at=2)

    assert same["decision"] == "touched"
    assert len(_versions(repo)) == 1


def test_a_differing_full_object_checksum_is_a_new_version(repo):
    _register(size=5, object_version_id="ov-1", sequencer="01", native=CRC32, at=1)
    other = [{"algorithm": "CRC32", "type": "FULL_OBJECT", "value": "AAAAAg=="}]
    assert (
        _register(size=5, object_version_id="ov-2", sequencer="02", native=other, at=2)["decision"]
        == "new_version"
    )


def test_a_differing_composite_checksum_still_needs_the_hash(repo):
    composite = [{"algorithm": "SHA256", "type": "COMPOSITE", "value": "abc-2"}]
    _register(size=5, object_version_id="ov-1", sequencer="01", native=composite, at=1)
    other = [{"algorithm": "SHA256", "type": "COMPOSITE", "value": "def-3"}]
    held = _register(size=5, object_version_id="ov-2", sequencer="02", native=other, at=2)
    assert held["decision"] == "hash_pending"
    assert held["priorHashed"] is False


def test_an_equal_etag_is_the_same_bytes(repo):
    _register(size=5, object_version_id="ov-1", sequencer="01", e_tag='"abc-2"', at=1)
    assert (
        _register(size=5, object_version_id="ov-2", sequencer="02", e_tag="abc-2", at=2)["decision"]
        == "touched"
    )


def test_an_unversioned_hashless_overwrite_of_a_hashed_object_is_held(repo):
    _register(size=5, checksum="h-1", at=1)
    held = _register(size=5, at=2)
    assert (held["decision"], held["priorObjectVersionId"]) == ("hash_pending", None)
    assert held["priorHashed"] is True


def test_an_unversioned_reingest_with_the_stored_etag_is_a_no_op(repo):
    """The sync re-relays every object: an unchanged one must not be hashed each time."""
    _register(size=5, checksum="h-1", e_tag="e-1", at=1)
    assert _register(size=5, e_tag="e-1", at=1)["decision"] == "no_op"
