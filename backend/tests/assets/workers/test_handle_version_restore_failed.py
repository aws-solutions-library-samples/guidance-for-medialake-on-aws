"""AssetVersionRestoreFailed marks the representation's restore request failed.

Before this worker the event had no consumer: a restore whose copy S3 refused answered
202 and then never happened, and nobody was told.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from workers.handle_version_restore_failed.handler import failure_of, handler

#: The detail as the S3 connector publishes it (keys snake_cased by the publisher).
DETAIL = {
    "storage_location": {
        "root_id": "conn-1",
        "key": "media/a.png",
        "provider": "s3",
        "uri": "s3://b/media/a.png",
        "locator": {"bucket": "b", "key": "media/a.png", "version_id": "ov-1"},
    },
    "asset_id": "a1",
    "representation_id": "rep-1",
    "version_id": "v1",
    "error": "NoSuchVersion",
    "connector_id": "conn-1",
    "tenant_id": "t1",
    "version": "3.7.0",
}


def _record(detail: dict, message_id: str = "m1") -> dict:
    return {
        "messageId": message_id,
        "body": json.dumps({"detail-type": "AssetVersionRestoreFailed", "detail": detail}),
    }


def test_the_failure_names_the_request_by_version_object_version_and_connector():
    assert failure_of(DETAIL) == {
        "tenant_id": "t1",
        "asset_id": "a1",
        "rep_id": "rep-1",
        "version_id": "v1",
        "connector_id": "conn-1",
        "object_version_id": "ov-1",
        "error": "NoSuchVersion",
    }


def test_a_failure_missing_its_ids_names_no_request():
    assert failure_of({**DETAIL, "version_id": None}) is None
    assert failure_of({**DETAIL, "tenant_id": ""}) is None
    # A storage location that is not an object is tolerated.
    assert failure_of({**DETAIL, "storage_location": "s3://b/k"})["object_version_id"] == ""


@patch("workers.handle_version_restore_failed.handler.mark_failed", return_value=True)
@patch("workers.handle_version_restore_failed.handler._repository", new_callable=MagicMock)
def test_the_handler_marks_the_request_failed(repository, mark_failed):
    result = handler({"Records": [_record(DETAIL)]}, MagicMock())

    assert result == {"batchItemFailures": []}
    kwargs = mark_failed.call_args.kwargs
    assert (kwargs["version_id"], kwargs["object_version_id"], kwargs["connector_id"]) == (
        "v1",
        "ov-1",
        "conn-1",
    )
    assert (kwargs["tenant_id"], kwargs["error"]) == ("t1", "NoSuchVersion")


@patch("workers.handle_version_restore_failed.handler.mark_failed")
@patch("workers.handle_version_restore_failed.handler._repository", new_callable=MagicMock)
def test_a_record_that_names_no_request_is_skipped_not_retried(repository, mark_failed):
    result = handler({"Records": [_record({"tenant_id": "t1"})]}, MagicMock())

    assert result == {"batchItemFailures": []}
    mark_failed.assert_not_called()


@patch(
    "workers.handle_version_restore_failed.handler.mark_failed",
    side_effect=[RuntimeError("throttled"), True],
)
@patch("workers.handle_version_restore_failed.handler._repository", new_callable=MagicMock)
def test_a_storage_error_is_retried_for_that_record_only(repository, mark_failed):
    result = handler({"Records": [_record(DETAIL, "m1"), _record(DETAIL, "m2")]}, MagicMock())

    assert result == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
