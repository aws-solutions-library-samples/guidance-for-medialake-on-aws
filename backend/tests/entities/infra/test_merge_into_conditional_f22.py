"""A merge is conditioned on the SURVIVOR still being live at commit time.

Merge A→B and merge B→A submitted concurrently both passed the route's read-side
"target is itself merged" check (each read the other before either wrote), and
both writes landed: A.merged_into=B AND B.merged_into=A — a 2-cycle of tombstones
with no live head. ``EntityRepository.merge_into`` writes the loser's update in a
``TransactWriteItems`` with a ``ConditionCheck`` on the survivor
(``lifecycle_state <> merged``), so exactly one of the pair can commit.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from tests._support.activity import make_test_ctx

TABLE = "test-entities-table"
_TENANT = "t-merge"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", TABLE)


@pytest.fixture
def repo():
    with mock_aws():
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
        import infra.entity_writes as _writes_mod
        import infra.repositories as _repo_mod

        _writes_mod._client_cache = None

        _repo_mod._dynamodb_resource = None
        _repo_mod._dynamodb_client = None
        from infra.repositories import EntityRepository

        r = EntityRepository()
        for eid in ("e-a", "e-b", "e-c"):
            r.create(
                {
                    "tenant_id": _TENANT,
                    "entity_id": eid,
                    "entity_type_id": "person",
                    "name": eid,
                    "status": "active",
                    "lifecycle_state": "candidate",
                },
                ctx=make_test_ctx(),
            )
        yield r


def _merge(repo, loser: str, survivor: str):
    return repo.merge_into(
        _TENANT,
        loser,
        survivor,
        {"lifecycle_state": "merged", "merged_into": survivor},
        ctx=make_test_ctx(),
    )


def test_merge_into_a_live_survivor_lands(repo):
    updated = _merge(repo, "e-a", "e-b")
    assert updated["lifecycle_state"] == "merged"
    assert updated["merged_into"] == "e-b"
    assert repo.get(_TENANT, "e-b")["lifecycle_state"] == "candidate"


def test_opposite_direction_merge_loses_once_the_survivor_is_merged(repo):
    """The second writer read B as live (before A→B committed) — exactly the race.
    Its write must be refused so no tombstone 2-cycle forms."""
    from infra.repositories import MergeTargetMergedError

    _merge(repo, "e-b", "e-a")  # B → A commits first

    with pytest.raises(MergeTargetMergedError) as exc:
        _merge(repo, "e-a", "e-b")  # A → B, with B now a tombstone

    assert exc.value.survivor_id == "e-b"
    # A is untouched and still the live head of the pair.
    a = repo.get(_TENANT, "e-a")
    assert a["lifecycle_state"] == "candidate"
    assert "merged_into" not in a


def test_merge_into_a_missing_survivor_is_refused(repo):
    from domain.write_errors import EntityWriteError

    with pytest.raises(EntityWriteError) as info:
        _merge(repo, "e-a", "e-ghost")
    assert info.value.code == "NOT_FOUND" and info.value.entity_id == "e-ghost"
    assert repo.get(_TENANT, "e-a")["lifecycle_state"] == "candidate"


def test_merging_a_missing_loser_is_none(repo):
    assert _merge(repo, "e-ghost", "e-b") is None


def test_chain_merges_into_the_live_head_are_fine(repo):
    """A→B then C→B: B stays live, both A and C point at it."""
    _merge(repo, "e-a", "e-b")
    _merge(repo, "e-c", "e-b")
    assert repo.get(_TENANT, "e-a")["merged_into"] == "e-b"
    assert repo.get(_TENANT, "e-c")["merged_into"] == "e-b"
    assert repo.get(_TENANT, "e-b")["lifecycle_state"] == "candidate"
