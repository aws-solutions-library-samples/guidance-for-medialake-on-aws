"""Unit tests for the apply_technical_metadata worker.

Validates that a SourceMediaInfoExtracted event is merged onto the asset's
``technical`` metadata namespace (preserving other namespaces and the asset's
compliance status), that AssetMetadataUpdated is republished, and that
malformed events / missing assets are skipped while genuine failures are
reported as SQS batch item failures.
"""

import json
import os
from unittest.mock import patch

import pytest

# boto3 resource creation (AssetRepository at import time) needs a region.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from domain.events import AssetMetadataUpdated  # noqa: E402
from workers.apply_technical_metadata import handler as worker  # noqa: E402

_TENANT = "t-123"
_ASSET = "a-456"
_TECHNICAL = {
    "general": {"format": "MPEG-4", "duration_seconds": 12.5},
    "video": [{"format": "AVC", "width": 1920, "height": 1080}],
    "audio": [{"format": "AAC", "channels": 2, "sampling_rate": 48000}],
}


def _sqs_event(detail: dict, *, message_id: str = "m1", wrap_envelope: bool = True):
    """Build an SQS event whose record body is an EventBridge envelope."""
    body = (
        {
            "source": "media-lake.nodes",
            "detail-type": "SourceMediaInfoExtracted",
            "detail": detail,
        }
        if wrap_envelope
        else detail
    )
    return {"Records": [{"messageId": message_id, "body": json.dumps(body)}]}


def _detail(**overrides) -> dict:
    detail = {
        "tenant_id": _TENANT,
        "asset_id": _ASSET,
        "namespace": "technical",
        "technical": _TECHNICAL,
        "correlation_id": "corr-1",
    }
    detail.update(overrides)
    return detail


@pytest.fixture
def repo():
    """Patch the module-level AssetRepository with a MagicMock."""
    with patch.object(worker, "_repository") as mock_repo:
        mock_repo.find_meta_core.return_value = {
            "metadata": {"descriptive": {"title": "Clip"}},
            "compliance_status": "compliant",
            "schemas": [{"schema_id": "s1"}],
        }
        mock_repo.update_meta_core.return_value = {}
        mock_repo.get_meta_alias.return_value = None
        mock_repo.advance_meta_alias.return_value = "advanced"
        yield mock_repo


@pytest.fixture
def publish():
    with patch.object(worker, "publish_event") as mock_publish:
        yield mock_publish


def test_happy_path_merges_namespace_and_republishes(repo, publish, lambda_context):
    result = worker.handler(_sqs_event(_detail()), lambda_context)

    assert result == {"batchItemFailures": []}

    repo.find_meta_core.assert_called_once_with(_TENANT, _ASSET)
    # The production alias and this namespace's mirror value move together, and
    # nothing rewrites the whole mirror: other namespaces are never touched.
    repo.update_meta_core.assert_not_called()
    repo.advance_meta_alias.assert_called_once()
    call = repo.advance_meta_alias.call_args
    assert call.args == (_TENANT, _ASSET, "technical")
    assert call.kwargs["slot"] == "production"
    assert call.kwargs["mirror_value"] == _TECHNICAL
    updates = call.kwargs["core_updates"]
    assert "metadata" not in updates
    # audit fields set; compliance status NOT recomputed/clobbered.
    assert updates["updated_by"] == "system:source-media-info"
    assert "updated_at" in updates
    assert "compliance_status" not in updates
    assert "validation_errors" not in updates

    # AssetMetadataUpdated republished for reindexing.
    publish.assert_called_once()
    event = publish.call_args.args[0]
    assert isinstance(event, AssetMetadataUpdated)
    assert event.asset_id == _ASSET
    assert event.tenant_id == _TENANT
    assert event.updated_fields == ["technical"]
    assert event.compliance_status == "compliant"
    assert event.updated_by == "system:source-media-info"


def test_run_provenance_stamped_on_version(repo, publish, lambda_context):
    """Execution_id/node_id from the event land on the MetaVersion."""
    worker.handler(
        _sqs_event(_detail(execution_id="exec-123", node_id="video-media-info")),
        lambda_context,
    )

    repo.put_meta_version.assert_called_once()
    args, _ = repo.put_meta_version.call_args
    tenant_arg, asset_arg, namespace_arg, record = args
    assert (tenant_arg, asset_arg, namespace_arg) == (_TENANT, _ASSET, "technical")
    assert record["created_by_run_id"] == "exec-123"
    assert record["provenance"]["origin"] == "system"
    assert record["provenance"]["actor"] == {"kind": "service", "id": "video-media-info"}
    assert "model_id" not in record
    assert record["created_by"] == "system:source-media-info"
    assert record["value"] == _TECHNICAL
    assert "confidence" not in record  # deterministic probe reports none


def test_event_without_run_identity_still_versions(repo, publish, lambda_context):
    """Legacy events (no execution_id) fall back to principal-only provenance."""
    worker.handler(_sqs_event(_detail()), lambda_context)

    _, _, _, record = repo.put_meta_version.call_args.args
    assert "created_by_run_id" not in record
    assert record["created_by"] == "system:source-media-info"


def test_custom_namespace(repo, publish, lambda_context):
    worker.handler(_sqs_event(_detail(namespace="mediainfo")), lambda_context)
    assert repo.advance_meta_alias.call_args.args[2] == "mediainfo"
    assert publish.call_args.args[0].updated_fields == ["mediainfo"]


def test_detail_unwrapped_body(repo, publish, lambda_context):
    """Body that is already the detail (no EventBridge envelope) still works."""
    result = worker.handler(_sqs_event(_detail(), wrap_envelope=False), lambda_context)
    assert result == {"batchItemFailures": []}
    repo.advance_meta_alias.assert_called_once()


def test_asset_not_found_is_skipped(repo, publish, lambda_context):
    repo.find_meta_core.return_value = None
    result = worker.handler(_sqs_event(_detail()), lambda_context)

    assert result == {"batchItemFailures": []}
    repo.update_meta_core.assert_not_called()
    publish.assert_not_called()


@pytest.mark.parametrize(
    "bad_detail",
    [
        {"tenant_id": "", "asset_id": _ASSET, "technical": _TECHNICAL},
        {"tenant_id": _TENANT, "asset_id": "", "technical": _TECHNICAL},
        {"tenant_id": _TENANT, "asset_id": _ASSET, "technical": "not-an-object"},
        {"tenant_id": _TENANT, "asset_id": _ASSET},  # missing technical
    ],
)
def test_malformed_event_is_skipped(repo, publish, lambda_context, bad_detail):
    result = worker.handler(_sqs_event(bad_detail), lambda_context)

    assert result == {"batchItemFailures": []}
    repo.find_meta_core.assert_not_called()
    repo.update_meta_core.assert_not_called()
    publish.assert_not_called()


def test_repository_error_reported_as_batch_failure(repo, publish, lambda_context):
    repo.advance_meta_alias.side_effect = RuntimeError("dynamo down")
    result = worker.handler(_sqs_event(_detail(), message_id="m-err"), lambda_context)

    assert result == {"batchItemFailures": [{"itemIdentifier": "m-err"}]}
    publish.assert_not_called()


def test_partial_batch_isolates_failures(repo, publish, lambda_context):
    """One bad record fails; the other still succeeds."""

    def find_side_effect(tenant_id, asset_id):
        if asset_id == "boom":
            raise RuntimeError("read error")
        return {"metadata": {}, "compliance_status": "unvalidated"}

    repo.find_meta_core.side_effect = find_side_effect

    event = {
        "Records": [
            {"messageId": "ok", "body": json.dumps({"detail": _detail()})},
            {
                "messageId": "bad",
                "body": json.dumps({"detail": _detail(asset_id="boom")}),
            },
        ]
    }
    result = worker.handler(event, lambda_context)

    assert result["batchItemFailures"] == [{"itemIdentifier": "bad"}]
    # The good record was still applied + republished exactly once.
    assert publish.call_count == 1


def test_oversized_probe_is_dropped_not_retried(repo, publish, lambda_context):
    """Retrying can't shrink the probe, so it is logged and not a batch failure."""
    from domain.metadata_enforcement import MAX_NAMESPACE_VALUE_BYTES

    huge = {"general": {"notes": "x" * MAX_NAMESPACE_VALUE_BYTES}}
    result = worker.handler(_sqs_event(_detail(technical=huge)), lambda_context)

    assert result == {"batchItemFailures": []}
    repo.put_meta_version.assert_not_called()
    repo.advance_meta_alias.assert_not_called()
    repo.update_meta_core.assert_not_called()
    publish.assert_not_called()
