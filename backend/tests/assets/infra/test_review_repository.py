"""Duplicate-review store repository: listing, tenant-isolation, bounded TTL."""

import boto3
import pytest
from infra.review_repository import DUPLICATE_REVIEW_TTL_DAYS, ReviewRepository
from moto import mock_aws

TABLE = "test-duplicate-review"


def _create_table(ddb):
    return ddb.create_table(
        TableName=TABLE,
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
        _create_table(ddb)
        ReviewRepository._dynamodb = None
        yield ReviewRepository(TABLE)
        ReviewRepository._dynamodb = None


def _candidate(cid: str, created_at: str, *, tenant="t1", status="pending", scope="same_connector"):
    return {
        "candidate_id": cid,
        "created_at": created_at,
        "connector_id": "conn-1",
        "provider": "s3",
        "candidate_uri": f"s3://bucket/{cid}",
        "content_hash": "deadbeef",
        "scope": scope,
        "canonical_asset_id": "ast-canon",
        "status": status,
    }


class TestPutAndTtl:
    def test_put_stamps_bounded_purge_at(self, repo):
        repo.put_candidate("t1", _candidate("drc-1", "2026-07-09T00:00:00Z"))
        got = repo.get_candidate("t1", "drc-1")
        assert got is not None
        # A bounded TTL within the review window is stamped.
        assert "purge_at" in got
        assert int(got["purge_at"]) > 0
        horizon = DUPLICATE_REVIEW_TTL_DAYS * 86_400
        assert int(got["purge_at"]) <= int(__import__("time").time()) + horizon + 5


class TestListCandidates:
    def test_lists_newest_first(self, repo):
        repo.put_candidate("t1", _candidate("drc-old", "2026-07-01T00:00:00Z"))
        repo.put_candidate("t1", _candidate("drc-new", "2026-07-09T00:00:00Z"))
        items, cursor = repo.list_candidates("t1")
        ids = [i["candidate_id"] for i in items]
        assert ids == ["drc-new", "drc-old"]
        assert cursor is None

    def test_tenant_isolated(self, repo):
        repo.put_candidate("t1", _candidate("drc-1", "2026-07-01T00:00:00Z"))
        repo.put_candidate("t2", _candidate("drc-2", "2026-07-01T00:00:00Z", tenant="t2"))
        items, _ = repo.list_candidates("t1")
        assert [i["candidate_id"] for i in items] == ["drc-1"]

    def test_status_filter(self, repo):
        repo.put_candidate("t1", _candidate("drc-p", "2026-07-01T00:00:00Z", status="pending"))
        repo.put_candidate("t1", _candidate("drc-r", "2026-07-02T00:00:00Z", status="resolved"))
        pending, _ = repo.list_candidates("t1", status="pending")
        assert [i["candidate_id"] for i in pending] == ["drc-p"]

    def test_cursor_pagination(self, repo):
        for n in range(3):
            repo.put_candidate("t1", _candidate(f"drc-{n}", f"2026-07-0{n + 1}T00:00:00Z"))
        page1, cursor = repo.list_candidates("t1", limit=2)
        assert len(page1) == 2
        assert cursor is not None
        page2, cursor2 = repo.list_candidates("t1", limit=2, cursor=cursor)
        assert len(page2) == 1
        assert cursor2 is None


class TestUpdateCandidate:
    def test_optimistic_status_guard_rejects_double_resolution(self, repo):
        repo.put_candidate("t1", _candidate("drc-1", "2026-07-01T00:00:00Z"))
        repo.update_candidate(
            "t1",
            "drc-1",
            {"status": "resolved", "resolution": "discarded"},
            expected_status="pending",
        )
        # A second resolution against the now-resolved candidate is rejected.
        with pytest.raises(ValueError):
            repo.update_candidate("t1", "drc-1", {"status": "resolved"}, expected_status="pending")
