"""Worker self-contained Human Review writer."""

from unittest.mock import MagicMock

import pytest
from src import failure_store


class TestTerminalClassification:
    @pytest.mark.parametrize(
        "code",
        [
            "ACCESS_DENIED",
            "BUCKET_ACCESS_DENIED",
            "VALIDATION_ERROR",
            "UNRESOLVABLE_CLASSIFICATION",
        ],
    )
    def test_terminal_codes(self, code):
        assert failure_store.is_terminal(code) is True

    @pytest.mark.parametrize(
        "code", ["THROTTLED", "ASSET_SERVICE_ERROR", "TIMEOUT", "", None, "WEIRD"]
    )
    def test_non_terminal_codes(self, code):
        assert failure_store.is_terminal(code) is False


class TestDeterministicKey:
    def test_key_matches_domain_shape(self):
        key = failure_store.review_key("t1", "c1", "s3://b/k", "processing")
        assert key["PK"] == "TENANT#t1#CONNECTOR#c1"
        assert key["SK"].startswith("HUMAN_REVIEW#processing#")

    def test_same_inputs_same_key(self):
        a = failure_store.review_key("t1", "c1", "s3://b/k", "delivery")
        b = failure_store.review_key("t1", "c1", "s3://b/k", "delivery")
        assert a == b


class TestWriteTerminalFailure:
    def test_writes_deterministic_item(self, monkeypatch):
        monkeypatch.setenv("HUMAN_REVIEW_TABLE", "hr-table")
        table = MagicMock()
        ddb = MagicMock()
        ddb.Table.return_value = table

        ok = failure_store.write_terminal_failure(
            tenant_id="t1",
            connector_id="c1",
            storage_uri="s3://b/k.mp4",
            error_code="ACCESS_DENIED",
            dynamodb_resource=ddb,
        )
        assert ok is True
        ddb.Table.assert_called_once_with("hr-table")
        item = table.put_item.call_args.kwargs["Item"]
        assert item["PK"] == "TENANT#t1#CONNECTOR#c1"
        assert item["SK"].startswith(
            "HUMAN_REVIEW#delivery#"
        )  # ACCESS_DENIED -> delivery
        assert item["status"] == "pending"
        assert item["retryability"] == "terminal"
        assert item["origin"] == "realtime"
        assert item["source_dlq"] == "WORKER_DIRECT"

    def test_raises_when_no_table_configured(self, monkeypatch):
        monkeypatch.delenv("HUMAN_REVIEW_TABLE", raising=False)
        with pytest.raises(RuntimeError, match="HUMAN_REVIEW_TABLE"):
            failure_store.write_terminal_failure(
                tenant_id="t1",
                connector_id="c1",
                storage_uri="s3://b/k",
                error_code="VALIDATION_ERROR",
            )
