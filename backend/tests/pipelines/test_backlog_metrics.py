"""Unit tests for infra.backlog_metrics.

Covers:
- _trigger_queue_url prefers the pipeline's recorded trigger-queue ARN
  (naming-scheme independent) and falls back to friendly-aware reconstruction
- buffered_event_count returns int from ApproximateNumberOfMessages
- buffered_event_count returns None when get_queue_attributes raises
- buffered_event_counts returns a dict keyed by pipeline_id
- buffered_event_counts returns {} for empty input
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


@pytest.fixture(autouse=True)
def _patch_env(monkeypatch):
    """Set the env vars used by the reconstruction fallback."""
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("ACCOUNT_ID", "123456789012")


def _import_module():
    """Import backlog_metrics fresh so env vars are picked up."""
    import importlib

    import infra.backlog_metrics as m

    importlib.reload(m)
    return m


# A pipeline whose trigger queue ARN is recorded on the manifest — the
# authoritative, naming-scheme-independent path.
_QUEUE_ARN = "arn:aws:sqs:us-east-1:123456789012:mlake-dev-pipe-My-Pipeline-abc123def456-trigger"


def _pipeline_with_manifest(pipeline_id="p-1", name="My Pipeline"):
    return {
        "pipeline_id": pipeline_id,
        "name": name,
        "resource_manifest": {"sqs_queue_arn": _QUEUE_ARN},
    }


def _pipeline_without_manifest(
    pipeline_id="21e25643-7578-42bb-8cba-ec53258c9ecd", name="My Pipeline"
):
    # No recorded ARN → reconstruction fallback runs.
    return {"pipeline_id": pipeline_id, "name": name}


# ---------------------------------------------------------------------------
# _trigger_queue_url
# ---------------------------------------------------------------------------


class TestTriggerQueueUrl:
    def test_prefers_recorded_manifest_arn(self):
        m = _import_module()
        url = m._trigger_queue_url(_pipeline_with_manifest())
        assert url == (
            "https://sqs.us-east-1.amazonaws.com/123456789012/"
            "mlake-dev-pipe-My-Pipeline-abc123def456-trigger"
        )

    def test_reconstruction_fallback_is_friendly_and_uid_bearing(self):
        m = _import_module()
        url = m._trigger_queue_url(_pipeline_without_manifest())
        name = url.rsplit("/", 1)[-1]
        # Load-bearing head preserved, friendly slug embedded, uid + suffix kept.
        assert name.startswith("mlake-dev-pipe-")
        assert "My-Pipeline" in name
        assert name.endswith("-ec53258c9ecd-trigger")

    def test_returns_none_when_no_id(self):
        m = _import_module()
        assert m._trigger_queue_url({"name": "x"}) is None


# ---------------------------------------------------------------------------
# buffered_event_count
# ---------------------------------------------------------------------------


class TestBufferedEventCount:
    def test_returns_int_from_approximate_number_of_messages(self):
        m = _import_module()
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {
            "Attributes": {"ApproximateNumberOfMessages": "42"}
        }
        assert m.buffered_event_count(sqs, _pipeline_with_manifest()) == 42

    def test_returns_zero_when_queue_is_empty(self):
        m = _import_module()
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {"Attributes": {"ApproximateNumberOfMessages": "0"}}
        assert m.buffered_event_count(sqs, _pipeline_with_manifest()) == 0

    def test_returns_none_when_queue_does_not_exist(self):
        m = _import_module()
        sqs = MagicMock()
        sqs.get_queue_attributes.side_effect = Exception("NonExistentQueue")
        assert m.buffered_event_count(sqs, _pipeline_with_manifest()) is None

    def test_returns_none_on_access_error(self):
        m = _import_module()
        sqs = MagicMock()
        sqs.get_queue_attributes.side_effect = Exception("AccessDenied")
        assert m.buffered_event_count(sqs, _pipeline_with_manifest()) is None

    def test_returns_none_when_attribute_missing(self):
        m = _import_module()
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {}
        assert m.buffered_event_count(sqs, _pipeline_with_manifest()) is None

    def test_returns_none_when_queue_unresolvable(self):
        m = _import_module()
        sqs = MagicMock()
        assert m.buffered_event_count(sqs, {"name": "no id"}) is None
        sqs.get_queue_attributes.assert_not_called()

    def test_calls_correct_queue_url(self):
        m = _import_module()
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {"Attributes": {"ApproximateNumberOfMessages": "5"}}
        m.buffered_event_count(sqs, _pipeline_with_manifest())
        call_args = sqs.get_queue_attributes.call_args
        assert call_args[1]["QueueUrl"] == (
            "https://sqs.us-east-1.amazonaws.com/123456789012/"
            "mlake-dev-pipe-My-Pipeline-abc123def456-trigger"
        )
        assert call_args[1]["AttributeNames"] == ["ApproximateNumberOfMessages"]


# ---------------------------------------------------------------------------
# buffered_event_counts (fan-out)
# ---------------------------------------------------------------------------


class TestBufferedEventCounts:
    def test_empty_input_returns_empty_dict(self):
        m = _import_module()
        sqs = MagicMock()
        assert m.buffered_event_counts(sqs, []) == {}
        sqs.get_queue_attributes.assert_not_called()

    def test_returns_dict_keyed_by_pipeline_id(self):
        m = _import_module()
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {"Attributes": {"ApproximateNumberOfMessages": "7"}}
        pipelines = [
            _pipeline_with_manifest(pipeline_id="a"),
            _pipeline_with_manifest(pipeline_id="b"),
        ]
        result = m.buffered_event_counts(sqs, pipelines)
        assert set(result.keys()) == {"a", "b"}
        assert result["a"] == 7
        assert result["b"] == 7

    def test_single_pipeline(self):
        m = _import_module()
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {
            "Attributes": {"ApproximateNumberOfMessages": "100"}
        }
        result = m.buffered_event_counts(sqs, [_pipeline_with_manifest(pipeline_id="c")])
        assert result == {"c": 100}

    def test_all_failures_returns_dict_of_nones(self):
        m = _import_module()
        sqs = MagicMock()
        sqs.get_queue_attributes.side_effect = Exception("always fails")
        pipelines = [
            _pipeline_with_manifest(pipeline_id="id1"),
            _pipeline_with_manifest(pipeline_id="id2"),
        ]
        result = m.buffered_event_counts(sqs, pipelines)
        assert result == {"id1": None, "id2": None}
