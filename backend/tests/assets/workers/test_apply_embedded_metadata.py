"""Unit tests for the apply_embedded_metadata worker."""

import json
import os
from unittest.mock import patch

import pytest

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


@pytest.fixture
def repo():
    with patch.object(worker, "_repository") as mock_repo:
        mock_repo.find_meta_core.return_value = {"asset_id": _ASSET}
        mock_repo.put_embedded_block.return_value = True
        yield mock_repo


def test_happy_path_persists_one_block_per_standard(repo, lambda_context):
    result = worker.handler(_sqs_event(_detail()), lambda_context)

    assert result == {"batchItemFailures": []}
    assert repo.put_embedded_block.call_count == 2

    calls = {c.args[4]["standard"]: c for c in repo.put_embedded_block.call_args_list}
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
    repo.put_embedded_block.assert_not_called()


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
    repo.put_embedded_block.assert_not_called()


def test_missing_asset_is_skipped(repo, lambda_context):
    repo.find_meta_core.return_value = None

    result = worker.handler(_sqs_event(_detail()), lambda_context)

    assert result == {"batchItemFailures": []}
    repo.put_embedded_block.assert_not_called()


def test_repository_error_reports_batch_failure(repo, lambda_context):
    repo.put_embedded_block.side_effect = RuntimeError("dynamo down")

    result = worker.handler(_sqs_event(_detail(), message_id="m-err"), lambda_context)

    assert result == {"batchItemFailures": [{"itemIdentifier": "m-err"}]}
