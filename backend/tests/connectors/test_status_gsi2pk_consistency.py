"""Regression tests for TC-CN-DATA-001.

Every connector ``status`` writer MUST update ``GSI2PK`` in the same write, using
the single shared key builder (``connectors.domain.keys``), so the status-filtered
GSI2 index can never drift from the ``status`` attribute.

Covers the previously-broken writers: the sync-completion lock release and the
health-transition worker. (The API repository's acquire/release_sync_lock are fixed
in the same change; they import bare ``domain``/``models`` and run only in the Lambda
runtime context, so they're exercised via the live re-run, not import here.)
"""

import os

# Lambda-runtime env that the worker modules read at import time. Set before import.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("EVENT_BUS_NAME", "test-bus")
os.environ.setdefault("CONNECTORS_TABLE", "test-connectors")

from unittest.mock import MagicMock  # noqa: E402

from connectors.domain import keys  # noqa: E402


def test_key_builders_are_canonical():
    assert keys.connector_pk("t1", "c1") == "TENANT#t1#CONNECTOR#c1"
    assert keys.tenant_gsi1pk("t1") == "TENANT#t1"
    assert keys.status_gsi2pk("t1", "syncing") == "TENANT#t1#STATUS#syncing"
    assert keys.status_gsi2pk("t1", "active") == "TENANT#t1#STATUS#active"
    assert keys.status_gsi2pk("t1", "deleted") == "TENANT#t1#STATUS#deleted"
    assert keys.type_gsi3pk("t1", "s3") == "TENANT#t1#TYPE#s3"


def _patch_table(monkeypatch, module):
    """Replace the module's dynamodb resource with a mock; return the table mock."""
    table = MagicMock()
    fake_ddb = MagicMock()
    fake_ddb.Table.return_value = table
    monkeypatch.setattr(module, "dynamodb", fake_ddb)
    monkeypatch.setattr(module, "CONNECTORS_TABLE", "test-connectors")
    return table


def test_health_worker_sets_gsi2pk_on_alarm(monkeypatch):
    from connectors.workers.health import handler as health

    table = _patch_table(monkeypatch, health)
    monkeypatch.setattr(health, "publish_detail", MagicMock(return_value="evt"))

    result = health._process_alarm(
        {
            "AlarmName": "ml-dev-connector-abc-error-alarm",
            "NewStateValue": "ALARM",
            "NewStateReason": "Threshold breached",
            "AlarmDescription": "connector_id=c1,tenant_id=t1",
        }
    )

    assert result["status"] == "updated"
    kwargs = table.update_item.call_args.kwargs
    expr = kwargs["UpdateExpression"]
    assert "GSI2PK = :gsi2pk" in expr
    # Well-formed: any REMOVE clause comes after all SET assignments.
    if "REMOVE" in expr:
        assert expr.index("GSI2PK = :gsi2pk") < expr.index("REMOVE")
    assert kwargs["ExpressionAttributeValues"][":gsi2pk"] == keys.status_gsi2pk("t1", "error")


def test_health_worker_sets_gsi2pk_on_ok_recovery(monkeypatch):
    from connectors.workers.health import handler as health

    table = _patch_table(monkeypatch, health)
    monkeypatch.setattr(health, "publish_detail", MagicMock(return_value="evt"))

    result = health._process_alarm(
        {
            "AlarmName": "ml-dev-connector-abc-error-alarm",
            "NewStateValue": "OK",
            "NewStateReason": "",
            "AlarmDescription": "connector_id=c1,tenant_id=t1",
        }
    )

    assert result["status"] == "updated"
    kwargs = table.update_item.call_args.kwargs
    expr = kwargs["UpdateExpression"]
    assert "GSI2PK = :gsi2pk" in expr
    # OK path REMOVEs status_message — GSI2PK SET must precede the REMOVE clause.
    assert "REMOVE" in expr
    assert expr.index("GSI2PK = :gsi2pk") < expr.index("REMOVE")
    assert kwargs["ExpressionAttributeValues"][":gsi2pk"] == keys.status_gsi2pk("t1", "active")


def test_sync_completion_release_lock_sets_gsi2pk(monkeypatch):
    from connectors.workers.sync.completion import handler as completion

    table = _patch_table(monkeypatch, completion)

    completion._release_sync_lock({"connector_id": "c1", "tenant_id": "t1"})

    kwargs = table.update_item.call_args.kwargs
    expr = kwargs["UpdateExpression"]
    assert "GSI2PK = :gsi2pk" in expr
    assert expr.index("GSI2PK = :gsi2pk") < expr.index("REMOVE")
    assert kwargs["ExpressionAttributeValues"][":gsi2pk"] == keys.status_gsi2pk("t1", "active")
