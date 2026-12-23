"""A per-file block's published version shapes the source file's values on the asset document.

``technical.video`` and ``embedded.*`` are scope ``representation``. Their values reach the asset
document through the source file, so they are shaped like any other namespace: a named key is
kept when it fits its declared type, a value that does not fit is dropped, and loose keys land in
``_loose`` only while the block's switch is on.
"""

from __future__ import annotations

import json
import os
from unittest.mock import patch

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from workers.index_assets import logic  # noqa: E402
from workers.project_namespace_eligibility import handler as worker  # noqa: E402

_TENANT = "t1"
_NAMESPACE = "technical.video"
_VALUE = {
    "codec": "h264",
    "width": "wide",  # does not fit the declared integer
    "height": 1080,
    "encoder_note": "constant bitrate",  # loose
}


def _published(**overrides) -> dict:
    detail = {
        "tenant_id": _TENANT,
        "block_id": "blk-technical-video",
        "namespace": _NAMESPACE,
        "scope": "representation",
        "plane": "asset",
        "publish_seq": 1,
        "version": "1.0.0",
        "open": True,
        "loose_blob_index": False,
        "field_types": {"codec": "string", "width": "integer", "height": "integer"},
        "queryable_fields": ["codec", "height"],
        "mapping": {"properties": {"codec": {"type": "keyword"}}},
    }
    detail.update(overrides)
    return detail


def _project(detail: dict, lambda_context) -> dict:
    body = {"source": "media-lake.schema", "detail-type": "BlockVersionPublished", "detail": detail}
    event = {"Records": [{"messageId": "m1", "body": json.dumps(body)}]}
    with patch.object(worker, "_repository") as repo:
        repo.put_namespace_eligibility.return_value = True
        result = worker.handler(event, lambda_context)
    assert result["batchItemFailures"] == []
    repo.put_namespace_eligibility.assert_called_once()
    return repo.put_namespace_eligibility.call_args.args[1]


def _shape(row: dict) -> dict:
    with patch.object(logic, "_repository") as repo:
        repo.list_namespace_eligibility.return_value = [row]
        return logic.apply_index_shape(_TENANT, {_NAMESPACE: dict(_VALUE)})


@pytest.mark.usefixtures("lambda_context")
class TestAPerFileBlockShapesTheSourceFilesValues:
    def test_the_published_block_holds_a_row_with_its_field_types_and_switches(
        self, lambda_context
    ):
        row = _project(_published(loose_blob_index=True), lambda_context)
        assert row["namespace"] == _NAMESPACE
        assert row["field_types"] == {"codec": "string", "width": "integer", "height": "integer"}
        assert row["open"] is True
        assert row["loose_blob_index"] is True

    def test_named_keys_that_fit_are_kept_and_one_that_does_not_is_dropped(self, lambda_context):
        shaped = _shape(_project(_published(), lambda_context))[_NAMESPACE]
        assert shaped == {"codec": "h264", "height": 1080}

    def test_loose_keys_reach_the_blob_only_while_the_switch_is_on(self, lambda_context):
        off = _shape(_project(_published(loose_blob_index=False), lambda_context))[_NAMESPACE]
        assert "_loose" not in off
        assert "constant bitrate" not in str(off)
        on = _shape(_project(_published(loose_blob_index=True), lambda_context))[_NAMESPACE]
        assert on["_loose"] == {"encoder_note": "constant bitrate"}
        assert on["_loose_text"] == "constant bitrate"
        assert "width" not in on

    def test_a_settings_change_moves_the_switch_on_a_per_file_namespace(self, lambda_context):
        body = {
            "source": "media-lake.schema",
            "detail-type": "BlockSettingsUpdated",
            "detail": {
                "tenant_id": _TENANT,
                "namespace": _NAMESPACE,
                "scope": "representation",
                "publish_seq": 2,
                "loose_blob_index": True,
            },
        }
        event = {"Records": [{"messageId": "m1", "body": json.dumps(body)}]}
        with patch.object(worker, "_repository") as repo:
            repo.set_namespace_loose_blob_index.return_value = True
            worker.handler(event, lambda_context)
        repo.set_namespace_loose_blob_index.assert_called_once_with(
            _TENANT, _NAMESPACE, enabled=True, revision=2
        )
