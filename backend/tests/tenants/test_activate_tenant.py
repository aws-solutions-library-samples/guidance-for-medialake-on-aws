"""A created tenant is provisioning until all three content indexes are reconciled."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

TABLE = "test-tenants-activate"
TENANT = "tnt_0123456789abcdef"


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        from infra.repository import TenantRepository

        repository = TenantRepository(TABLE)
        repository.create_tenant({"tenant_id": TENANT, "name": "Example News"})
        yield repository


def _reconciled(family: str, state: str = "active") -> dict[str, Any]:
    return {
        "source": "media-lake.indexes",
        "detail-type": "ContentIndexReconciled",
        "detail": {"tenant_id": TENANT, "family": family, "state": state, "revision": 1},
    }


def _worker():
    from workers.activate_tenant import handler

    return handler


def test_a_created_tenant_is_provisioning(repo) -> None:
    assert repo.get_tenant(TENANT).status == "provisioning"


def test_the_third_family_activates_once(repo) -> None:
    worker = _worker()
    published: list[Any] = []
    with patch.object(worker, "publish_event", side_effect=lambda e: published.append(e) or "id"):
        assert worker.process(_reconciled("assets"), repository=repo) == "waiting"
        assert worker.process(_reconciled("assets"), repository=repo) == "waiting"
        assert worker.process(_reconciled("entities"), repository=repo) == "waiting"
        assert worker.process(_reconciled("vectors"), repository=repo) == "activated"
        assert worker.process(_reconciled("vectors"), repository=repo) == "already-settled"
    assert repo.get_tenant(TENANT).status == "active"
    [event] = published
    assert event.detail_type == "TenantActivated"
    assert event.provisioning_done == ["assets-index", "entities-index", "vectors-index"]


def test_a_run_that_did_not_finish_is_not_a_step(repo) -> None:
    worker = _worker()
    assert (
        worker.process(_reconciled("assets", "refused-capacity"), repository=repo) == "not-active"
    )
    assert repo.get_tenant(TENANT).provisioning_done == set()


def test_activation_is_conditional_on_every_step(repo) -> None:
    repo.record_provisioning_step(TENANT, "assets-index")
    assert (
        repo.activate_if_provisioned(TENANT, frozenset({"assets-index", "entities-index"})) is False
    )
    assert repo.get_tenant(TENANT).status == "provisioning"


def test_an_unpublished_activation_is_retried(repo) -> None:
    worker = _worker()
    with patch.object(worker, "publish_event", return_value=None):
        for family in ("assets", "entities"):
            worker.process(_reconciled(family), repository=repo)
        with pytest.raises(worker.MediaLakeError, match="not published"):
            worker.process(_reconciled("vectors"), repository=repo)


def test_a_failed_record_is_reported(repo, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = _worker()

    def boom(_: Any) -> str:
        raise RuntimeError("throttled")

    monkeypatch.setattr(worker, "process", boom)
    context = MagicMock(function_name="activate-tenant")
    out = worker.handler(
        {"Records": [{"messageId": "m1", "body": json.dumps(_reconciled("assets"))}]}, context
    )
    assert out == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
