"""Tests for the trash purge worker (DynamoDB Streams TTL-expiry consumer)."""

from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

DERIVED = "ml-dev-derived"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("DERIVED_BUCKET_NAME", DERIVED)
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


_TTL = {"type": "Service", "principalId": "dynamodb.amazonaws.com"}


def _remove_record(image: dict, sequence: str = "1", identity: dict | None = _TTL) -> dict:
    record = {"eventName": "REMOVE", "dynamodb": {"SequenceNumber": sequence, "OldImage": image}}
    if identity is not None:
        record["userIdentity"] = identity
    return record


_TRASHED_CORE = {
    "entity_type": {"S": "asset_core"},
    "status": {"S": "trashed"},
    "tenant_id": {"S": "t1"},
    "asset_id": {"S": "a1"},
}


@patch("workers.trash_purge.handler._remove_outside_partition", return_value={})
@patch("workers.trash_purge.handler.enqueue_purge_sweep")
@patch("workers.trash_purge.handler._lanes")
@patch("workers.trash_purge.handler.publish_event")
@patch("workers.trash_purge.handler._repository")
def test_purges_expired_trashed_asset(
    mock_repo, mock_publish, mock_lanes, mock_sweep, _outside, lambda_context
):
    from workers.trash_purge.handler import handler

    mock_repo.permanently_delete.return_value = 5
    mock_lanes.list_lanes.return_value = [{"namespace": "audio.transcript"}, {"namespace": ""}]

    result = handler({"Records": [_remove_record(_TRASHED_CORE)]}, lambda_context)

    assert result["batchItemFailures"] == []
    mock_repo.permanently_delete.assert_called_once_with("t1", "a1")
    event = mock_publish.call_args.args[0]
    assert type(event).__name__ == "AssetPermanentlyDeleted"
    assert event.rows_purged == 5
    # The lanes are named BEFORE the delete (the directory goes with the partition) and
    # the second sweep is scheduled after it.
    mock_sweep.assert_called_once_with("t1", "a1", ["audio.transcript"])
    # An asset with no connector or source says so with empty strings.
    assert (event.connector_id, event.connector_type, event.source_asset_id) == ("", "", "")


@patch("workers.trash_purge.handler._remove_outside_partition", return_value={})
@patch("workers.trash_purge.handler.enqueue_purge_sweep")
@patch("workers.trash_purge.handler._lanes")
@patch("workers.trash_purge.handler.publish_event")
@patch("workers.trash_purge.handler._repository")
def test_a_purged_derived_asset_names_its_connector_and_source(
    mock_repo, mock_publish, mock_lanes, mock_sweep, _outside, lambda_context
):
    """Nothing can read the asset once it is purged, so the event carries what the
    expired core said: a connector that created a store copy of the cut cleans it up."""
    from workers.trash_purge.handler import handler

    mock_repo.permanently_delete.return_value = 3
    mock_lanes.list_lanes.return_value = []
    image = {
        **_TRASHED_CORE,
        "connector_id": {"S": "conn-1"},
        "connector_type": {"S": "tams"},
        "source_asset_id": {"S": "src-1"},
    }

    handler({"Records": [_remove_record(image)]}, lambda_context)

    event = mock_publish.call_args.args[0]
    # connector_type lets one purge pipeline serve every connector of a type.
    assert (event.connector_id, event.connector_type, event.source_asset_id) == (
        "conn-1",
        "tams",
        "src-1",
    )


@patch("workers.trash_purge.handler.publish_event")
@patch("workers.trash_purge.handler._repository")
def test_ignores_non_trashed_core(mock_repo, mock_publish, lambda_context):
    from workers.trash_purge.handler import handler

    image = {**_TRASHED_CORE, "status": {"S": "active"}}
    result = handler({"Records": [_remove_record(image)]}, lambda_context)

    assert result["batchItemFailures"] == []
    mock_repo.permanently_delete.assert_not_called()
    mock_publish.assert_not_called()


@pytest.mark.parametrize(
    "image",
    [
        {**_TRASHED_CORE, "holds": {"M": {"h1": {"M": {"kind": {"S": "legal"}}}}}},
        {**_TRASHED_CORE, "status": {"S": "archived"}},
        {**_TRASHED_CORE, "status": {"S": "purging"}},
    ],
    ids=["held", "archived", "purging"],
)
@patch("workers.trash_purge.handler.publish_event")
@patch("workers.trash_purge.handler._repository")
def test_never_purges_a_held_or_non_trashed_core(mock_repo, mock_publish, image, lambda_context):
    """ML-AST-005 defence in depth: even if a TTL fired, a held asset is not purged."""
    from workers.trash_purge.handler import handler

    handler({"Records": [_remove_record(image)]}, lambda_context)
    mock_repo.permanently_delete.assert_not_called()


@pytest.mark.parametrize(
    "identity",
    [None, {"type": "User", "principalId": "arn:aws:sts::1:assumed-role/x"}],
    ids=["application-delete", "user-delete"],
)
@patch("workers.trash_purge.handler.publish_event")
@patch("workers.trash_purge.handler._repository")
def test_only_ttl_expiries_purge(mock_repo, mock_publish, identity, lambda_context):
    from workers.trash_purge.handler import handler

    handler({"Records": [_remove_record(_TRASHED_CORE, identity=identity)]}, lambda_context)
    mock_repo.permanently_delete.assert_not_called()


@patch("workers.trash_purge.handler.publish_event")
@patch("workers.trash_purge.handler._repository")
def test_ignores_non_core_rows_and_inserts(mock_repo, mock_publish, lambda_context):
    from workers.trash_purge.handler import handler

    rep_remove = _remove_record({"entity_type": {"S": "representation"}, "tenant_id": {"S": "t1"}})
    insert = {"eventName": "INSERT", "dynamodb": {"SequenceNumber": "2", "NewImage": _TRASHED_CORE}}
    result = handler({"Records": [rep_remove, insert]}, lambda_context)

    assert result["batchItemFailures"] == []
    mock_repo.permanently_delete.assert_not_called()


@patch("workers.trash_purge.handler._remove_outside_partition", return_value={})
@patch("workers.trash_purge.handler._lanes")
@patch("workers.trash_purge.handler.publish_event")
@patch("workers.trash_purge.handler._repository")
def test_failure_reported_in_batch(mock_repo, mock_publish, mock_lanes, _outside, lambda_context):
    from workers.trash_purge.handler import handler

    mock_lanes.list_lanes.return_value = []
    mock_repo.permanently_delete.side_effect = RuntimeError("ddb down")
    result = handler({"Records": [_remove_record(_TRASHED_CORE, sequence="seq-9")]}, lambda_context)

    assert {"itemIdentifier": "seq-9"} in result["batchItemFailures"]


# ---------------------------------------------------------------------------
# What a purge removes outside the asset partition
# ---------------------------------------------------------------------------

_OWN = "tenant/t1/assets/a1/"


def _location(uri: str, **extra) -> dict:
    return {"entity_type": "location", "uri": uri, "provider": "s3", **extra}


@pytest.fixture
def s3_bucket(monkeypatch):
    from workers.trash_purge import handler as purge

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        for bucket in (DERIVED, "customer-media"):
            s3.create_bucket(Bucket=bucket)
        monkeypatch.setattr(purge, "_s3", s3)
        yield s3


def _keys(s3, bucket: str) -> set[str]:
    return {o["Key"] for o in s3.list_objects_v2(Bucket=bucket).get("Contents", [])}


def test_deletes_only_the_files_the_asset_owns_in_the_derived_bucket(s3_bucket):
    from workers.trash_purge import handler as purge

    for key in (
        f"{_OWN}proxy.mp4",
        f"{_OWN}thumb.jpg",
        f"{_OWN}v1/old.mp4",
        "tenant/t1/assets/a2/x",
    ):
        s3_bucket.put_object(Bucket=DERIVED, Key=key, Body=b"x")
    s3_bucket.put_object(Bucket="customer-media", Key=f"{_OWN}proxy.mp4", Body=b"x")
    rows = [
        _location(f"s3://{DERIVED}/{_OWN}proxy.mp4"),
        _location(f"s3://{DERIVED}/{_OWN}thumb.jpg"),
        # Only a version snapshot still names this one.
        {
            "entity_type": "version",
            "component_locations": [{"uri": f"s3://{DERIVED}/{_OWN}v1/old.mp4"}],
        },
        # Another asset's file, another bucket, and a non-s3 uri: never deleted.
        _location(f"s3://{DERIVED}/tenant/t1/assets/a2/x"),
        _location(f"s3://customer-media/{_OWN}proxy.mp4"),
        _location("https://example.test/x", provider="http"),
    ]
    repo = MagicMock()
    repo.read_asset_partition.return_value = rows
    repo.release_location_pointers.return_value = []
    repo.release_content_claims.return_value = 0
    with patch.object(purge, "_repository", repo):
        counts = purge._remove_outside_partition("t1", "a1")

    assert counts["files_deleted"] == 3
    assert _keys(s3_bucket, DERIVED) == {"tenant/t1/assets/a2/x"}
    assert _keys(s3_bucket, "customer-media") == {f"{_OWN}proxy.mp4"}
    # Pointers are released for every location the asset recorded.
    released = repo.release_location_pointers.call_args.args
    assert released[:2] == ("t1", "a1")
    assert len(released[2]) == 6


def test_a_recorded_prefix_is_listed_and_emptied(s3_bucket):
    from workers.trash_purge import handler as purge

    for i in range(3):
        s3_bucket.put_object(Bucket=DERIVED, Key=f"{_OWN}frames/{i}.jpg", Body=b"x")
    repo = MagicMock()
    repo.read_asset_partition.return_value = [_location(f"s3://{DERIVED}/{_OWN}frames/")]
    repo.release_location_pointers.return_value = []
    repo.release_content_claims.return_value = 0
    with patch.object(purge, "_repository", repo):
        counts = purge._remove_outside_partition("t1", "a1")

    assert counts["files_deleted"] == 3
    assert _keys(s3_bucket, DERIVED) == set()


def test_claims_come_from_the_released_pointers_and_rows(s3_bucket):
    from workers.trash_purge import handler as purge

    repo = MagicMock()
    repo.read_asset_partition.return_value = [
        {
            "entity_type": "component",
            "representation_id": "r1",
            "component_id": "c1",
            "connector_id": "conn-1",
            "content_hash": "h1",
        }
    ]
    repo.release_location_pointers.return_value = [
        {
            "representation_id": "r1",
            "component_id": "c1",
            "connector_id": "conn-1",
            "content_hash": "h0",
        }
    ]
    repo.release_content_claims.return_value = 2
    with patch.object(purge, "_repository", repo):
        counts = purge._remove_outside_partition("t1", "a1")

    assert repo.release_content_claims.call_args.args[2] == {("conn-1", "h1"), ("conn-1", "h0")}
    assert counts["claims_released"] == 2


def test_a_refused_s3_delete_fails_the_purge_before_any_row_goes(monkeypatch, lambda_context):
    from workers.trash_purge import handler as purge

    s3 = MagicMock()
    s3.delete_objects.return_value = {"Errors": [{"Key": "k", "Code": "AccessDenied"}]}
    monkeypatch.setattr(purge, "_s3", s3)
    repo = MagicMock()
    repo.read_asset_partition.return_value = [_location(f"s3://{DERIVED}/{_OWN}proxy.mp4")]
    lanes = MagicMock()
    lanes.list_lanes.return_value = []
    with patch.object(purge, "_repository", repo), patch.object(purge, "_lanes", lanes):
        result = purge.handler(
            {"Records": [_remove_record(_TRASHED_CORE, sequence="s1")]}, lambda_context
        )

    assert result["batchItemFailures"] == [{"itemIdentifier": "s1"}]
    repo.permanently_delete.assert_not_called()
    repo.release_location_pointers.assert_not_called()


def test_a_purge_with_no_derived_bucket_configured_refuses(monkeypatch):
    from workers.trash_purge import handler as purge

    monkeypatch.delenv("DERIVED_BUCKET_NAME")
    with pytest.raises(RuntimeError, match="DERIVED_BUCKET_NAME"):
        purge._remove_outside_partition("t1", "a1")


@patch("workers.trash_purge.handler._remove_outside_partition", return_value={})
@patch("workers.trash_purge.handler.enqueue_purge_sweep")
@patch("workers.trash_purge.handler._lanes")
@patch("workers.trash_purge.handler.publish_event", return_value=None)
@patch("workers.trash_purge.handler._repository")
def test_an_undelivered_purge_event_fails_the_record(
    mock_repo, mock_publish, mock_lanes, _sweep, _outside, lambda_context
):
    from workers.trash_purge.handler import handler

    mock_lanes.list_lanes.return_value = []
    result = handler({"Records": [_remove_record(_TRASHED_CORE, sequence="s2")]}, lambda_context)

    assert result["batchItemFailures"] == [{"itemIdentifier": "s2"}]
