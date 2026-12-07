"""Tests for the connector-deletion worker (four-axis scan + update_meta_core).

Covers the disposition contract end-to-end through ``handler()``, not just the
inner helper: every one of the connector-delete bugs (camelCase-only event
detail, ``mode`` never read, no archive path) was invisible to helper-only
tests because nothing exercised the real SQS/EventBridge payload.
"""

import json
from unittest.mock import patch


def _sqs_event(detail: dict, message_id: str = "m1") -> dict:
    """An SQS record wrapping an EventBridge ConnectorDeleted event."""
    return {"Records": [{"messageId": message_id, "body": json.dumps({"detail": detail})}]}


def _wire_archive(mock_repo, cores):
    """Back the archive command with an in-memory core per asset."""
    store = {c["asset_id"]: dict(c) for c in cores if c.get("asset_id")}
    mock_repo.find_cores_by_connector.return_value = cores
    mock_repo.find_meta_core.side_effect = lambda _t, a: store.get(a)

    def apply(_t, a, **kw):
        store[a] = {**store[a], **kw["updates"], "rev": kw["expected_rev"] + 1}
        return store[a]

    mock_repo.apply_lifecycle.side_effect = apply
    return store


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_orphans_all_assets_for_connector(mock_repo, mock_publish):
    from workers.handle_connector_deleted.handler import _orphan_assets_for_connector

    mock_repo.find_cores_by_connector.return_value = [
        {"asset_id": "a1"},
        {"asset_id": "a2"},
    ]

    count = _orphan_assets_for_connector("t1", "conn-1")

    assert count == 2
    assert mock_repo.update_meta_core.call_count == 2
    # connector_id cleared, orphan provenance recorded.
    _, _, updates = mock_repo.update_meta_core.call_args.args
    assert updates["connector_id"] is None
    assert updates["connector_deleted_id"] == "conn-1"
    assert mock_publish.call_count == 2
    assert all(type(c.args[0]).__name__ == "AssetOrphaned" for c in mock_publish.call_args_list)


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_skips_assets_with_missing_id(mock_repo, mock_publish):
    from workers.handle_connector_deleted.handler import _orphan_assets_for_connector

    mock_repo.find_cores_by_connector.return_value = [{"asset_id": ""}, {"asset_id": "a2"}]

    count = _orphan_assets_for_connector("t1", "conn-1")

    assert count == 1
    mock_repo.update_meta_core.assert_called_once()


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_no_assets_returns_zero(mock_repo, mock_publish):
    from workers.handle_connector_deleted.handler import _orphan_assets_for_connector

    mock_repo.find_cores_by_connector.return_value = []
    assert _orphan_assets_for_connector("t1", "conn-1") == 0
    mock_publish.assert_not_called()


# ---------------------------------------------------------------------------
# archive_assets disposition
# ---------------------------------------------------------------------------


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_archive_sets_archived_status(mock_repo, mock_publish):
    """``archive=True`` runs the Archive command so default views hide the asset."""
    from workers.handle_connector_deleted.handler import _orphan_assets_for_connector

    store = _wire_archive(mock_repo, [{"asset_id": "a1", "status": "active"}])

    count = _orphan_assets_for_connector("t1", "conn-1", archive=True)

    assert count == 1
    assert store["a1"]["status"] == "archived"
    assert store["a1"]["lifecycle"]["reason"] == "connector_deleted:conn-1"
    # Still orphaned as well.
    _, _, updates = mock_repo.update_meta_core.call_args.args
    assert updates["connector_id"] is None
    # AssetStatusChanged drives the OpenSearch re-index that actually hides it.
    published = [type(c.args[0]).__name__ for c in mock_publish.call_args_list]
    assert "AssetOrphaned" in published
    assert "AssetStatusChanged" in published


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_orphan_mode_does_not_archive(mock_repo, mock_publish):
    from workers.handle_connector_deleted.handler import _orphan_assets_for_connector

    mock_repo.find_cores_by_connector.return_value = [{"asset_id": "a1", "status": "active"}]

    _orphan_assets_for_connector("t1", "conn-1", archive=False)

    _, _, updates = mock_repo.update_meta_core.call_args.args
    assert "status" not in updates
    published = [type(c.args[0]).__name__ for c in mock_publish.call_args_list]
    assert published == ["AssetOrphaned"]


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_already_archived_asset_emits_no_status_change(mock_repo, mock_publish):
    """Re-processing an archived asset is idempotent — no spurious transition."""
    from workers.handle_connector_deleted.handler import _orphan_assets_for_connector

    _wire_archive(mock_repo, [{"asset_id": "a1", "status": "archived"}])

    _orphan_assets_for_connector("t1", "conn-1", archive=True)

    published = [type(c.args[0]).__name__ for c in mock_publish.call_args_list]
    assert "AssetStatusChanged" not in published
    mock_repo.apply_lifecycle.assert_not_called()


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_archive_mode_leaves_a_trashed_asset_in_trash(mock_repo, mock_publish):
    """Archive applies to active assets only; a trashed one keeps its purge schedule."""
    from workers.handle_connector_deleted.handler import _orphan_assets_for_connector

    store = _wire_archive(mock_repo, [{"asset_id": "a1", "status": "trashed"}])
    _orphan_assets_for_connector("t1", "conn-1", archive=True)
    assert store["a1"]["status"] == "trashed"
    mock_repo.apply_lifecycle.assert_not_called()


# ---------------------------------------------------------------------------
# handler() — mode routing + event payload contract (the shipped bugs)
# ---------------------------------------------------------------------------


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_handler_archive_mode_archives(mock_repo, mock_publish, lambda_context):
    from workers.handle_connector_deleted.handler import handler

    store = _wire_archive(mock_repo, [{"asset_id": "a1", "status": "active"}])

    result = handler(
        _sqs_event({"connector_id": "conn-1", "tenant_id": "t1", "mode": "archive_assets"}),
        lambda_context,
    )

    assert result["batchItemFailures"] == []
    assert store["a1"]["status"] == "archived"


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_handler_keep_assets_is_a_no_op(mock_repo, mock_publish, lambda_context):
    """``keep_assets`` must not touch assets — it previously orphaned them."""
    from workers.handle_connector_deleted.handler import handler

    mock_repo.find_cores_by_connector.return_value = [{"asset_id": "a1", "status": "active"}]

    handler(
        _sqs_event({"connector_id": "conn-1", "tenant_id": "t1", "mode": "keep_assets"}),
        lambda_context,
    )

    mock_repo.update_meta_core.assert_not_called()
    mock_publish.assert_not_called()


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_handler_accepts_camelcase_detail(mock_repo, mock_publish, lambda_context):
    """Regression: the connectors publisher emitted camelCase only.

    The worker read ``connector_id``/``tenant_id``, found neither, and skipped
    every record — so NO disposition ever took effect.
    """
    from workers.handle_connector_deleted.handler import handler

    store = _wire_archive(mock_repo, [{"asset_id": "a1", "status": "active"}])

    handler(
        _sqs_event({"connectorId": "conn-1", "tenantId": "t1", "mode": "archive_assets"}),
        lambda_context,
    )

    mock_repo.find_cores_by_connector.assert_called_once_with("t1", "conn-1")
    assert store["a1"]["status"] == "archived"


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_handler_unknown_mode_defaults_to_keep(mock_repo, mock_publish, lambda_context):
    from workers.handle_connector_deleted.handler import handler

    mock_repo.find_cores_by_connector.return_value = [{"asset_id": "a1"}]

    handler(_sqs_event({"connector_id": "c", "tenant_id": "t", "mode": "bogus"}), lambda_context)
    handler(_sqs_event({"connector_id": "c", "tenant_id": "t"}), lambda_context)

    mock_repo.update_meta_core.assert_not_called()


# ---------------------------------------------------------------------------
# a `sources` connector: open media timelines are completed
# ---------------------------------------------------------------------------

_OPEN = {
    "start": "1761200000000000000",
    "head": "1761200060000000000",
    "end": None,
    "head_updated_at": "2026-10-23T12:00:00Z",
    "segment_duration": 6.0,
}


def _sources_delete(mode: str = "keep_assets") -> dict:
    return _sqs_event(
        {
            "connector_id": "conn-1",
            "tenant_id": "t1",
            "mode": mode,
            "capabilities": ["poll", "read_range", "sources"],
        }
    )


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_a_sources_connector_delete_completes_open_timelines_at_their_head(
    mock_repo, mock_publish, lambda_context
):
    from workers.handle_connector_deleted.handler import handler

    mock_repo.find_cores_by_connector.return_value = [
        {"asset_id": "live", "media_timeline": dict(_OPEN), "media_timeline_rev": 7},
        {"asset_id": "done", "media_timeline": dict(_OPEN, end=_OPEN["head"])},
        {"asset_id": "file"},
    ]

    result = handler(_sources_delete(), lambda_context)

    assert result == {"batchItemFailures": []}
    mock_repo.put_media_timeline.assert_called_once()
    (tenant, asset_id, merged), kwargs = mock_repo.put_media_timeline.call_args
    assert (tenant, asset_id) == ("t1", "live")
    assert merged["end"] == _OPEN["head"] and merged["head"] == _OPEN["head"]
    assert kwargs == {"expected_revision": 7}
    events = [c.args[0] for c in mock_publish.call_args_list]
    assert [(type(e).__name__, e.asset_id, e.state) for e in events] == [
        ("AssetMediaTimelineChanged", "live", "complete")
    ]
    # keep_assets keeps the connector link, and records the deletion so another
    # connector of the store can adopt the sources.
    marks = [c.args for c in mock_repo.update_meta_core.call_args_list]
    assert [(t, a) for t, a, _ in marks] == [("t1", "live"), ("t1", "done"), ("t1", "file")]
    assert all(u["connector_deleted_id"] == "conn-1" for _, _, u in marks)
    assert all("connector_id" not in u for _, _, u in marks)


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_timelines_are_completed_before_the_assets_are_orphaned(
    mock_repo, mock_publish, lambda_context
):
    from workers.handle_connector_deleted.handler import handler

    calls = []
    mock_repo.find_cores_by_connector.return_value = [
        {"asset_id": "live", "media_timeline": dict(_OPEN)}
    ]
    mock_repo.put_media_timeline.side_effect = lambda *a, **k: calls.append("timeline")
    mock_repo.update_meta_core.side_effect = lambda *a, **k: calls.append("orphan")

    handler(_sources_delete("orphan_assets"), lambda_context)

    # Orphaning records the deletion itself: no separate mark before it.
    assert calls == ["timeline", "orphan"]


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_a_raced_completion_re_reads_and_retries(mock_repo, mock_publish, lambda_context):
    from infra.repositories import MediaTimelineRaced
    from workers.handle_connector_deleted.handler import handler

    advanced = dict(_OPEN, head="1761200066000000000")
    mock_repo.find_cores_by_connector.return_value = [
        {"asset_id": "live", "media_timeline": dict(_OPEN), "media_timeline_rev": 1}
    ]
    mock_repo.find_meta_core.return_value = {
        "asset_id": "live",
        "media_timeline": advanced,
        "media_timeline_rev": 2,
    }
    mock_repo.put_media_timeline.side_effect = [MediaTimelineRaced("raced"), None]

    handler(_sources_delete(), lambda_context)

    (_, _, merged), kwargs = mock_repo.put_media_timeline.call_args
    assert merged["end"] == advanced["head"] and kwargs == {"expected_revision": 2}


@patch("workers.handle_connector_deleted.handler.publish_event")
@patch("workers.handle_connector_deleted.handler._repository")
def test_a_connector_without_sources_is_not_swept_for_timelines(
    mock_repo, mock_publish, lambda_context
):
    from workers.handle_connector_deleted.handler import handler

    handler(
        _sqs_event(
            {"connector_id": "conn-1", "tenant_id": "t1", "mode": "keep_assets", "capabilities": []}
        ),
        lambda_context,
    )

    mock_repo.find_cores_by_connector.assert_not_called()
    mock_repo.put_media_timeline.assert_not_called()
