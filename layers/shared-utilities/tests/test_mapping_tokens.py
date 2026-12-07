"""``mapping_tokens``: the per-domain ``PUT _mapping`` bucket.

Covers the bound itself (two concurrent holders per domain, and the third waits), the
lease that frees a slot a killed invocation never released, the release that only the
holder may make, the refusal that returns the FIFO message rather than dropping a mapping,
and the partition the slots live in — not the one a sweep pages over.

moto, because leasing IS a conditional write.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws
from shared_utilities.content_mapping import Family
from shared_utilities.mapping_tokens import (
    MAPPING_TOKENS_PER_DOMAIN,
    MappingTokenBucket,
    MappingTokensBusyError,
    token_partition,
)
from shared_utilities.tenant_index import row_partition

TABLE = "ml-test-assets"


@pytest.fixture
def table():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        dynamodb.create_table(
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
        yield dynamodb.Table(TABLE)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def bucket(table, *, tokens: int = MAPPING_TOKENS_PER_DOMAIN, clock=None, sleep=None, delays=()):
    return MappingTokenBucket(
        TABLE,
        Family.ASSETS,
        tokens=tokens,
        table=table,
        clock=clock or Clock(),
        sleep=sleep or (lambda _seconds: None),
        delays_s=delays,
    )


def test_the_bucket_is_two_per_domain() -> None:
    assert MAPPING_TOKENS_PER_DOMAIN == 2


def test_slots_live_outside_the_row_partition_a_sweep_pages(table) -> None:
    """A sweep queries ``CONTENTINDEX#{family}``; a slot must never appear in that page."""
    assert token_partition(Family.ASSETS) != row_partition(Family.ASSETS)
    with bucket(table).hold():
        pass
    items = table.query(
        KeyConditionExpression="#pk = :pk",
        ExpressionAttributeNames={"#pk": "PK"},
        ExpressionAttributeValues={":pk": row_partition(Family.ASSETS)},
    )["Items"]
    assert items == []


def test_two_holders_fit_and_the_third_is_refused(table) -> None:
    shared = bucket(table)
    with shared.hold() as first, shared.hold() as second:
        assert first != second
        with pytest.raises(MappingTokensBusyError), shared.hold():
            pass


def test_a_released_slot_is_taken_by_the_next_caller(table) -> None:
    shared = bucket(table, tokens=1)
    with shared.hold() as slot:
        assert slot == 0
    with shared.hold() as again:
        assert again == 0


def test_an_expired_lease_frees_itself(table) -> None:
    """A Lambda killed mid-``PUT`` releases nothing; the lease is what brings the slot
    back, so no sweeper is needed."""
    clock = Clock()
    shared = MappingTokenBucket(
        TABLE,
        Family.ASSETS,
        tokens=1,
        lease_seconds=60,
        table=table,
        clock=clock,
        sleep=lambda _seconds: None,
        delays_s=(),
    )
    # Take the slot and abandon it, as a timeout would.
    assert shared._try_slot(0, "killed-invocation") is True
    assert shared._try_slot(0, "next-run") is False
    clock.now += 61
    with shared.hold() as slot:
        assert slot == 0


def test_a_holder_only_releases_its_own_slot(table) -> None:
    """After an expiry takeover, the first holder's release must not free the second's
    slot — that would let a third run in while the second still holds it."""
    clock = Clock()
    shared = MappingTokenBucket(
        TABLE,
        Family.ASSETS,
        tokens=1,
        lease_seconds=10,
        table=table,
        clock=clock,
        sleep=lambda _seconds: None,
        delays_s=(),
    )
    shared._try_slot(0, "first")
    clock.now += 11
    shared._try_slot(0, "second")
    shared._release(0, "first")
    assert shared._try_slot(0, "third") is False


def test_a_refusal_retries_before_it_gives_up(table) -> None:
    waits: list[float] = []
    shared = bucket(table, tokens=1, sleep=waits.append, delays=(0.2, 0.5))
    with shared.hold(), pytest.raises(MappingTokensBusyError), shared.hold():
        pass
    assert len(waits) == 2


def test_a_refusal_is_retryable_so_the_fifo_message_comes_back(table) -> None:
    shared = bucket(table, tokens=1)
    with shared.hold(), pytest.raises(MappingTokensBusyError) as caught, shared.hold():
        pass
    assert caught.value.retryable is True
    assert caught.value.status_code == 503


def test_a_bucket_with_no_slots_is_refused(table) -> None:
    with pytest.raises(MappingTokensBusyError):
        MappingTokenBucket(TABLE, Family.ASSETS, tokens=0, table=table)


def test_the_slot_is_released_even_when_the_body_raises(table) -> None:
    shared = bucket(table, tokens=1)
    with pytest.raises(ValueError, match="mapping refused"), shared.hold():
        raise ValueError("mapping refused")
    with shared.hold() as slot:
        assert slot == 0


def test_each_family_has_its_own_bucket(table) -> None:
    assets = bucket(table, tokens=1)
    entities = MappingTokenBucket(
        TABLE,
        Family.ENTITIES,
        tokens=1,
        table=table,
        clock=Clock(),
        sleep=lambda _seconds: None,
        delays_s=(),
    )
    with assets.hold(), entities.hold():
        pass  # one domain's bound never throttles another's
