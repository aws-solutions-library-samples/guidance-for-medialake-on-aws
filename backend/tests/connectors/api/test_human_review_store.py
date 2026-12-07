"""Human Review store persistence — convergence + guarded transitions."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from connectors.api.repository import ConnectorRepository
from connectors.domain.human_review import build_review_item, review_key

HR_TABLE = "test-human-review"


def _create_hr_table(ddb):
    ddb.create_table(
        TableName=HR_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_hr_table(ddb)
        yield ConnectorRepository(
            connectors_table_name="test-connectors",
            version_table_name="test-versions",
            human_review_table_name=HR_TABLE,
        )


def _item(**overrides):
    base = {
        "tenant_id": "t1",
        "connector_id": "c1",
        "storage_uri": "s3://b/k.mp4",
        "failure_class": "processing",
        "failure_type": "processing",
        "error_code": "ASSET_SERVICE_ERROR",
        "retryability": "retryable",
        "severity": "HIGH",
    }
    base.update(overrides)
    return build_review_item(**base)


class TestConvergence:
    def test_two_upserts_same_key_converge_to_one_item(self, repo):
        repo.upsert_human_review(_item())
        repo.upsert_human_review(_item())
        events = repo.list_human_review_events("t1", "c1", limit=50)
        assert len(events) == 1  # no duplicate — deterministic key converged

    def test_convergence_accumulates_attempt_count_and_history(self, repo):
        repo.upsert_human_review(_item())
        repo.upsert_human_review(_item())
        key = review_key("t1", "c1", "s3://b/k.mp4", "processing")
        got = repo.get_human_review_event("t1", "c1", key["SK"])
        assert got["attempt_count"] == 2
        assert len(got["retry_history"]) == 2
        assert got["status"] == "pending"  # preserved via if_not_exists

    def test_different_object_creates_distinct_item(self, repo):
        repo.upsert_human_review(_item(storage_uri="s3://b/one.mp4"))
        repo.upsert_human_review(_item(storage_uri="s3://b/two.mp4"))
        assert len(repo.list_human_review_events("t1", "c1", limit=50)) == 2


class TestGuardedTransitions:
    def _seed(self, repo):
        repo.upsert_human_review(_item())
        return review_key("t1", "c1", "s3://b/k.mp4", "processing")["SK"]

    def test_pending_to_replaying_allowed(self, repo):
        sk = self._seed(repo)
        result = repo.update_human_review_status("t1", "c1", sk, "replaying", "user-1")
        assert result is not None
        assert result["status"] == "replaying"

    def test_illegal_transition_from_resolved_is_rejected(self, repo):
        sk = self._seed(repo)
        assert repo.update_human_review_status("t1", "c1", sk, "resolved", "user-1") is not None
        # resolved is terminal — a further transition must be rejected (optimistic concurrency)
        assert repo.update_human_review_status("t1", "c1", sk, "replaying", "user-1") is None

    def test_transition_on_missing_item_returns_none(self, repo):
        assert (
            repo.update_human_review_status(
                "t1", "c1", "HUMAN_REVIEW#processing#deadbeef", "replaying", "user-1"
            )
            is None
        )
