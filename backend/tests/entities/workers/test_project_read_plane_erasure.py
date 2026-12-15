"""The read-plane projector and a tenant whose entities index erasure has removed.

The Indexes domain deletes ``entities_{t}`` only after the entities erasure has
acknowledged, and that erasure flips the tenant's lifecycle row to ``deleted`` first. An
event that still reaches the projector afterwards finds no index; for a tenant whose
lifecycle row says ``deleted`` that is dropped at INFO, never retried into an ERROR. A
missing index for any other tenant is a real fault and still fails the record.
"""

import json
import logging
from unittest.mock import patch

import pytest

_TENANT = "tnt_0123456789abcdef"


class IndexNotFound(Exception):
    """What OpenSearch raises for a write to a missing index."""

    status_code = 404
    error = "index_not_found_exception"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def repository():
    with patch("workers.project_read_plane.logic._repository") as mock:
        mock.get_relationship.return_value = None
        yield mock


@pytest.fixture
def gateway():
    with patch("workers.project_read_plane.logic.search_gateway") as mock:
        mock.delete_relationship.side_effect = IndexNotFound("no such index [entities_x_write]")
        yield mock


def _event() -> dict:
    envelope = {
        "id": "evt-1",
        "detail-type": "RelationshipDeleted",
        "detail": {"tenant_id": _TENANT, "relationship_id": "rel-1"},
    }
    return {
        "Records": [
            {
                "messageId": "m-1",
                "body": json.dumps(envelope),
                "receiptHandle": "h-1",
                "eventSource": "aws:sqs",
            }
        ]
    }


def test_a_missing_index_for_an_erased_tenant_is_dropped_quietly(
    repository, gateway, lambda_context, caplog
):
    from workers.project_read_plane.handler import handler

    repository.tenant_erasing.return_value = True
    with caplog.at_level(logging.INFO):
        result = handler(_event(), lambda_context)
    assert result["batchItemFailures"] == []
    repository.tenant_erasing.assert_called_once_with(_TENANT)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_missing_index_for_a_live_tenant_still_fails_the_record(
    repository, gateway, lambda_context
):
    from aws_lambda_powertools.utilities.batch.exceptions import BatchProcessingError
    from workers.project_read_plane.handler import handler

    repository.tenant_erasing.return_value = False
    # Every record of the batch failed: Powertools raises, which is the alarm path.
    with pytest.raises(BatchProcessingError):
        handler(_event(), lambda_context)


def test_another_failure_for_an_erased_tenant_still_fails_the_record(
    repository, gateway, lambda_context
):
    from aws_lambda_powertools.utilities.batch.exceptions import BatchProcessingError
    from workers.project_read_plane.handler import handler

    repository.tenant_erasing.return_value = True
    gateway.delete_relationship.side_effect = RuntimeError("cluster unavailable")
    with pytest.raises(BatchProcessingError):
        handler(_event(), lambda_context)
