"""The templates deprovision worker — the tenant cascade-erasure subscriber.

Found on a dev account: deleting a QA tenant left its two import jobs, one installed
resource, fifteen lineage items and the import-control row in the imports table, because
nothing subscribed to ``TenantDeletionRequested`` for this domain.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

_TEMPLATES_ROOT = str(Path(__file__).resolve().parents[3] / "src" / "templates")
if _TEMPLATES_ROOT not in sys.path:
    sys.path.insert(0, _TEMPLATES_ROOT)

from templates.domain.import_job import RunParameters  # noqa: E402
from templates.infra.imports_repository import ImportsRepository  # noqa: E402

IMPORTS_TABLE = "test-deprovision-tenant"
TENANT = "tnt_gone"
OTHER = "tnt_stays"


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("TEMPLATE_IMPORTS_TABLE_NAME", IMPORTS_TABLE)
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
    monkeypatch.setenv("ENVIRONMENT", "test")
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
            TableName=IMPORTS_TABLE,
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
        import templates.infra.imports_repository as repo_mod

        previous = repo_mod._dynamodb
        repo_mod._dynamodb = resource
        try:
            yield ImportsRepository(IMPORTS_TABLE, dynamodb_resource=resource)
        finally:
            repo_mod._dynamodb = previous


@pytest.fixture
def published(monkeypatch):
    """Capture the acks the worker publishes instead of putting them on a bus."""
    import templates.workers.deprovision_tenant.handler as module

    events: list = []
    monkeypatch.setattr(module, "publish_event", lambda e: events.append(e) or "evt-1")
    return events


@pytest.fixture
def handler():
    import templates.workers.deprovision_tenant.handler as module

    ctx = MagicMock()
    ctx.function_name = "ml2-dev-templates-deprovision-tenant"
    ctx.memory_limit_in_mb = 512
    ctx.invoked_function_arn = (
        "arn:aws:lambda:us-east-1:123456789012:function:templates-deprovision-tenant"
    )
    ctx.aws_request_id = "test-request-id"
    ctx.get_remaining_time_in_millis.return_value = 30000

    def run(detail: dict):
        return module.handler(
            {
                "source": "media-lake.tenants",
                "detail-type": "TenantDeletionRequested",
                "detail": detail,
            },
            ctx,
        )

    return run


def _seed(repo: ImportsRepository, tenant_id: str, *, jobs: int) -> None:
    """Enough of a tenant's partition to be representative: jobs, the control row the
    first job creates, and lineage + installed-resource items of the shapes the import
    task writes."""
    for i in range(jobs):
        repo.create_job(
            tenant_id=tenant_id,
            run_parameters=RunParameters(
                entry={"plane": "package", "entry_id": f"pkg-{i}", "version": "1.0.0"},
                plan={"resources": [], "levels": []},
            ),
            resource_states={},
            performed_by="u-1",
        )
    table = repo.table
    pk = f"TENANT#{tenant_id}"
    # Enough lineage rows to need more than one 25-item batch write.
    for i in range(30):
        table.put_item(Item={"PK": pk, "SK": f"LINEAGE#pipelines#rt-{i}", "live": True})
    table.put_item(Item={"PK": pk, "SK": "IRES#pipeline:res-a", "state": "live"})
    table.put_item(Item={"PK": pk, "SK": "INSTALL#package#pkg-0", "state": "installed"})


def _count(repo: ImportsRepository, tenant_id: str) -> int:
    page = repo.table.query(
        KeyConditionExpression="PK = :pk",
        ExpressionAttributeValues={":pk": f"TENANT#{tenant_id}"},
        Select="COUNT",
    )
    return int(page["Count"])


def test_it_erases_the_whole_partition_and_acks(repo, published, handler):
    _seed(repo, TENANT, jobs=3)
    before = _count(repo, TENANT)
    assert before > 25  # more than one batch write

    result = handler({"tenant_id": TENANT, "erasure_contract_version": "1"})

    assert result == {"erased": True, "tenant_id": TENANT, "items_deleted": before}
    assert _count(repo, TENANT) == 0
    assert len(published) == 1
    ack = published[0]
    assert ack.domain == "templates"
    assert ack.tenant_id == TENANT
    assert ack.items_deleted == before
    assert ack.erasure_contract_version == "1"


def test_it_touches_no_other_tenant(repo, published, handler):
    _seed(repo, TENANT, jobs=2)
    _seed(repo, OTHER, jobs=2)
    other_before = _count(repo, OTHER)

    handler({"tenant_id": TENANT})

    assert _count(repo, TENANT) == 0
    assert _count(repo, OTHER) == other_before


def test_a_tenant_with_nothing_here_still_acks(repo, published, handler):
    # The verifier waits for every expected domain; a tenant that never imported
    # anything must not leave its deletion unverifiable.
    result = handler({"tenant_id": "tnt_never_imported"})
    assert result["erased"] is True and result["items_deleted"] == 0
    assert published[0].items_deleted == 0


def test_the_default_tenant_is_never_erased(repo, published, handler):
    _seed(repo, "default", jobs=1)
    result = handler({"tenant_id": "default"})
    assert result == {"erased": False, "reason": "default_tenant"}
    assert _count(repo, "default") > 0
    assert published == []


def test_a_missing_tenant_id_erases_nothing(repo, published, handler):
    _seed(repo, TENANT, jobs=1)
    result = handler({})
    assert result == {"erased": False, "reason": "missing_tenant_id"}
    assert _count(repo, TENANT) > 0
    assert published == []
