"""The resolver resolves a collection's team owner + additive
sharing maps so OwnerTeamFullAccessPolicy / SharedResourceAccessPolicy can fire.

Uses moto to stand up the collections table and assert the resolver surfaces
``owner_team`` / ``shared_with_users`` / ``shared_with_teams`` and derives the
``authority_scope`` correctly. A row with none of these stays tenant-scoped.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

import resource_attributes as ra
from resource_attributes import FetchStatus

_TABLE = "ml2-dev-collections-epic7-test"


@pytest.fixture()
def collections_table(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("COLLECTIONS_TABLE_NAME", _TABLE)
        # No AUTH_TABLE_NAME → L4 cache is a no-op (keeps the test to one store).
        monkeypatch.delenv("AUTH_TABLE_NAME", raising=False)
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=_TABLE,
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
        yield ddb.Table(_TABLE)


def _put(table, tenant, cid, **attrs):
    item = {
        "PK": f"TENANT#{tenant}#COLLECTION#{cid}",
        "SK": "META#CORE",
        "tenant_id": tenant,
        **attrs,
    }
    table.put_item(Item=item)


def test_team_owned_collection_resolves_owner_team(collections_table):
    _put(collections_table, "default", "c1", owner_team_id="team-x")
    outcome = ra.ResourceAttributeResolver().resolve("collections", "c1", "default")
    assert outcome.status == FetchStatus.RESOLVED
    assert outcome.owner_team == "team-x"
    assert outcome.owner is None
    assert outcome.authority_scope == "owned"  # team owner ⇒ owned


def test_shared_collection_resolves_maps(collections_table):
    _put(
        collections_table,
        "default",
        "c2",
        owner_id="u1",
        shared_with_users=["u5", "u6"],
        shared_with_teams=["team-y"],
    )
    outcome = ra.ResourceAttributeResolver().resolve("collections", "c2", "default")
    assert outcome.status == FetchStatus.RESOLVED
    assert outcome.owner == "u1"
    assert set(outcome.shared_with_users) == {"u5", "u6"}
    assert outcome.shared_with_teams == ["team-y"]
    assert outcome.authority_scope == "owned"


def test_unowned_unshared_collection_is_tenant_scoped(collections_table):
    _put(collections_table, "default", "c3")
    outcome = ra.ResourceAttributeResolver().resolve("collections", "c3", "default")
    assert outcome.status == FetchStatus.RESOLVED
    assert outcome.owner is None and outcome.owner_team is None
    assert outcome.shared_with_users == [] and outcome.shared_with_teams == []
    assert outcome.authority_scope == "tenant"


def test_missing_collection_fails_closed(collections_table):
    outcome = ra.ResourceAttributeResolver().resolve("collections", "does-not-exist", "default")
    assert outcome.is_deny
    assert outcome.status == FetchStatus.DENY_NOT_FOUND
