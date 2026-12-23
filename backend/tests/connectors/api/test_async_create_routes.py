"""The routes of asynchronous creation: the 202, the idempotent create, the retry route,
the refusals while a run is in progress and the stalled-run sweep."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from connectors.domain import provisioning as run_state
from tests.connectors.api.test_create_connector_generic_path import (  # noqa: F401
    S3_BODY,
    _create,
    _error,
    route,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class TestCreate:
    def test_a_create_answers_202_with_the_connector_provisioning(self, route) -> None:  # noqa: F811
        route.module._to_detail = lambda item: {
            "connectorId": item["connector_id"],
            "status": item["status"],
            "provisioning": run_state.wire(item),
        }

        response = _create(route, S3_BODY)

        assert response.status_code == 202
        body = json.loads(response.body)["data"]
        assert body["status"] == "provisioning"
        assert body["provisioning"]["state"] == "running"
        assert body["provisioning"]["stepKey"] == "record"
        assert body["provisioning"]["totalSteps"] == 14
        keys = body["provisioning"]["stepKeys"]
        assert len(keys) == 14 and keys[0] == "record" and keys[-1] == "finish"
        assert keys[0] == body["provisioning"]["stepKey"]
        assert "ingestion_queue" in keys and "queue_worker_function" in keys

    def test_the_same_idempotency_key_returns_the_first_answer(self, route) -> None:  # noqa: F811
        """A client that timed out and sent the create again gets the record it already
        made (the first 202 body), not a second record or an overlap refusal."""
        answers: dict = {}

        class Store:
            """The idempotency store's contract: first answer wins for a key."""

            def get_idempotency_key(self):
                return "tenant-test#key-1"

            def check_and_store(self, key, response):
                return answers.get(key)

            def store_response(self, key, response):
                answers[key] = response

        route.module.idempotency = Store()
        route.module._to_detail = lambda item: {
            "connectorId": "connector-1",
            "status": "provisioning",
        }

        first = _create(route, S3_BODY)
        second = _create(route, S3_BODY)

        assert first.status_code == second.status_code == 202
        assert json.loads(second.body)["data"] == json.loads(first.body)["data"]
        route.repository.create_connector.assert_called_once()
        route.dispatch.assert_called_once()


class TestRetry:
    FAILED = {
        "connector_id": "c-1",
        "tenant_id": "tenant-test",
        "connector_type": "s3",
        "status": "error",
        "updated_at": "2026-12-01T12:00:00+00:00",
        "provisioning": run_state.block(
            state=run_state.FAILED,
            step=4,
            total=15,
            step_key="queue_worker_role",
            started_at="2026-12-01T11:50:00+00:00",
            updated_at="2026-12-01T11:55:00+00:00",
            run_id="old",
            error={"code": "PROVISIONING_FAILED", "message": "m"},
        ),
    }

    def _retry(self, route, record):  # noqa: F811
        route.repository.get_connector.return_value = record
        route.repository.update_connector.side_effect = lambda t, c, updates, u, **kw: {
            **record,
            **{k: v for k, v in updates.items() if v is not None},
        }
        route.handler._to_detail = MagicMock(
            side_effect=lambda item: {
                "status": item["status"],
                "provisioning": item["provisioning"],
            }
        )
        return route.module.retry_provisioning("c-1")

    def _running(self, updated_at: str) -> dict:
        record = {**self.FAILED, "status": "provisioning"}
        record["provisioning"] = {
            **record["provisioning"],
            "state": "running",
            "updated_at": updated_at,
        }
        return record

    def test_a_failed_run_is_started_again_with_a_new_run(self, route) -> None:  # noqa: F811
        response = self._retry(route, copy.deepcopy(self.FAILED))

        assert response.status_code == 202
        args = route.repository.update_connector.call_args
        updates = args.args[2]
        assert updates["status"] == "provisioning"
        assert updates["status_message"] is None
        block = updates["provisioning"]
        assert (block["state"], block["step"], block["step_key"]) == ("running", 1, "record")
        assert block["run_id"] and block["run_id"] != "old"
        assert len(block["step_keys"]) == block["total_steps"] == 14
        assert args.kwargs["expected_updated_at"] == self.FAILED["updated_at"]
        route.dispatch.assert_called_once()

    def test_a_run_in_progress_is_refused(self, route) -> None:  # noqa: F811
        response = self._retry(route, self._running(datetime.now(UTC).isoformat()))

        assert response.status_code == 409
        assert _error(response)["code"] == "CONNECTOR_PROVISIONING"
        route.dispatch.assert_not_called()

    def test_a_stalled_run_can_be_retried_before_the_sweep_reaches_it(self, route) -> None:  # noqa: F811
        assert self._retry(route, self._running("2020-01-01T00:00:00+00:00")).status_code == 202

    def test_a_connector_with_a_worker_is_refused(self, route) -> None:  # noqa: F811
        response = self._retry(route, {**self.FAILED, "lambda_function_name": "fn"})

        assert response.status_code == 409
        assert _error(response)["code"] == "ALREADY_PROVISIONED"

    def test_a_lost_race_is_a_conflict(self, route) -> None:  # noqa: F811
        route.repository.get_connector.return_value = copy.deepcopy(self.FAILED)
        route.repository.update_connector.return_value = None

        response = route.module.retry_provisioning("c-1")

        assert response.status_code == 409
        assert _error(response)["code"] == "CONNECTOR_PROVISIONING"

    def test_an_unknown_connector_is_a_404(self, route) -> None:  # noqa: F811
        from shared_utilities.exceptions import NotFoundError

        route.repository.get_connector.return_value = None
        with pytest.raises(NotFoundError):
            route.module.retry_provisioning("c-1")


class TestGuard:
    """409 ``CONNECTOR_PROVISIONING`` while the status is ``provisioning``."""

    def test_a_provisioning_connector_is_refused(self) -> None:
        from provisioning_guard import refuse_while_provisioning

        with patch("provisioning_guard.error_response") as refuse:
            refuse_while_provisioning({"status": "provisioning"})
        assert refuse.call_args.args[:2] == (409, "CONNECTOR_PROVISIONING")

    @pytest.mark.parametrize("status", ["active", "inactive", "error", "syncing"])
    def test_every_other_status_is_left_alone(self, status) -> None:
        from provisioning_guard import refuse_while_provisioning

        assert refuse_while_provisioning({"status": status}) is None
        assert refuse_while_provisioning(None) is None

    def _provisioning_record(self) -> dict:
        return {
            "connector_id": "connector-1",
            "tenant_id": "tenant-test",
            "connector_type": "s3",
            "status": "provisioning",
        }

    def test_the_settings_route_refuses(self, route) -> None:  # noqa: F811
        route.repository.get_connector.return_value = self._provisioning_record()
        route.handler.app.current_event = SimpleNamespace(json_body={"name": "New"})

        response = route.module.update_connector_config("connector-1")

        assert response.status_code == 409
        assert _error(response)["code"] == "CONNECTOR_PROVISIONING"

    def test_delete_is_refused_while_running(self, route) -> None:  # noqa: F811
        route.repository.get_connector.return_value = self._provisioning_record()
        route.handler.app.current_event = SimpleNamespace(json_body={})

        response = route.module.delete_connector("connector-1")

        assert response.status_code == 409
        assert _error(response)["code"] == "CONNECTOR_PROVISIONING"


class TestSweep:
    @pytest.fixture
    def table(self, monkeypatch):
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        with mock_aws():
            ddb = boto3.resource("dynamodb", region_name="us-east-1")
            yield ddb.create_table(
                TableName="t",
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

    def _put(self, table, minutes_old):
        from connectors.domain.keys import connector_pk

        stamp = (NOW - timedelta(minutes=minutes_old)).isoformat()
        item = {
            "PK": connector_pk("t-1", "c-1"),
            "SK": "INFO",
            "connector_id": "c-1",
            "tenant_id": "t-1",
            "status": "provisioning",
            "provisioning": run_state.block(
                state="running",
                step=4,
                total=9,
                step_key="poll_worker_function",
                started_at=stamp,
                updated_at=stamp,
                run_id="r1",
            ),
        }
        table.put_item(Item=item)
        return item

    def _sweep(self, table, read=None):
        from connectors.workers.liveness_probe import handler as probe

        frames: list[dict] = []
        seen = read or table.scan()["Items"]
        with patch("shared_utilities.publish_realtime", side_effect=lambda **kw: frames.append(kw)):
            failed = probe.sweep_stalled_provisioning(table, seen, now=NOW)
        return failed, frames

    def test_a_run_silent_for_fifteen_minutes_is_failed_and_announced(self, table) -> None:
        self._put(table, minutes_old=16)

        failed, frames = self._sweep(table)

        assert failed == 1
        stored = table.scan()["Items"][0]
        assert stored["status"] == "error"
        assert stored["GSI2PK"] == "TENANT#t-1#STATUS#error"
        assert stored["provisioning"]["state"] == "failed"
        assert stored["provisioning"]["error"]["code"] == "PROVISIONING_STALLED"
        assert stored["provisioning"]["step_key"] == "poll_worker_function"
        payload = frames[0]["payload"]
        assert (payload["state"], payload["error"]["code"]) == ("failed", "PROVISIONING_STALLED")

    def test_a_run_still_updating_is_left_alone(self, table) -> None:
        self._put(table, minutes_old=10)

        failed, frames = self._sweep(table)

        assert failed == 0 and frames == []
        assert table.scan()["Items"][0]["status"] == "provisioning"

    def test_a_run_that_moved_on_after_the_read_is_not_failed(self, table) -> None:
        stale = self._put(table, minutes_old=20)
        table.update_item(
            Key={"PK": stale["PK"], "SK": "INFO"},
            UpdateExpression="SET #p.updated_at = :now",
            ExpressionAttributeNames={"#p": "provisioning"},
            ExpressionAttributeValues={":now": NOW.isoformat()},
        )

        failed, _frames = self._sweep(table, read=[stale])

        assert failed == 0
        assert table.scan()["Items"][0]["status"] == "provisioning"


class TestListRows:
    """The list card's progress bar reads ``provisioning`` from ``GET /connectors`` rows."""

    def test_a_summary_row_carries_the_run_with_its_step_keys(self, monkeypatch) -> None:
        from pathlib import Path

        src = Path(__file__).resolve().parents[3] / "src" / "connectors"
        for path in (str(src / "api"), str(src)):
            monkeypatch.syspath_prepend(path)
        from connectors.api import handler

        keys = run_state.step_keys_for(["a", "b"])
        item = {
            "connector_id": "c-1",
            "tenant_id": "t-1",
            "name": "n",
            "connector_type": "s3",
            "status": "provisioning",
            "created_at": "2026-12-01T12:00:00+00:00",
            "provisioning": run_state.initial_block(len(keys), NOW, run_id="r1", step_keys=keys),
        }
        with patch.object(
            handler, "declaration_for", return_value=SimpleNamespace(capabilities=[])
        ):
            row = handler._to_summary(item)

        assert row["status"] == "provisioning"
        assert row["provisioning"]["state"] == "running"
        assert row["provisioning"]["stepKeys"] == keys
        assert "run_id" not in row["provisioning"] and "runId" not in row["provisioning"]
