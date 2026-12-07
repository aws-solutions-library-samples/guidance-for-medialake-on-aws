"""Tests for typed channels + channel→connections reverse index."""

from __future__ import annotations

import pytest

from transport.channels import Channel, parse_channel

try:
    import boto3
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False

TABLE = "test-connections"


class TestParseChannel:
    def test_parses_domain_scope_id(self):
        assert parse_channel("executions:asset:a1") == Channel("executions", "asset", "a1")

    def test_id_may_contain_colons(self):
        ch = parse_channel("executions:execution:arn:aws:states:x:y")
        assert ch.domain == "executions"
        assert ch.scope == "execution"
        assert ch.id == "arn:aws:states:x:y"

    def test_malformed_returns_none(self):
        assert parse_channel("nope") is None
        assert parse_channel("a:b") is None
        assert parse_channel("a::c") is None


def _create_table():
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
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    return ddb.Table(TABLE)


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestChannelRegistry:
    def _registry(self):
        from transport.registry import ChannelRegistry

        return ChannelRegistry(table=_create_table())

    def test_subscribe_then_fanout_lists_connections(self):
        with mock_aws():
            reg = self._registry()
            reg.subscribe("t1", "executions:execution:e1", "c1")
            reg.subscribe("t1", "executions:execution:e1", "c2")

            conns = reg.list_channel_connections("t1", "executions:execution:e1")
            assert set(conns) == {"c1", "c2"}

    def test_channel_index_is_tenant_scoped(self):
        with mock_aws():
            reg = self._registry()
            reg.subscribe("t1", "executions:asset:a1", "c1")
            reg.subscribe("t2", "executions:asset:a1", "c2")  # same channel, other tenant

            # A fan-out for t1 must never surface t2's connection.
            assert reg.list_channel_connections("t1", "executions:asset:a1") == ["c1"]
            assert reg.list_channel_connections("t2", "executions:asset:a1") == ["c2"]

    def test_unsubscribe_removes_from_fanout(self):
        with mock_aws():
            reg = self._registry()
            reg.subscribe("t1", "executions:execution:e1", "c1")
            reg.unsubscribe("t1", "executions:execution:e1", "c1")
            assert reg.list_channel_connections("t1", "executions:execution:e1") == []

    def test_cleanup_connection_removes_all_subscriptions(self):
        with mock_aws():
            reg = self._registry()
            reg.subscribe("t1", "executions:execution:e1", "c1")
            reg.subscribe("t1", "executions:asset:a1", "c1")

            removed = reg.cleanup_connection("c1")
            assert removed == 2
            assert reg.list_channel_connections("t1", "executions:execution:e1") == []
            assert reg.list_channel_connections("t1", "executions:asset:a1") == []
