"""Unit tests for purge_old_events handler."""

from unittest.mock import MagicMock, patch

import pytest

# Pre-import so @patch can resolve the module path
import audit.workers.purge_old_events.handler  # noqa: F401


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AUDIT_TABLE_NAME", "test-audit-table")
    monkeypatch.setenv("AUDIT_DYNAMO_RETENTION_DAYS", "90")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "audit")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "audit")


class TestPurge:
    @patch("audit.workers.purge_old_events.handler._purge_expired_dynamo_records")
    def test_handler_purges_dynamo_records(self, mock_dynamo_purge, lambda_context):
        from audit.workers.purge_old_events.handler import handler

        mock_dynamo_purge.return_value = 5

        handler({}, lambda_context)

        mock_dynamo_purge.assert_called_once()

    @patch("audit.workers.purge_old_events.handler._purge_expired_dynamo_records")
    def test_handler_uses_configured_retention_days(
        self, mock_dynamo_purge, monkeypatch, lambda_context
    ):
        monkeypatch.setenv("AUDIT_DYNAMO_RETENTION_DAYS", "180")
        mock_dynamo_purge.return_value = 0

        from audit.workers.purge_old_events.handler import handler

        handler({}, lambda_context)

        mock_dynamo_purge.assert_called_once()
        dynamo_cutoff_epoch = mock_dynamo_purge.call_args[0][0]
        from datetime import datetime, timedelta

        expected_dynamo = int((datetime.utcnow() - timedelta(days=180)).timestamp())
        # Allow 60s tolerance
        assert abs(dynamo_cutoff_epoch - expected_dynamo) < 60

    @patch("audit.workers.purge_old_events.handler._purge_expired_dynamo_records")
    def test_handler_does_not_call_opensearch(self, mock_dynamo_purge, lambda_context):
        """Verify no OpenSearch interaction — ISM handles index lifecycle."""
        from audit.workers.purge_old_events.handler import handler

        mock_dynamo_purge.return_value = 0

        handler({}, lambda_context)

        # Handler should not reference search_gateway at all
        assert not hasattr(
            audit.workers.purge_old_events.handler, "search_gateway"
        ) or not callable(getattr(audit.workers.purge_old_events.handler, "search_gateway", None))

    @patch("audit.workers.purge_old_events.handler._table")
    def test_purge_expired_dynamo_records_scans_and_deletes(self, mock_table_fn):
        from audit.workers.purge_old_events.handler import _purge_expired_dynamo_records

        mock_table = MagicMock()
        mock_table_fn.return_value = mock_table
        mock_table.scan.return_value = {
            "Items": [
                {"PK": "TENANT#t1", "SK": "AUDIT#evt-1"},
                {"PK": "TENANT#t1", "SK": "AUDIT#evt-2"},
            ]
        }

        deleted = _purge_expired_dynamo_records(1000000)

        assert deleted == 2
        assert mock_table.delete_item.call_count == 2

    @patch("audit.workers.purge_old_events.handler._table")
    def test_purge_expired_dynamo_records_handles_pagination(self, mock_table_fn):
        from audit.workers.purge_old_events.handler import _purge_expired_dynamo_records

        mock_table = MagicMock()
        mock_table_fn.return_value = mock_table
        mock_table.scan.side_effect = [
            {
                "Items": [{"PK": "TENANT#t1", "SK": "AUDIT#evt-1"}],
                "LastEvaluatedKey": {"PK": "TENANT#t1", "SK": "AUDIT#evt-1"},
            },
            {
                "Items": [{"PK": "TENANT#t1", "SK": "AUDIT#evt-2"}],
            },
        ]

        deleted = _purge_expired_dynamo_records(1000000)

        assert deleted == 2
        assert mock_table.scan.call_count == 2


class TestTheKeyNamesMatchTheTable:
    """The audit table's keys are ``PK``/``SK``. Every access path must use those.

    A Moto fixture keyed on lowercase ``pk``/``sk`` would agree with code that uses the
    same wrong names, so the suite would pass while every write against the real table
    failed with ``ValidationException: Missing the key PK``.

    Asserting the literal key names at every call site is crude but it is the property
    that was wrong, and unlike a fixture it cannot quietly agree with the code.
    """

    @staticmethod
    def _sources() -> dict[str, str]:
        from pathlib import Path

        root = Path(__file__).resolve().parents[4] / "src" / "audit"
        return {
            str(path.relative_to(root)): path.read_text()
            for path in root.rglob("*.py")
            if "__pycache__" not in str(path)
        }

    def test_no_audit_module_uses_lowercase_key_attributes(self):
        offenders = []
        for name, source in self._sources().items():
            for pattern in ('"pk"', '"sk"', "begins_with(sk,", "attribute_not_exists(sk)"):
                if pattern in source:
                    offenders.append(f"{name}: {pattern}")
        assert not offenders, (
            "audit modules referencing lowercase DynamoDB key attributes — the table "
            f"is keyed on PK/SK, so these fail at runtime: {offenders}"
        )

    def test_the_writer_uses_the_uppercase_keys(self):
        source = self._sources()["workers/index_audit_events/repositories.py"]
        assert '"PK": f"TENANT#' in source
        assert '"SK": f"AUDIT#' in source
        assert "attribute_not_exists(SK)" in source

    def test_the_erasure_path_uses_the_uppercase_keys(self):
        """Called out separately because this is the path that discharges a data
        deletion obligation: a key-name error there means audit rows survive an erasure
        that reported success."""
        source = self._sources()["workers/deprovision_tenant/handler.py"]
        assert '"KeyConditionExpression": "PK = :pk"' in source
        assert 'Key={"PK": item["PK"], "SK": item["SK"]}' in source
