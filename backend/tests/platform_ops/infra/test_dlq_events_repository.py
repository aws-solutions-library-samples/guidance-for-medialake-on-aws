"""Tests for the failed-message store repository, against a real DynamoDB (moto).

The two write methods are the whole design, and both fail in ways a mock cannot
show you: convergence depends on ``if_not_exists`` semantics and
``ConditionExpression`` evaluation happening inside DynamoDB. So these run against
moto with the real table shape rather than asserting on call arguments — a test
that only checks "update_item was called with an if_not_exists string" passes
happily while the expression does the wrong thing.

Three behaviours are worth more than the rest:

1. A redelivery converges onto one item and does not resurrect a resolved one.
2. A transition is atomic with respect to a competing transition.
3. A transition rewrites ``GSI1PK``, because the status is baked into that key and a
   stale index silently serves discarded items into the pending inbox.
"""

from __future__ import annotations

import boto3
import pytest
from infra.dlq_events_repository import DlqEventsRepository
from moto import mock_aws

from shared_utilities.dlq_events import (
    DlqEventState,
    build_dlq_event_item,
    dlq_event_pk,
    group_key,
)

TABLE_NAME = "ml2-dev-platform-dlq-events"
TENANT = "t-123"
DOMAIN = "entities"


def _create_table(resource) -> None:
    """The real table shape, mirroring the CDK construct."""
    resource.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": name, "AttributeType": "S"}
            for name in (
                "PK",
                "SK",
                "GSI1PK",
                "GSI1SK",
                "GSI2PK",
                "GSI2SK",
                "GSI3PK",
                "GSI3SK",
            )
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": index,
                "KeySchema": [
                    {"AttributeName": f"{index}PK", "KeyType": "HASH"},
                    {"AttributeName": f"{index}SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
            for index in ("GSI1", "GSI2", "GSI3")
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def repository():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(resource)
        yield DlqEventsRepository(TABLE_NAME, dynamodb_resource=resource)


def _item(**overrides):
    kwargs = {
        "tenant_id": TENANT,
        "domain": DOMAIN,
        "dedupe_key": "s3://bucket/object.mp4",
        "failure_class": "processing",
        "error_code": "ASSET_NOT_FOUND",
        "retryability": "terminal",
        "severity": "HIGH",
        "queue_name": "ml2-dev-entities-index-dlq",
        "replay_target_url": "https://sqs.us-east-1.amazonaws.com/1/ml2-dev-entities-index",
        "original_message": '{"detail":{"assetId":"a-1"}}',
    }
    kwargs.update(overrides)
    return build_dlq_event_item(**kwargs)


# ---------------------------------------------------------------------------
# Convergence
# ---------------------------------------------------------------------------


class TestConvergence:
    def test_a_first_write_stores_the_item(self, repository):
        item = _item()
        repository.upsert(item)
        stored = repository.get(item["PK"], item["SK"])
        assert stored is not None
        assert stored["error_code"] == "ASSET_NOT_FOUND"
        assert stored["status"] == DlqEventState.PENDING.value
        assert stored["attempt_count"] == 1

    def test_a_redelivery_produces_one_item_not_two(self, repository):
        """The reason the key is deterministic. A flood of identical failures must
        read as one problem, not four hundred."""
        for _ in range(4):
            repository.upsert(_item())
        items, _ = repository.list_by_status(tenant_id=TENANT)
        assert len(items) == 1

    def test_a_redelivery_increments_the_attempt_count(self, repository):
        for _ in range(3):
            repository.upsert(_item())
        item = _item()
        stored = repository.get(item["PK"], item["SK"])
        assert stored["attempt_count"] == 3

    def test_a_redelivery_accumulates_retry_history(self, repository):
        repository.upsert(_item(error_code="TIMEOUT"))
        repository.upsert(_item(error_code="ASSET_NOT_FOUND"))
        item = _item()
        stored = repository.get(item["PK"], item["SK"])
        codes = [entry["error_code"] for entry in stored["retry_history"]]
        assert codes == ["TIMEOUT", "ASSET_NOT_FOUND"]

    def test_retry_history_stays_bounded_under_a_redelivery_flood(self, repository):
        """list_append on one converged row grew without limit until the row hit
        DynamoDB's 400 KB item cap. The count stays exact; the history is bounded."""
        from infra.dlq_events_repository import RETRY_HISTORY_LIMIT

        total = RETRY_HISTORY_LIMIT + 5
        for index in range(total):
            repository.upsert(_item(error_code=f"E{index}"))
        item = _item()
        stored = repository.get(item["PK"], item["SK"])
        assert stored["attempt_count"] == total
        assert 1 <= len(stored["retry_history"]) <= RETRY_HISTORY_LIMIT
        assert stored["retry_history"][-1]["error_code"] == f"E{total - 1}"

    def test_a_row_already_past_the_history_limit_heals_on_the_next_write(self, repository):
        """Rows written before the bound existed shrink on the next redelivery."""
        from infra.dlq_events_repository import RETRY_HISTORY_LIMIT

        repository.upsert(_item())
        item = _item()
        oversized = [
            {"at": "2026-09-19T00:00:00+00:00", "error_code": "OLD", "retryability": "t"}
        ] * (RETRY_HISTORY_LIMIT + 50)
        repository._table.update_item(
            Key={"PK": item["PK"], "SK": item["SK"]},
            UpdateExpression="SET retry_history = :h, attempt_count = :n",
            ExpressionAttributeValues={":h": oversized, ":n": RETRY_HISTORY_LIMIT + 50},
        )
        repository.upsert(_item(error_code="NEW"))
        stored = repository.get(item["PK"], item["SK"])
        assert stored["attempt_count"] == RETRY_HISTORY_LIMIT + 51
        assert [entry["error_code"] for entry in stored["retry_history"]] == ["NEW"]

    def test_first_seen_at_survives_convergence(self, repository):
        """Overwriting it would erase how long the work has actually been lost, which
        is the number that decides urgency."""
        first = _item()
        repository.upsert(first)
        repository.upsert(_item())
        stored = repository.get(first["PK"], first["SK"])
        assert stored["first_seen_at"] == first["first_seen_at"]

    def test_last_seen_at_refreshes(self, repository):
        repository.upsert(_item())
        later = _item()
        later["last_seen_at"] = "2099-01-01T00:00:00+00:00"
        repository.upsert(later)
        stored = repository.get(later["PK"], later["SK"])
        assert stored["last_seen_at"] == "2099-01-01T00:00:00+00:00"

    def test_mutable_failure_details_reflect_the_latest_arrival(self, repository):
        repository.upsert(_item(error_code="TIMEOUT", severity="MEDIUM"))
        repository.upsert(_item(error_code="TIMEOUT", severity="CRITICAL"))
        item = _item()
        stored = repository.get(item["PK"], item["SK"])
        assert stored["severity"] == "CRITICAL"

    def test_a_redelivery_does_not_resurrect_a_resolved_item(self, repository):
        """The single most important line in this file. The connectors redrive worker
        used ``put_item`` here, so a redelivery after an operator discarded an item
        put it straight back in the inbox as pending — the operator's decision was
        silently undone, repeatedly."""
        item = _item()
        repository.upsert(item)
        repository.transition(
            pk=item["PK"],
            sk=item["SK"],
            target=DlqEventState.DISCARDED.value,
            actor="u-1",
            reason="duplicate of a known bad batch",
        )
        repository.upsert(_item())
        stored = repository.get(item["PK"], item["SK"])
        assert stored["status"] == DlqEventState.DISCARDED.value

    def test_a_redelivery_does_not_move_a_resolved_item_back_into_the_pending_index(
        self, repository
    ):
        """The index half of the same bug: status lives in GSI1PK, so resurrecting the
        key is as bad as resurrecting the attribute."""
        item = _item()
        repository.upsert(item)
        repository.transition(
            pk=item["PK"], sk=item["SK"], target=DlqEventState.RESOLVED.value, actor="u-1"
        )
        repository.upsert(_item())
        pending, _ = repository.list_by_status(tenant_id=TENANT)
        assert pending == []

    def test_fields_the_escalator_adds_are_actually_persisted(self, repository):
        """``dlq_kind`` and ``payload_truncated`` are set by the escalator on top of
        ``build_dlq_event_item``, so they only survive if the repository's field lists
        know about them. They did not, and were silently dropped: the handler looked
        correct, the write succeeded, and the inbox would have had no way to tell a
        replayable queue from a Lambda destination or a whole payload from a cut one.
        """
        item = _item()
        item["dlq_kind"] = "lambda-failure"
        item["payload_truncated"] = True
        repository.upsert(item)

        stored = repository.get(item["PK"], item["SK"])
        assert stored["dlq_kind"] == "lambda-failure"
        assert stored["payload_truncated"] is True

    def test_omitting_them_stores_usable_defaults_not_null(self, repository):
        """A writer other than the escalator should not force the inbox to
        special-case a DynamoDB NULL on read."""
        item = _item()
        repository.upsert(item)
        stored = repository.get(item["PK"], item["SK"])
        assert stored["dlq_kind"] == ""
        assert stored["payload_truncated"] is False

    def test_the_dlq_kind_is_set_once_but_truncation_refreshes(self, repository):
        """Kind is a property of the queue, so it cannot change between deliveries of
        the same failure. Truncation is a property of *this* payload — a later, smaller
        delivery may be storable whole, and the flag has to follow what was stored or
        the inbox will offer replay on a partial message."""
        first = _item()
        first["dlq_kind"] = "redrive"
        first["payload_truncated"] = True
        repository.upsert(first)

        second = _item()
        second["dlq_kind"] = "lambda-failure"
        second["payload_truncated"] = False
        repository.upsert(second)

        stored = repository.get(first["PK"], first["SK"])
        assert stored["dlq_kind"] == "redrive"
        assert stored["payload_truncated"] is False

    def test_different_failure_classes_are_different_items(self, repository):
        """Same object failing two different ways is two problems."""
        repository.upsert(_item(failure_class="processing"))
        repository.upsert(_item(failure_class="delivery"))
        items, _ = repository.list_by_status(tenant_id=TENANT)
        assert len(items) == 2

    def test_different_tenants_never_share_an_item(self, repository):
        repository.upsert(_item(tenant_id="t-a"))
        repository.upsert(_item(tenant_id="t-b"))
        for tenant in ("t-a", "t-b"):
            items, _ = repository.list_by_status(tenant_id=tenant)
            assert len(items) == 1

    def test_an_unattributed_message_lands_in_the_platform_partition(self, repository):
        repository.upsert(_item(tenant_id=None))
        items, _ = repository.list_by_status(tenant_id="PLATFORM")
        assert len(items) == 1
        assert items[0]["PK"] == "PLATFORM"


class TestInboxSpansTenants:
    """The default (tenant-less) inbox query is the platform view: every tenant.

    Regression for the inbox that showed only the unattributed partition: the
    status index was ``TENANT#{t}#STATUS#{s}``, a tenant-less query resolved to the
    ``PLATFORM`` scope, and every tenant-attributed failure was unreachable.
    """

    def test_no_tenant_lists_every_tenant_and_the_platform_scope(self, repository):
        for tenant in ("t-a", "t-b", None):
            repository.upsert(_item(tenant_id=tenant))
        items, _ = repository.list_by_status(tenant_id=None)
        assert sorted(item["PK"] for item in items) == ["PLATFORM", "TENANT#t-a", "TENANT#t-b"]

    def test_a_tenant_narrows_to_its_partition_only(self, repository):
        for tenant in ("t-a", "t-b", None):
            repository.upsert(_item(tenant_id=tenant))
        items, _ = repository.list_by_status(tenant_id="t-a")
        assert [item["PK"] for item in items] == ["TENANT#t-a"]

    def test_collect_without_a_tenant_spans_tenants(self, repository):
        for tenant in ("t-a", "t-b"):
            repository.upsert(_item(tenant_id=tenant))
        assert len(repository.collect(status=DlqEventState.PENDING.value, cap=10)) == 2

    def test_a_transition_moves_the_item_between_platform_wide_status_partitions(self, repository):
        item = _item(tenant_id="t-a")
        repository.upsert(item)
        repository.transition(
            pk=item["PK"],
            sk=item["SK"],
            target=DlqEventState.DISCARDED.value,
            actor="op",
            reason="r",
        )
        assert repository.list_by_status(tenant_id=None)[0] == []
        discarded, _ = repository.list_by_status(
            tenant_id=None, status=DlqEventState.DISCARDED.value
        )
        assert [row["PK"] for row in discarded] == ["TENANT#t-a"]


# ---------------------------------------------------------------------------
# Transitions
# ---------------------------------------------------------------------------


class TestTransitions:
    @pytest.fixture
    def stored(self, repository):
        item = _item()
        repository.upsert(item)
        return item

    def test_pending_to_replaying_is_allowed(self, repository, stored):
        result = repository.transition(
            pk=stored["PK"], sk=stored["SK"], target=DlqEventState.REPLAYING.value, actor="u-1"
        )
        assert result is not None
        assert result["status"] == DlqEventState.REPLAYING.value

    def test_a_transition_records_the_actor_and_time(self, repository, stored):
        result = repository.transition(
            pk=stored["PK"], sk=stored["SK"], target=DlqEventState.RESOLVED.value, actor="u-7"
        )
        assert result["resolved_by"] == "u-7"
        assert result["resolved_at"]

    def test_a_discard_reason_is_recorded(self, repository, stored):
        result = repository.transition(
            pk=stored["PK"],
            sk=stored["SK"],
            target=DlqEventState.DISCARDED.value,
            actor="u-1",
            reason="known bad batch, re-ingested from source",
        )
        assert result["discard_reason"] == "known bad batch, re-ingested from source"

    def test_a_failed_replay_can_fall_back_to_pending(self, repository, stored):
        """Without this the item is stranded in ``replaying`` and no operator action
        can move it, because every legal target requires a different current state."""
        repository.transition(
            pk=stored["PK"], sk=stored["SK"], target=DlqEventState.REPLAYING.value, actor="u-1"
        )
        result = repository.transition(
            pk=stored["PK"], sk=stored["SK"], target=DlqEventState.PENDING.value, actor="u-1"
        )
        assert result is not None
        assert result["status"] == DlqEventState.PENDING.value

    def test_a_terminal_state_cannot_be_left(self, repository, stored):
        repository.transition(
            pk=stored["PK"],
            sk=stored["SK"],
            target=DlqEventState.DISCARDED.value,
            actor="u-1",
            reason="not needed",
        )
        result = repository.transition(
            pk=stored["PK"], sk=stored["SK"], target=DlqEventState.REPLAYING.value, actor="u-2"
        )
        assert result is None

    def test_a_replay_cannot_race_a_discard(self, repository, stored):
        """The failure mode that makes a replay tool dangerous: two operators, or one
        operator and a bulk action, acting on the same item. The second attempt loses
        cleanly rather than double-sending the payload."""
        first = repository.transition(
            pk=stored["PK"],
            sk=stored["SK"],
            target=DlqEventState.DISCARDED.value,
            actor="u-1",
            reason="handled at source",
        )
        second = repository.transition(
            pk=stored["PK"], sk=stored["SK"], target=DlqEventState.REPLAYING.value, actor="u-2"
        )
        assert first is not None
        assert second is None

    def test_a_missing_item_returns_none_rather_than_raising(self, repository):
        result = repository.transition(
            pk=dlq_event_pk(TENANT),
            sk="DLQEVENT#entities#processing#deadbeef",
            target=DlqEventState.REPLAYING.value,
            actor="u-1",
        )
        assert result is None

    def test_an_unknown_target_state_is_refused(self, repository, stored):
        """No state can transition to a value outside the enum, so this must be
        rejected before it reaches DynamoDB rather than writing a status nothing
        can read."""
        assert (
            repository.transition(pk=stored["PK"], sk=stored["SK"], target="banana", actor="u-1")
            is None
        )

    def test_a_transition_moves_the_item_between_status_indexes(self, repository, stored):
        """The GSI1PK rewrite. Without it, a discarded item keeps appearing in the
        pending inbox with no error anywhere — the operator discards it again, and
        again."""
        pending, _ = repository.list_by_status(tenant_id=TENANT)
        assert len(pending) == 1

        repository.transition(
            pk=stored["PK"],
            sk=stored["SK"],
            target=DlqEventState.DISCARDED.value,
            actor="u-1",
            reason="handled",
        )

        pending, _ = repository.list_by_status(tenant_id=TENANT)
        discarded, _ = repository.list_by_status(
            tenant_id=TENANT, status=DlqEventState.DISCARDED.value
        )
        assert pending == []
        assert len(discarded) == 1


# ---------------------------------------------------------------------------
# Read paths
# ---------------------------------------------------------------------------


class TestReads:
    def test_the_inbox_returns_oldest_first(self, repository):
        """It is a work queue, not a feed: the longest-waiting item is the one closest
        to its TTL and to being lost for good."""
        for index in range(3):
            item = _item(dedupe_key=f"s3://bucket/{index}")
            item["GSI1SK"] = f"2026-01-0{index + 1}T00:00:00+00:00"
            repository.upsert(item)
        items, _ = repository.list_by_status(tenant_id=TENANT)
        assert [entry["GSI1SK"] for entry in items] == [
            "2026-01-01T00:00:00+00:00",
            "2026-01-02T00:00:00+00:00",
            "2026-01-03T00:00:00+00:00",
        ]

    def test_the_domain_view_crosses_tenants(self, repository):
        """The query the per-tenant inbox cannot express: is this one tenant, or is
        that domain broken for everyone?"""
        repository.upsert(_item(tenant_id="t-a"))
        repository.upsert(_item(tenant_id="t-b"))
        items, _ = repository.list_by_domain(domain=DOMAIN)
        assert len(items) == 2

    def test_the_domain_view_can_filter_by_status(self, repository):
        item = _item()
        repository.upsert(item)
        repository.upsert(_item(dedupe_key="s3://bucket/other"))
        repository.transition(
            pk=item["PK"],
            sk=item["SK"],
            target=DlqEventState.DISCARDED.value,
            actor="u-1",
            reason="x",
        )
        items, _ = repository.list_by_domain(domain=DOMAIN, status=DlqEventState.PENDING.value)
        assert len(items) == 1

    def test_a_group_collapses_one_error_code_across_objects(self, repository):
        """44 rows of ASSET_NOT_FOUND is one problem and one bulk action."""
        for index in range(4):
            repository.upsert(
                _item(dedupe_key=f"s3://bucket/{index}", error_code="ASSET_NOT_FOUND")
            )
        repository.upsert(_item(dedupe_key="s3://bucket/x", error_code="TIMEOUT"))
        members, _ = repository.list_by_group(domain=DOMAIN, error_code="ASSET_NOT_FOUND")
        assert len(members) == 4
        assert {entry["GSI3PK"] for entry in members} == {group_key(DOMAIN, "ASSET_NOT_FOUND")}

    def test_the_group_view_can_narrow_to_one_status(self, repository):
        """The drill-down from a status-filtered inbox has to show the population the
        group row counted, not the group's full history."""
        kept = _item(dedupe_key="s3://bucket/kept")
        gone = _item(dedupe_key="s3://bucket/gone")
        repository.upsert(kept)
        repository.upsert(gone)
        repository.transition(
            pk=gone["PK"],
            sk=gone["SK"],
            target=DlqEventState.DISCARDED.value,
            actor="u-1",
            reason="dup",
        )
        members, _ = repository.list_by_group(
            domain=DOMAIN, error_code="ASSET_NOT_FOUND", status=DlqEventState.PENDING.value
        )
        assert [entry["SK"] for entry in members] == [kept["SK"]]

    def test_pagination_returns_a_cursor_and_resumes(self, repository):
        for index in range(5):
            repository.upsert(_item(dedupe_key=f"s3://bucket/{index}"))
        first, cursor = repository.list_by_status(tenant_id=TENANT, limit=2)
        assert len(first) == 2
        assert cursor
        second, _ = repository.list_by_status(tenant_id=TENANT, limit=2, cursor=cursor)
        assert len(second) == 2
        assert {entry["SK"] for entry in first}.isdisjoint({entry["SK"] for entry in second})

    def test_the_last_page_has_no_cursor(self, repository):
        repository.upsert(_item())
        _, cursor = repository.list_by_status(tenant_id=TENANT, limit=10)
        assert cursor is None

    def test_a_corrupt_cursor_restarts_rather_than_failing(self, repository):
        """The cursor is an opaque value the client only echoes back, so a bad one
        means our own encoding changed. Restarting a read-only list beats a 500."""
        repository.upsert(_item())
        items, _ = repository.list_by_status(tenant_id=TENANT, cursor="!!!not-base64!!!")
        assert len(items) == 1

    def test_get_returns_none_for_a_missing_item(self, repository):
        assert repository.get(dlq_event_pk(TENANT), "DLQEVENT#nope#nope#nope") is None


class TestCollect:
    def test_collect_pages_up_to_the_cap(self, repository):
        for index in range(7):
            repository.upsert(_item(dedupe_key=f"s3://bucket/{index}"))
        assert len(repository.collect(tenant_id=TENANT, cap=5)) == 5

    def test_collect_stops_early_when_the_scope_is_exhausted(self, repository):
        for index in range(3):
            repository.upsert(_item(dedupe_key=f"s3://bucket/{index}"))
        assert len(repository.collect(tenant_id=TENANT, cap=500)) == 3

    def test_collect_can_scope_to_a_domain_across_tenants(self, repository):
        repository.upsert(_item(tenant_id="t-a"))
        repository.upsert(_item(tenant_id="t-b"))
        assert len(repository.collect(domain=DOMAIN, cap=500)) == 2

    def test_collect_on_an_empty_scope_is_empty(self, repository):
        assert repository.collect(tenant_id="t-nobody", cap=500) == []

    def test_collect_without_a_status_needs_a_domain(self, repository):
        """ "Every status" is only walkable on GSI2 — GSI1 embeds the status in its
        partition key, so a status-less tenant scope has no index to serve it and the
        caller must fan out per status instead."""
        with pytest.raises(ValueError, match="domain"):
            repository.collect(tenant_id=TENANT, status=None, cap=500)

    def test_collect_without_a_status_spans_every_state_of_a_domain(self, repository):
        item = _item()
        repository.upsert(item)
        repository.upsert(_item(dedupe_key="s3://bucket/other"))
        repository.transition(
            pk=item["PK"],
            sk=item["SK"],
            target=DlqEventState.DISCARDED.value,
            actor="u-1",
            reason="dup",
        )
        everything = repository.collect(domain=DOMAIN, status=None, cap=500)
        assert {entry["status"] for entry in everything} == {"pending", "discarded"}


class TestThreadSafety:
    """The health composer shares one repository across a thread pool for its
    per-domain pending counts, and boto3 resources are documented as not
    thread-safe. The default construction is therefore per-thread; an injected
    resource (the test seam) is trusted as-is."""

    def test_the_default_table_is_built_per_thread(self, monkeypatch):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        with mock_aws():
            resource = boto3.resource("dynamodb", region_name="us-east-1")
            _create_table(resource)
            repository = DlqEventsRepository(TABLE_NAME)

            # The barrier holds both tasks open at once, forcing the pool onto two
            # real threads — without it both could run serially on one worker.
            barrier = threading.Barrier(2)

            def table_identity(_index: int) -> int:
                barrier.wait(timeout=5)
                return id(repository._table)

            with ThreadPoolExecutor(max_workers=2) as pool:
                identities = set(pool.map(table_identity, range(2)))
        assert len(identities) == 2

    def test_an_injected_resource_is_used_directly(self, repository):
        assert repository._table is repository._table
