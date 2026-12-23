"""Unit tests for the apply_embedded_metadata worker."""

import json
import os
from unittest.mock import patch

import pytest

from shared_utilities.schema_client import (
    CONFIG_TTL_SECONDS,
    BlockArtifact,
    SchemaUnavailableError,
)

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from workers.apply_embedded_metadata import handler as worker  # noqa: E402

_TENANT = "t-123"
_ASSET = "a-456"


def _sqs_event(detail: dict, *, message_id: str = "m1"):
    body = {
        "source": "media-lake.nodes",
        "detail-type": "EmbeddedMetadataExtracted",
        "detail": detail,
    }
    return {"Records": [{"messageId": message_id, "body": json.dumps(body)}]}


def _detail(**overrides) -> dict:
    detail = {
        "tenant_id": _TENANT,
        "asset_id": _ASSET,
        "representation_id": "rep-1",
        "version_id": "ver-1",
        "standards": {
            "exif": {"Image": {"Make": "Canon"}},
            "iptc": {"Caption": "Sunset"},
        },
        "execution_id": "exec-1",
        "node_id": "image-metadata-extract",
        "correlation_id": "corr-1",
    }
    detail.update(overrides)
    return detail


def _video_artifact() -> BlockArtifact:
    return BlockArtifact(
        block_id="blk-video",
        major=1,
        namespace="technical.video",
        compiled_schema={
            "type": "object",
            "properties": {"width": {"type": "integer"}, "height": {"type": "integer"}},
            "x-medialake-capabilities": {
                "blk-video:fld-w": {"name": "width", "sourceTag": "mediainfo:video.width"},
                "blk-video:fld-h": {"name": "height", "sourceTag": "mediainfo:video.height"},
            },
        },
        content_hash="h-video",
        resolved_version="1.2.0",
        schema_status="active",
    )


@pytest.fixture
def schema():
    """The schema service: one per-file block that names two MediaInfo tags."""
    worker._blocks_cache.clear()
    with patch.object(worker, "_schema_client") as client:
        client.list_blocks.return_value = [
            {
                "blockId": "blk-video",
                "namespace": "technical.video",
                "scope": "representation",
                "resolvableMajor": 1,
            }
        ]
        client.block_artifact.return_value = _video_artifact()
        yield client


@pytest.fixture
def events():
    with patch.object(worker, "publish_events") as publish:
        yield publish


@pytest.fixture
def repo(schema, events):
    with patch.object(worker, "_repository") as mock_repo:
        mock_repo.find_meta_core.return_value = {"asset_id": _ASSET}
        yield mock_repo


def test_happy_path_persists_one_block_per_standard(repo, lambda_context):
    result = worker.handler(_sqs_event(_detail()), lambda_context)

    assert result == {"batchItemFailures": []}
    assert repo.replace_embedded_block.call_count == 2

    calls = {c.args[4]["standard"]: c for c in repo.replace_embedded_block.call_args_list}
    assert set(calls) == {"exif", "iptc"}
    tenant, asset, rep, version, meta, parts = calls["exif"].args[:6]
    assert (tenant, asset, rep, version) == (_TENANT, _ASSET, "rep-1", "ver-1")
    assert meta["created_by_run_id"] == "exec-1"
    assert meta["model_id"] == "image-metadata-extract"
    assert parts[0]["fields"][0]["path"] == "Image.Make"


def test_payload_uri_only_event_skips_with_deferral(repo, lambda_context):
    result = worker.handler(
        _sqs_event(_detail(standards=None, payload_uri="s3://bucket/key")), lambda_context
    )

    assert result == {"batchItemFailures": []}
    repo.replace_embedded_block.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        {"tenant_id": ""},
        {"asset_id": ""},
        {"representation_id": ""},
        {"version_id": None},
        {"version_id": ""},
        {"version": 1, "version_id": None},  # legacy integer key only
        {"standards": {}},
        {"standards": "not-a-dict"},
    ],
)
def test_malformed_event_is_skipped(repo, lambda_context, bad):
    result = worker.handler(_sqs_event(_detail(**bad)), lambda_context)

    assert result == {"batchItemFailures": []}
    repo.replace_embedded_block.assert_not_called()


def test_missing_asset_is_skipped(repo, lambda_context):
    repo.find_meta_core.return_value = None

    result = worker.handler(_sqs_event(_detail()), lambda_context)

    assert result == {"batchItemFailures": []}
    repo.replace_embedded_block.assert_not_called()


def test_repository_error_reports_batch_failure(repo, lambda_context):
    repo.replace_embedded_block.side_effect = RuntimeError("dynamo down")

    result = worker.handler(_sqs_event(_detail(), message_id="m-err"), lambda_context)

    assert result == {"batchItemFailures": [{"itemIdentifier": "m-err"}]}


# -- named fields ------------------------------------------------------------------------------

_MEDIAINFO = {"mediainfo": {"video": {"width": 1920, "height": "tall"}, "general": {"x": 1}}}


def test_the_named_fields_ride_on_the_same_row(repo, lambda_context):
    result = worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)

    assert result == {"batchItemFailures": []}
    repo.replace_embedded_block.assert_called_once()
    kwargs = repo.replace_embedded_block.call_args.kwargs
    # One bad value drops one key; the raw tag stays in the parts.
    assert kwargs["named"] == {"technical.video": {"width": 1920}}
    assert kwargs["block_versions"] == {"technical.video": "1.2.0"}
    parts = repo.replace_embedded_block.call_args.args[5]
    assert {f["path"] for f in parts[0]["fields"]} >= {"video.width", "video.height"}


def test_a_standard_no_block_names_has_no_named_fields(repo, lambda_context):
    worker.handler(_sqs_event(_detail()), lambda_context)

    for call in repo.replace_embedded_block.call_args_list:
        assert call.kwargs["named"] == {}


def test_a_re_run_replaces_instead_of_skipping(repo, lambda_context):
    worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)
    worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)

    assert repo.replace_embedded_block.call_count == 2


def test_the_schema_service_being_down_retries_the_event(repo, schema, lambda_context):
    schema.list_blocks.side_effect = SchemaUnavailableError("down")

    result = worker.handler(
        _sqs_event(_detail(standards=_MEDIAINFO), message_id="m-down"), lambda_context
    )

    assert result == {"batchItemFailures": [{"itemIdentifier": "m-down"}]}
    repo.replace_embedded_block.assert_not_called()


def test_two_events_in_a_row_list_the_blocks_once(repo, schema, lambda_context):
    worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)
    worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)

    assert schema.list_blocks.call_count == 1
    assert repo.replace_embedded_block.call_count == 2


def test_the_block_list_is_read_again_after_the_bound(repo, schema, lambda_context):
    now = [1000.0]
    with patch.object(worker, "_clock", lambda: now[0]):
        worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)
        now[0] += CONFIG_TTL_SECONDS - 1
        worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)
        assert schema.list_blocks.call_count == 1
        now[0] += 2
        worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)
        assert schema.list_blocks.call_count == 2


def test_the_block_list_is_held_per_tenant(repo, schema, lambda_context):
    worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)
    worker.handler(_sqs_event(_detail(standards=_MEDIAINFO, tenant_id="t-other")), lambda_context)

    assert schema.list_blocks.call_count == 2


def test_a_failed_read_is_not_held(repo, schema, lambda_context):
    schema.list_blocks.side_effect = [
        SchemaUnavailableError("down"),
        schema.list_blocks.return_value,
    ]
    first = worker.handler(
        _sqs_event(_detail(standards=_MEDIAINFO), message_id="m-1"), lambda_context
    )
    assert first == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}

    schema.list_blocks.side_effect = None
    worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)
    assert repo.replace_embedded_block.call_count == 1


def test_the_source_file_announces_each_written_namespace(repo, events, lambda_context):
    repo.find_meta_core.return_value = {"asset_id": _ASSET, "source_representation_id": "rep-1"}

    worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)

    events.assert_called_once()
    (sent,) = events.call_args.args
    assert [e.namespace for e in sent] == ["technical.video"]
    detail = sent[0]
    assert (detail.detail_type, detail.source) == ("AssetMetadataUpdated", "media-lake.assets")
    assert detail.scope == "asset" and detail.grain == "whole"
    assert detail.versioned is False
    assert detail.resource_id == _ASSET
    assert detail.compliance_status == "unknown"
    assert detail.created_by_run_id == "exec-1"
    assert not hasattr(detail, "created_by")


def test_another_file_is_stored_but_not_announced(repo, events, lambda_context):
    repo.find_meta_core.return_value = {
        "asset_id": _ASSET,
        "source_representation_id": "rep-OTHER",
    }

    worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)

    repo.replace_embedded_block.assert_called_once()
    events.assert_not_called()


def test_an_asset_with_no_pointer_announces_nothing(repo, events, lambda_context):
    worker.handler(_sqs_event(_detail(standards=_MEDIAINFO)), lambda_context)

    events.assert_not_called()


def test_nothing_named_means_nothing_announced(repo, events, lambda_context):
    repo.find_meta_core.return_value = {"asset_id": _ASSET, "source_representation_id": "rep-1"}

    worker.handler(_sqs_event(_detail()), lambda_context)  # exif/iptc: no block names them

    events.assert_not_called()
