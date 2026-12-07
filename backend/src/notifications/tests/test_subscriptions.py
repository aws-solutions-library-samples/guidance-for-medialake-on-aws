"""SubscriptionRepository tests.

Exercises subscribe/get/unsubscribe/list against moto to verify:
- subscribe returns the stored row (it re-reads through the tenant-scoped key);
- re-subscribing is idempotent and keeps the original created_at;
- subscriptions are scoped per tenant;
- unsubscribe reports whether a row was removed.
"""

from __future__ import annotations

import os

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

import boto3
from moto import mock_aws

from models import SubscriptionTopic
from utils import dynamodb as ddb_mod

TABLE = "test-notifications"
TENANT = "t-1"
OTHER_TENANT = "t-2"
USER = "u-1"


def _make_table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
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
                "IndexName": "TypeIndex",  # infra/stacks/notifications_stack.py
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


class TestSubscriptionRepository:
    @mock_aws
    def test_subscribe_returns_the_stored_row(self):
        _make_table()
        repo = ddb_mod.SubscriptionRepository(table_name=TABLE)

        sub = repo.subscribe(
            user_id=USER, tenant_id=TENANT, topic=SubscriptionTopic.PIPELINE_FAILED
        )

        assert sub.user_id == USER
        assert sub.tenant_id == TENANT
        assert sub.topic == SubscriptionTopic.PIPELINE_FAILED
        assert repo.get(TENANT, USER, SubscriptionTopic.PIPELINE_FAILED) == sub

    @mock_aws
    def test_resubscribe_is_idempotent_and_keeps_created_at(self):
        _make_table()
        repo = ddb_mod.SubscriptionRepository(table_name=TABLE)

        first = repo.subscribe(user_id=USER, tenant_id=TENANT, topic="pipeline.failed")
        second = repo.subscribe(user_id=USER, tenant_id=TENANT, topic="pipeline.failed")

        assert second.created_at == first.created_at
        assert len(repo.list_for_user(TENANT, USER)) == 1

    @mock_aws
    def test_subscriptions_are_tenant_scoped(self):
        _make_table()
        repo = ddb_mod.SubscriptionRepository(table_name=TABLE)

        repo.subscribe(user_id=USER, tenant_id=TENANT, topic="pipeline.failed")

        assert repo.get(OTHER_TENANT, USER, "pipeline.failed") is None
        assert repo.list_for_user(OTHER_TENANT, USER) == []
        assert repo.list_subscribers(TENANT, "pipeline.failed") == [USER]
        assert repo.list_subscribers(OTHER_TENANT, "pipeline.failed") == []

    @mock_aws
    def test_unsubscribe_reports_whether_a_row_was_removed(self):
        _make_table()
        repo = ddb_mod.SubscriptionRepository(table_name=TABLE)
        repo.subscribe(user_id=USER, tenant_id=TENANT, topic="pipeline.failed")

        assert repo.unsubscribe(TENANT, USER, "pipeline.failed") is True
        assert repo.unsubscribe(TENANT, USER, "pipeline.failed") is False
        assert repo.list_for_user(TENANT, USER) == []
