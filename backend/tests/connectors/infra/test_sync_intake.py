"""Per-sync intake Lambda lifecycle: created at sync start with reserved concurrency,
deleted when the sync succeeds, kept for a retry when it fails."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from connectors.infra import sync_intake


def _settings(**over):
    base = {
        "resource_prefix": "m2",
        "environment": "dev",
        "role_arn": "arn:aws:iam::1:role/m2-dev-sync-intake",
        "code_bucket": "assets-bkt",
        "code_key": "intake.zip",
        "log_group": "/aws/lambda/m2-dev-connector-sync-intake",
        "work_queue_url": "https://sqs/work",
        "job_table": "jobs",
        "reserved_concurrency": 150,
    }
    base.update(over)
    return sync_intake.IntakeSettings(**base)


def test_the_name_is_bounded_and_per_sync():
    name = sync_intake.function_name("m2", "dev", "44732d6d-54df-45ca-bdba-22a5cf1cdb05")
    assert name == "m2-dev-sync-intake-44732d6d54df45ca"
    assert len(name) <= 64
    assert name.startswith(sync_intake.function_name_prefix("m2", "dev"))


def test_create_reserves_concurrency_and_waits_until_active():
    lam = MagicMock()
    lam.create_function.return_value = {"FunctionArn": "arn:fn"}

    arn = sync_intake.create(lam, _settings(), job_id="job-1", connector_id="conn-1", tenant_id="t")

    assert arn == "arn:fn"
    kw = lam.create_function.call_args.kwargs
    assert kw["Code"] == {"S3Bucket": "assets-bkt", "S3Key": "intake.zip"}
    assert kw["Role"] == "arn:aws:iam::1:role/m2-dev-sync-intake"
    assert kw["Handler"] == "handler.handler"
    assert kw["Environment"]["Variables"] == {
        "SYNC_WORK_QUEUE_URL": "https://sqs/work",
        "SYNC_JOB_TABLE": "jobs",
    }
    # One shared log group: a deleted sync leaves no log group behind.
    assert kw["LoggingConfig"]["LogGroup"] == "/aws/lambda/m2-dev-connector-sync-intake"
    assert kw["Tags"]["SyncJobId"] == "job-1"
    assert kw["Tags"]["ManagedBy"] == "medialake-connector-sync"
    lam.put_function_concurrency.assert_called_once_with(
        FunctionName=kw["FunctionName"], ReservedConcurrentExecutions=150
    )
    lam.get_waiter.assert_called_once_with("function_active_v2")


def test_a_reservation_the_account_cannot_give_deletes_the_function_and_says_why():
    lam = MagicMock()
    lam.create_function.return_value = {"FunctionArn": "arn:fn"}
    lam.put_function_concurrency.side_effect = ClientError(
        {
            "Error": {
                "Code": "InvalidParameterValueException",
                "Message": "Specified ReservedConcurrentExecutions for function decreases "
                "account's UnreservedConcurrentExecution below its minimum value of [100].",
            }
        },
        "PutFunctionConcurrency",
    )
    lam.get_account_settings.return_value = {
        "AccountLimit": {"UnreservedConcurrentExecutions": 180}
    }

    with pytest.raises(sync_intake.IntakeUnavailable, match="150.*80 can be reserved"):
        sync_intake.create(lam, _settings(), job_id="job-1", connector_id="c", tenant_id="t")

    lam.delete_function.assert_called_once()


def test_delete_is_idempotent():
    lam = MagicMock()
    lam.delete_function.side_effect = ClientError(
        {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}}, "DeleteFunction"
    )
    assert sync_intake.delete(lam, "m2-dev-sync-intake-x") is False


def test_delete_refuses_a_function_it_did_not_create():
    lam = MagicMock()
    with pytest.raises(ValueError, match="sync-intake"):
        sync_intake.delete(
            lam, "m2-dev-assets-api", prefix=sync_intake.function_name_prefix("m2", "dev")
        )
    lam.delete_function.assert_not_called()


def test_a_failed_syncs_kept_intake_is_found_for_its_connector():
    table = MagicMock()
    table.query.return_value = {
        "Items": [
            {"job_id": "new", "status": "processing", "metadata": {}},
            {
                "job_id": "old",
                "status": "failed",
                "metadata": {
                    "intake_function": "m2-dev-sync-intake-abc",
                    "intake_expires_at": "2099-01-01T00:00:00+00:00",
                },
            },
        ]
    }

    kept = sync_intake.find_kept(table, "conn-1")

    assert kept == ("old", "m2-dev-sync-intake-abc")
    assert table.query.call_args.kwargs["IndexName"] == "GSI1"
