"""The store-webhook lifecycle rules that need no AWS."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from connectors.domain import webhook_lifecycle as hooks

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def _record(state: str | None, minutes_ago: float | None = 1, **fields) -> dict:
    record: dict = {"connector_id": "c1", "tenant_id": "t1", **fields}
    if state is not None:
        block: dict = {"state": state, "attempt_id": "a1"}
        if minutes_ago is not None:
            block["requested_at"] = hooks.iso(NOW - timedelta(minutes=minutes_ago))
        record["webhook"] = block
    return record


class TestTransitions:
    @pytest.mark.parametrize("state", ["activating", "deactivating"])
    def test_a_transition_under_ten_minutes_blocks(self, state) -> None:
        assert hooks.transition_in_progress(_record(state, 9.9), NOW)

    @pytest.mark.parametrize("state", ["activating", "deactivating"])
    def test_a_transition_ten_minutes_old_no_longer_blocks(self, state) -> None:
        assert not hooks.transition_in_progress(_record(state, 10), NOW)

    @pytest.mark.parametrize(
        "state", [None, "active", "repairing", "degraded", "activation_failed"]
    )
    def test_nothing_else_blocks(self, state) -> None:
        assert not hooks.transition_in_progress(_record(state), NOW)

    def test_an_attempt_three_minutes_old_may_start_a_run(self) -> None:
        assert not hooks.attempt_expired(_record("activating", 3)["webhook"], NOW)

    def test_an_attempt_five_minutes_old_may_not(self) -> None:
        assert hooks.attempt_expired(_record("activating", 5)["webhook"], NOW)

    def test_an_undated_attempt_never_starts_a_run(self) -> None:
        assert hooks.attempt_expired({"state": "activating"}, NOW)

    def test_timestamps_have_one_width_so_strings_order_as_times(self) -> None:
        whole = hooks.iso(NOW)
        fraction = hooks.iso(NOW + timedelta(microseconds=1))
        assert len(whole) == len(fraction)
        assert whole < fraction
        assert hooks.stale_before(NOW) < hooks.iso(NOW - timedelta(minutes=9))


class TestDeletePath:
    @pytest.mark.parametrize("state", ["activating", "deactivating"])
    def test_a_fresh_transition_refuses(self, state) -> None:
        assert hooks.delete_path(_record(state, 2), NOW) == "refuse"

    @pytest.mark.parametrize("state", ["activating", "deactivating"])
    def test_a_stale_transition_takes_the_webhook_path(self, state) -> None:
        assert hooks.delete_path(_record(state, 10), NOW) == "webhook"

    @pytest.mark.parametrize("state", ["active", "repairing", "degraded"])
    def test_a_committed_webhook_takes_the_webhook_path(self, state) -> None:
        assert hooks.delete_path(_record(state), NOW) == "webhook"

    @pytest.mark.parametrize("state", ["activation_failed", None])
    def test_a_failed_or_absent_webhook_takes_the_plain_delete(self, state) -> None:
        assert hooks.delete_path(_record(state), NOW) == "plain"

    def test_activation_is_possible_without_a_subscription_or_after_a_failure(self) -> None:
        assert hooks.can_activate(_record(None), NOW)
        assert hooks.can_activate(_record("activation_failed"), NOW)
        assert hooks.can_activate(_record("activating", 11), NOW)
        assert not hooks.can_activate(_record("activating", 2), NOW)
        assert not hooks.can_activate(_record("active"), NOW)


class TestRead:
    def test_no_block_reads_nothing(self) -> None:
        assert hooks.read_block(_record(None), None, NOW) is None

    def test_activating_reads_from_the_record_and_pending_is_never_shown(self) -> None:
        block = hooks.read_block(_record("activating", 2), {"state": "pending"}, NOW)
        assert block["state"] == "activating"

    def test_a_stale_activation_reads_as_timed_out(self) -> None:
        block = hooks.read_block(_record("activating", 10), {"state": "pending"}, NOW)
        assert block["state"] == "activation_failed"
        assert block["lastError"] == {
            "code": "WEBHOOK_ACTIVATION_FAILED",
            "reason": "ACTIVATION_TIMED_OUT",
        }

    def test_a_committed_webhook_reads_the_rows_state_and_facts(self) -> None:
        record = _record("active", webhook_endpoint_url="https://hooks.example/h/ep_1")
        row = {
            "state": "degraded",
            "last_error": {"code": "WEBHOOK_WORKER_UNCONFIGURED"},
            "last_delivery_at": "2026-11-10T11:59:00+00:00",
            "paused": True,
        }
        block = hooks.read_block(record, row, NOW)
        assert block["state"] == "degraded"
        assert block["lastError"] == {"code": "WEBHOOK_WORKER_UNCONFIGURED"}
        assert block["endpointUrl"] == "https://hooks.example/h/ep_1"
        assert block["lastDeliveryAt"] == "2026-11-10T11:59:00+00:00"
        assert block["paused"] is True

    def test_a_failed_activation_says_why(self) -> None:
        record = _record("activation_failed")
        record["webhook"]["last_error"] = {
            "code": "WEBHOOK_ACTIVATION_FAILED",
            "reason": "QUEUE_RECENTLY_DELETED",
        }
        block = hooks.read_block(record, None, NOW)
        assert block["state"] == "activation_failed"
        assert block["lastError"]["reason"] == "QUEUE_RECENTLY_DELETED"
        assert "endpointUrl" not in block


class TestQueueAndPolicy:
    @pytest.mark.parametrize(
        ("timeout", "expected"), [(60, 360), (10, 120), (300, 1800), (None, 360), (True, 360)]
    )
    def test_visibility_is_six_times_the_worker_timeout_at_least_120(
        self, timeout, expected
    ) -> None:
        assert hooks.visibility_timeout_seconds(timeout) == expected

    def test_the_key_policy_names_the_two_stable_role_names(self) -> None:
        policy = json.loads(
            hooks.key_secret_policy(
                account_id="123456789012",
                worker_role_name="ml-dev-connector-c0ffee12-role",
                ingress_role_name="ml-dev-webhooks-ingress",
            )
        )
        read, write = policy["Statement"]
        assert read["Effect"] == write["Effect"] == "Deny"
        assert read["Action"] == "secretsmanager:GetSecretValue"
        assert read["Condition"] == {
            "ArnNotLike": {
                "aws:PrincipalArn": [
                    "arn:aws:iam::123456789012:role/ml-dev-connector-c0ffee12-role",
                    "arn:aws:iam::123456789012:role/ml-dev-webhooks-ingress",
                ]
            }
        }
        assert write["Action"] == [
            "secretsmanager:PutSecretValue",
            "secretsmanager:UpdateSecret",
        ]
        assert write["Condition"] == {
            "ArnNotLike": {
                "aws:PrincipalArn": [
                    "arn:aws:iam::123456789012:role/ml-dev-connector-c0ffee12-role"
                ]
            }
        }

    def test_queue_arn_from_its_url(self) -> None:
        assert (
            hooks.queue_arn_from_url(
                "https://sqs.us-east-1.amazonaws.com/123456789012/ml-dev-connector-c1-hooks.fifo"
            )
            == "arn:aws:sqs:us-east-1:123456789012:ml-dev-connector-c1-hooks.fifo"
        )
        assert hooks.queue_arn_from_url("") == ""

    def test_the_delete_snapshot_skips_what_an_attempt_never_created(self) -> None:
        record = _record(
            "activating",
            10,
            lambda_function_name="ml-dev-connector-c1-poll",
            hooks_queue_url="https://sqs.us-east-1.amazonaws.com/1/q.fifo",
        )
        snapshot = hooks.delete_snapshot(
            record, {"webhook_id": "wh-1"}, worker_role_name="ml-dev-connector-c1-role"
        )
        assert snapshot == {
            "tenantId": "t1",
            "connectorId": "c1",
            "webhookId": "wh-1",
            "workerFunctionName": "ml-dev-connector-c1-poll",
            "workerRoleName": "ml-dev-connector-c1-role",
            "hooksQueueUrl": "https://sqs.us-east-1.amazonaws.com/1/q.fifo",
        }
