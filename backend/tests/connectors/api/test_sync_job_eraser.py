"""The sync-job eraser ends a connector's running syncs before it deletes their rows.

A sync running when its tenant is erased owns a per-sync intake Lambda with a reserved
concurrency; left behind it blocks every later sync in the account.
"""

from __future__ import annotations

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from connectors.api import sync_job_eraser as eraser

REGION = "us-east-1"


def _client_error(code: str, op: str = "DeleteFunction") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


class _Lambda:
    def __init__(self, existing: set[str], errors: dict[str, list[str]] | None = None) -> None:
        self.existing = set(existing)
        self.errors = errors or {}
        self.deleted: list[str] = []

    def delete_function(self, FunctionName):  # noqa: N803
        queue = self.errors.get(FunctionName)
        if queue:
            raise _client_error(queue.pop(0))
        if FunctionName not in self.existing:
            raise _client_error("ResourceNotFoundException")
        self.existing.discard(FunctionName)
        self.deleted.append(FunctionName)


class _S3Control:
    def __init__(self, error: str | None = None) -> None:
        self.error = error
        self.cancelled: list[str] = []

    def update_job_status(self, **kwargs):
        if self.error:
            raise _client_error(self.error, "UpdateJobStatus")
        assert kwargs["RequestedJobStatus"] == "Cancelled"
        assert kwargs["AccountId"] == "111122223333"
        self.cancelled.append(kwargs["JobId"])


@pytest.fixture
def jobs(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("SYNC_JOB_TABLE", "sync-jobs")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("ACCOUNT_ID", "111122223333")
    monkeypatch.setattr(eraser.time, "sleep", lambda _s: None)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        table = ddb.create_table(
            TableName="sync-jobs",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "GSI1PK", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "GSI1",
                    "KeySchema": [{"AttributeName": "GSI1PK", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield table


def _job(table, job_id, connector_id, status, **meta):
    table.put_item(
        Item={
            "PK": f"JOB#{job_id}",
            "SK": "INFO",
            "job_id": job_id,
            "connector_id": connector_id,
            "status": status,
            "metadata": meta,
            "GSI1PK": f"CONNECTOR#{connector_id}",
        }
    )
    table.put_item(Item={"PK": f"JOB#{job_id}", "SK": "FAIL#k1"})


def _install(monkeypatch, lam, s3c):
    monkeypatch.setattr(
        eraser.boto3, "client", lambda name, *a, **k: lam if name == "lambda" else s3c
    )


def test_the_derived_name_is_the_one_the_engine_gives(monkeypatch, jobs):
    from connectors.infra import sync_intake

    job_id = "fe81c0be-6604-4be0-9a3b-111111111111"
    assert eraser.intake_name_for(job_id) == sync_intake.function_name("ml", "dev", job_id)
    assert eraser.intake_prefix() == sync_intake.function_name_prefix("ml", "dev")


def test_a_running_sync_is_cancelled_and_its_intake_function_deleted(jobs, monkeypatch):
    named = "ml-dev-sync-intake-aaaaaaaaaaaaaaaa"
    # The engine created this function but had not yet written its name on the row.
    unnamed_job = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    unnamed = eraser.intake_name_for(unnamed_job)
    _job(jobs, "a", "c1", "processing", intake_function=named, batch_job_id="batch-a")
    _job(jobs, unnamed_job, "c1", "discovering")
    _job(jobs, "other", "c2", "processing", intake_function="ml-dev-sync-intake-keepme")
    lam = _Lambda({named, unnamed, "ml-dev-sync-intake-keepme"})
    s3c = _S3Control()
    _install(monkeypatch, lam, s3c)

    out = eraser.handler({"connectorId": "c1"}, None)

    assert sorted(lam.deleted) == sorted([named, unnamed])
    assert s3c.cancelled == ["batch-a"]
    assert out["functions"] == 2
    left = {i["PK"] for i in jobs.scan()["Items"]}
    assert left == {"JOB#other"} and out["deleted"] == 4
    assert "ml-dev-sync-intake-keepme" in lam.existing  # another connector's sync is untouched


def test_the_job_is_marked_cancelled_before_its_function_goes(jobs, monkeypatch):
    """The queue consumer and relay drop work of a cancelled job."""
    _job(jobs, "a", "c1", "processing", intake_function="ml-dev-sync-intake-aaaa")
    seen: list[str] = []

    class Lam(_Lambda):
        def delete_function(self, FunctionName):  # noqa: N803
            seen.append(jobs.get_item(Key={"PK": "JOB#a", "SK": "INFO"})["Item"]["status"])
            return super().delete_function(FunctionName)

    _install(monkeypatch, Lam({"ml-dev-sync-intake-aaaa"}), _S3Control())
    eraser.handler({"connectorId": "c1"}, None)
    assert seen and set(seen) == {"cancelled"}


def test_a_failed_syncs_kept_function_is_released_by_erasure(jobs, monkeypatch):
    _job(jobs, "f", "c1", "failed", intake_function="ml-dev-sync-intake-ffff")
    _job(jobs, "done", "c1", "completed")
    lam = _Lambda({"ml-dev-sync-intake-ffff"})
    _install(monkeypatch, lam, _S3Control())

    eraser.handler({"connectorId": "c1"}, None)

    assert lam.deleted == ["ml-dev-sync-intake-ffff"]


def test_throttling_and_a_function_still_being_created_are_retried(jobs, monkeypatch):
    name = "ml-dev-sync-intake-aaaa"
    _job(jobs, "a", "c1", "processing", intake_function=name)
    lam = _Lambda({name}, {name: ["TooManyRequestsException", "ResourceConflictException"]})
    _install(monkeypatch, lam, _S3Control())

    eraser.handler({"connectorId": "c1"}, None)

    assert lam.deleted == [name]


def test_a_delete_that_keeps_failing_raises_and_keeps_the_rows(jobs, monkeypatch):
    name = "ml-dev-sync-intake-aaaa"
    _job(jobs, "a", "c1", "processing", intake_function=name)
    lam = _Lambda({name}, {name: ["ServiceException"] * 10})
    _install(monkeypatch, lam, _S3Control())

    with pytest.raises(ClientError):
        eraser.handler({"connectorId": "c1"}, None)
    # The rows stay, so the retry finds the job and its function again.
    assert jobs.get_item(Key={"PK": "JOB#a", "SK": "INFO"}).get("Item")


def test_it_is_idempotent_and_a_finished_batch_job_is_fine(jobs, monkeypatch):
    _job(jobs, "a", "c1", "processing", intake_function="ml-dev-sync-intake-aaaa", batch_job_id="b")
    lam = _Lambda(set())  # already deleted by an earlier attempt
    _install(monkeypatch, lam, _S3Control(error="JobStatusException"))

    assert eraser.handler({"connectorId": "c1"}, None) == {"deleted": 2, "functions": 0}
    assert eraser.handler({"connectorId": "c1"}, None) == {"deleted": 0, "functions": 0}


def test_a_batch_job_s3_already_finished_still_lets_the_function_go(jobs, monkeypatch):
    """Live, S3 Control answered a finished job with InvalidRequest "Requested job status
    forbidden": the eraser raised, never acked, and the intake function kept its 300
    reserved concurrency until the next retry 30 minutes later."""
    _job(jobs, "a", "c1", "processing", intake_function="ml-dev-sync-intake-aaaa", batch_job_id="b")
    lam = _Lambda({"ml-dev-sync-intake-aaaa"})

    class _Finished(_S3Control):
        def update_job_status(self, **kwargs):
            raise ClientError(
                {"Error": {"Code": "InvalidRequest", "Message": "Requested job status forbidden"}},
                "UpdateJobStatus",
            )

    _install(monkeypatch, lam, _Finished())
    assert eraser.handler({"connectorId": "c1"}, None) == {"deleted": 2, "functions": 1}
    assert lam.deleted == ["ml-dev-sync-intake-aaaa"]


def test_another_invalid_request_still_raises(jobs, monkeypatch):
    _job(jobs, "a", "c1", "processing", intake_function="ml-dev-sync-intake-aaaa", batch_job_id="b")
    _install(monkeypatch, _Lambda({"ml-dev-sync-intake-aaaa"}), _S3Control(error="InvalidRequest"))
    with pytest.raises(ClientError):
        eraser.handler({"connectorId": "c1"}, None)


def test_only_sync_intake_functions_are_ever_deleted(jobs, monkeypatch):
    _job(jobs, "a", "c1", "failed", intake_function="ml-dev-collections-api")
    lam = _Lambda({"ml-dev-collections-api"})
    _install(monkeypatch, lam, _S3Control())

    with pytest.raises(ValueError):
        eraser.handler({"connectorId": "c1"}, None)
    assert lam.deleted == []


def test_a_worker_sync_is_cancelled_and_deleted_without_touching_any_function(jobs, monkeypatch):
    # A worker sync (engine "worker") has no intake function: none is derived or deleted.
    _job(jobs, "w1", "c1", "processing")
    jobs.update_item(
        Key={"PK": "JOB#w1", "SK": "INFO"},
        UpdateExpression="SET engine = :w",
        ExpressionAttributeValues={":w": "worker"},
    )
    lam = _Lambda(set())
    s3c = _S3Control()
    _install(monkeypatch, lam, s3c)

    out = eraser.handler({"connectorId": "c1"}, None)

    assert lam.deleted == [] and s3c.cancelled == []
    assert out == {"deleted": 2, "functions": 0}
    assert jobs.scan()["Items"] == []
