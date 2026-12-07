"""The connector record's conditional webhook writes, against DynamoDB.

Every write here is a condition, and a condition is only proven by a store that
evaluates it: these run against moto's DynamoDB.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import boto3
import pytest
from moto import mock_aws

from connectors.api.repository import ConnectorRepository, WebhookTransitionRefused
from connectors.domain import webhook_lifecycle as hooks
from connectors.domain.keys import connector_pk

TABLE = "test-connectors"
PK = connector_pk("t1", "c1")
NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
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
        repository = ConnectorRepository(
            connectors_table_name=TABLE, version_table_name="test-versions"
        )
        repository.table = ddb.Table(TABLE)
        yield repository


def _ago(minutes: float = 0, seconds: float = 0) -> str:
    return hooks.iso(NOW - timedelta(minutes=minutes, seconds=seconds))


def _record(repo, webhook: dict | None = None, **fields) -> None:
    item = {"PK": PK, "SK": "INFO", "connector_id": "c1", "tenant_id": "t1", "status": "active"}
    if webhook is not None:
        item["webhook"] = webhook
    item.update(fields)
    repo.table.put_item(Item=item)


def _stored(repo) -> dict | None:
    return repo.table.get_item(Key={"PK": PK, "SK": "INFO"}).get("Item")


def _row(repo, **fields) -> None:
    repo.table.put_item(Item={"PK": PK, "SK": hooks.WEBHOOK_ROW_SK, **fields})


def _stored_row(repo) -> dict | None:
    return repo.table.get_item(Key={"PK": PK, "SK": hooks.WEBHOOK_ROW_SK}).get("Item")


def _activating(**extra) -> dict:
    return {"state": "activating", "attempt_id": "a1", "requested_at": _ago(1), **extra}


class TestTransitionGuard:
    @pytest.mark.parametrize("state", ["activating", "deactivating"])
    def test_a_write_during_a_fresh_transition_is_refused(self, repo, state) -> None:
        _record(repo, {"state": state, "attempt_id": "a1", "requested_at": _ago(2)})
        with pytest.raises(WebhookTransitionRefused):
            repo.update_connector("t1", "c1", {"name": "x"}, "u", webhook_guard=NOW)
        assert "name" not in _stored(repo)

    def test_a_transition_ten_minutes_old_does_not_block(self, repo) -> None:
        _record(repo, {"state": "activating", "attempt_id": "a1", "requested_at": _ago(10)})
        assert repo.update_connector("t1", "c1", {"name": "x"}, "u", webhook_guard=NOW)

    def test_no_block_and_a_committed_block_do_not_block(self, repo) -> None:
        _record(repo)
        assert repo.update_connector("t1", "c1", {"name": "x"}, "u", webhook_guard=NOW)
        _record(repo, {"state": "active", "attempt_id": "a1", "requested_at": _ago(1)})
        assert repo.update_connector("t1", "c1", {"name": "y"}, "u", webhook_guard=NOW)

    def test_a_missing_record_is_none_not_a_transition(self, repo) -> None:
        assert repo.update_connector("t1", "c1", {"name": "x"}, "u", webhook_guard=NOW) is None
        assert _stored(repo) is None

    def test_minting_an_attempt_waits_for_a_fresh_lease_and_removes_it(self, repo) -> None:
        held = {
            "state": "active",
            "attempt_id": "a1",
            "requested_at": _ago(3),
            "run_id": "r1",
            "run_started_at": _ago(1),
        }
        _record(repo, held)
        new = {"state": "deactivating", "attempt_id": "a2", "requested_at": hooks.iso(NOW)}
        with pytest.raises(WebhookTransitionRefused):
            repo.update_connector(
                "t1", "c1", {"webhook": new}, "u", webhook_guard=NOW, mints_webhook_attempt=True
            )
        _record(repo, {**held, "run_started_at": _ago(seconds=331)})
        repo.update_connector(
            "t1", "c1", {"webhook": new}, "u", webhook_guard=NOW, mints_webhook_attempt=True
        )
        assert _stored(repo)["webhook"] == new

    def test_minting_refuses_a_deleted_record(self, repo) -> None:
        _record(repo, status="deleted")
        with pytest.raises(WebhookTransitionRefused):
            repo.update_connector(
                "t1",
                "c1",
                {"webhook": _activating()},
                "u",
                webhook_guard=NOW,
                mints_webhook_attempt=True,
            )


class TestWorkerWrites:
    def test_a_write_for_the_current_attempt_and_run_lands(self, repo) -> None:
        _record(repo, _activating(run_id="r1"))
        assert repo.webhook_worker_update(
            "t1", "c1", attempt_id="a1", run_id="r1", set_fields={"hooks_queue_url": "q"}
        )
        assert _stored(repo)["hooks_queue_url"] == "q"

    @pytest.mark.parametrize(
        ("record", "run_id"),
        [
            ({"status": "deleted", "webhook": _activating(run_id="r1")}, "r1"),
            ({"webhook": _activating(attempt_id="a2", run_id="r1")}, "r1"),
            ({"webhook": _activating(run_id="r2")}, "r1"),
        ],
        ids=["soft-deleted", "newer-attempt", "other-run"],
    )
    def test_a_superseded_write_writes_nothing(self, repo, record, run_id) -> None:
        _record(repo, **record)
        before = _stored(repo)
        assert not repo.webhook_worker_update(
            "t1",
            "c1",
            attempt_id="a1",
            run_id=run_id,
            webhook_set={"state": "activation_failed"},
        )
        assert _stored(repo) == before

    def test_a_write_against_a_missing_item_creates_no_stub(self, repo) -> None:
        assert not repo.webhook_worker_update(
            "t1", "c1", attempt_id="a1", run_id=None, remove_webhook=True
        )
        assert _stored(repo) is None

    def test_removing_the_block_and_its_fields(self, repo) -> None:
        _record(repo, _activating(run_id="r1"), hooks_queue_url="q", webhook_endpoint_id="ep")
        assert repo.webhook_worker_update(
            "t1",
            "c1",
            attempt_id="a1",
            run_id="r1",
            remove_fields=["hooks_queue_url", "webhook_endpoint_id"],
            remove_webhook=True,
        )
        stored = _stored(repo)
        assert "webhook" not in stored
        assert "hooks_queue_url" not in stored
        assert "webhook_endpoint_id" not in stored


class TestLease:
    def test_a_free_lease_is_claimed(self, repo) -> None:
        _record(repo, _activating())
        outcome, _ = repo.claim_webhook_lease(
            "t1", "c1", attempt_id="a1", expected_state="activating", run_id="r1", now=NOW
        )
        assert outcome == "claimed"
        assert _stored(repo)["webhook"]["run_id"] == "r1"

    def test_a_second_run_of_the_same_attempt_finds_it_held(self, repo) -> None:
        _record(repo, _activating(run_id="r1", run_started_at=_ago(1)))
        outcome, holder = repo.claim_webhook_lease(
            "t1", "c1", attempt_id="a1", expected_state="activating", run_id="r2", now=NOW
        )
        assert outcome == "running"
        assert holder["webhook"]["run_id"] == "r1"
        assert _stored(repo)["webhook"]["run_id"] == "r1"

    def test_a_lease_older_than_330_seconds_is_taken_over(self, repo) -> None:
        _record(repo, _activating(run_id="r1", run_started_at=_ago(seconds=331)))
        outcome, _ = repo.claim_webhook_lease(
            "t1", "c1", attempt_id="a1", expected_state="activating", run_id="r2", now=NOW
        )
        assert outcome == "claimed"
        assert _stored(repo)["webhook"]["run_id"] == "r2"

    @pytest.mark.parametrize(
        "record",
        [
            {"webhook": _activating(attempt_id="a2")},
            {"webhook": _activating(state="deactivating")},
            {"status": "deleted", "webhook": _activating()},
        ],
        ids=["newer-attempt", "other-state", "deleted"],
    )
    def test_anything_else_is_superseded(self, repo, record) -> None:
        _record(repo, **record)
        outcome, _ = repo.claim_webhook_lease(
            "t1", "c1", attempt_id="a1", expected_state="activating", run_id="r1", now=NOW
        )
        assert outcome == "superseded"

    def test_only_the_holder_releases_it(self, repo) -> None:
        _record(repo, _activating(run_id="r1", run_started_at=_ago(1)))
        assert not repo.release_webhook_lease("t1", "c1", run_id="r2")
        assert _stored(repo)["webhook"]["run_id"] == "r1"
        assert repo.release_webhook_lease("t1", "c1", run_id="r1")
        assert "run_id" not in _stored(repo)["webhook"]
        assert "run_started_at" not in _stored(repo)["webhook"]

    def test_releasing_after_the_block_was_removed_is_not_an_error(self, repo) -> None:
        _record(repo)
        assert not repo.release_webhook_lease("t1", "c1", run_id="r1")


class TestCommit:
    def test_the_commit_moves_both_rows_together(self, repo) -> None:
        _record(repo, _activating(run_id="r1", last_error={"code": "X"}))
        _row(repo, state="pending", webhook_id="wh-1")
        assert repo.commit_webhook_activation(
            "t1", "c1", attempt_id="a1", run_id="r1", webhook_id="wh-1"
        )
        assert _stored(repo)["webhook"]["state"] == "active"
        assert "last_error" not in _stored(repo)["webhook"]
        assert _stored_row(repo)["state"] == "active"

    @pytest.mark.parametrize(
        ("record", "row"),
        [
            (_activating(run_id="r1"), {"state": "pending", "webhook_id": "wh-other"}),
            (_activating(run_id="r1"), {"state": "active", "webhook_id": "wh-1"}),
            (_activating(run_id="r2"), {"state": "pending", "webhook_id": "wh-1"}),
            (_activating(attempt_id="a2", run_id="r1"), {"state": "pending", "webhook_id": "wh-1"}),
        ],
        ids=["other-webhook", "row-not-pending", "other-run", "newer-attempt"],
    )
    def test_a_refused_commit_writes_neither_row(self, repo, record, row) -> None:
        _record(repo, record)
        _row(repo, **row)
        assert not repo.commit_webhook_activation(
            "t1", "c1", attempt_id="a1", run_id="r1", webhook_id="wh-1"
        )
        assert _stored(repo)["webhook"]["state"] == "activating"
        assert _stored_row(repo)["state"] == row["state"]

    def test_a_commit_against_a_soft_deleted_record_is_refused(self, repo) -> None:
        _record(repo, _activating(run_id="r1"), status="deleted")
        _row(repo, state="pending", webhook_id="wh-1")
        assert not repo.commit_webhook_activation(
            "t1", "c1", attempt_id="a1", run_id="r1", webhook_id="wh-1"
        )
        assert _stored_row(repo)["state"] == "pending"


class TestDeactivation:
    def _block(self) -> dict:
        return {
            "state": "deactivating",
            "reason": "mode_switch",
            "attempt_id": "a2",
            "requested_at": hooks.iso(NOW),
        }

    def test_the_record_and_the_row_go_deactivating_together(self, repo) -> None:
        _record(repo, {"state": "active", "attempt_id": "a1", "requested_at": _ago(30)})
        _row(repo, state="active", webhook_id="wh-1")
        written = repo.begin_webhook_deactivation(
            "t1", "c1", {"webhook": self._block()}, "u", now=NOW, row_exists=True
        )
        assert written["webhook"]["state"] == "deactivating"
        assert _stored_row(repo)["state"] == "deactivating"

    def test_a_fresh_transition_cancels_it_with_nothing_changed(self, repo) -> None:
        _record(repo, _activating())
        _row(repo, state="pending", webhook_id="wh-1")
        with pytest.raises(WebhookTransitionRefused):
            repo.begin_webhook_deactivation(
                "t1", "c1", {"webhook": self._block()}, "u", now=NOW, row_exists=True
            )
        assert _stored(repo)["webhook"]["state"] == "activating"
        assert _stored_row(repo)["state"] == "pending"

    def test_a_stale_transition_may_be_deactivated(self, repo) -> None:
        _record(repo, {"state": "activating", "attempt_id": "a1", "requested_at": _ago(11)})
        _row(repo, state="pending", webhook_id="wh-1")
        repo.begin_webhook_deactivation(
            "t1", "c1", {"webhook": self._block()}, "u", now=NOW, row_exists=True
        )
        assert _stored(repo)["webhook"]["attempt_id"] == "a2"
        assert _stored_row(repo)["state"] == "deactivating"

    def test_a_fresh_lease_cancels_it(self, repo) -> None:
        _record(
            repo,
            {
                "state": "active",
                "attempt_id": "a1",
                "requested_at": _ago(1),
                "run_id": "r1",
                "run_started_at": _ago(seconds=20),
            },
        )
        with pytest.raises(WebhookTransitionRefused):
            repo.begin_webhook_deactivation(
                "t1", "c1", {"webhook": self._block()}, "u", now=NOW, row_exists=False
            )

    def test_a_missing_row_is_not_created(self, repo) -> None:
        _record(repo, {"state": "degraded", "attempt_id": "a1", "requested_at": _ago(30)})
        repo.begin_webhook_deactivation(
            "t1", "c1", {"webhook": self._block()}, "u", now=NOW, row_exists=False
        )
        assert _stored_row(repo) is None

    def test_the_row_is_read_and_deleted(self, repo) -> None:
        _row(repo, state="active", webhook_id="wh-1")
        assert repo.get_webhook_row("t1", "c1") == {"state": "active", "webhook_id": "wh-1"}
        repo.delete_webhook_row("t1", "c1")
        assert repo.get_webhook_row("t1", "c1") is None
