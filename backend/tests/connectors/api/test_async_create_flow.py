"""Creating a connector is asynchronous: the flow reports each step on the record and as a
realtime frame, the worker claims its run once, and a refused dispatch fails the run."""

from __future__ import annotations

import copy
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from connectors.domain import provisioning as run_state
from tests._support.connector_templates import version_entry

SRC = Path(__file__).resolve().parents[3] / "src" / "connectors"
for _p in (str(SRC / "api"), str(SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_handler_stub = MagicMock()
_handler_stub._parse_lambda_layers = lambda: []
sys.modules.setdefault("handler", _handler_stub)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
INFRA = {
    "lambdaFunctionName": "ml-dev-connector-c-1-poll",
    "lambdaFunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:ml-dev-connector-c-1-poll",
    "connectorRoleArn": "arn:aws:iam::123456789012:role/ml-dev-connector-c-1-role",
    "tickScheduleName": "ml-dev-connector-c-1-tick",
    "deployedVersion": "tams#1.0.0",
}


POLL_KEYS = [
    "worker_function_queues",
    "poll_worker_role",
    "poll_worker_function",
    "worker_functions",
    "tick_schedule",
]


def _provisioning(**fields) -> dict:
    """A record the create route wrote: ``provisioning`` on step 1 of run ``r1``."""
    return {
        "connector_id": "c-1",
        "tenant_id": "t-1",
        "name": "Studio store",
        "connector_type": "tams",
        "status": "provisioning",
        "config": {"integrationId": "int-1"},
        "provisioning": run_state.initial_block(
            9, NOW, run_id="r1", step_keys=run_state.step_keys_for(POLL_KEYS)
        ),
        **fields,
    }


@pytest.fixture
def flow(monkeypatch):
    import provisioning_flow

    monkeypatch.setattr(provisioning_flow, "CONNECTORS_TABLE", "ml-dev-connectors")
    monkeypatch.setattr(provisioning_flow, "base_url_configured", lambda: True)
    monkeypatch.setattr(provisioning_flow, "get_base_url", lambda: "https://api.example/v1")
    monkeypatch.setattr(provisioning_flow, "_parse_lambda_layers", lambda: [])
    monkeypatch.setenv("CONNECTOR_TICK_ROLE_ARN", "arn:aws:iam::1:role/tick")
    monkeypatch.setenv("ASSET_API_EXECUTE_ARN", "arn:aws:execute-api:us-east-1:1:api/v1/*")
    monkeypatch.delenv("INTEGRATION_API_EXECUTE_ARN", raising=False)
    monkeypatch.delenv("INTEGRATIONS_CMK_ARN", raising=False)
    return provisioning_flow


class _Run:
    """The flow run over a mock repository, with every write and frame collected."""

    def __init__(self, flow, item, *, fail_at: str | None = None):
        # The module the flow itself imported (flat or packaged, whichever came first).
        plans = SimpleNamespace(**flow.step_hook.__wrapped__.__globals__)

        self.flow = flow
        self.item = item
        self.writes: list[dict] = []
        self.frames: list[dict] = []
        self.events: list[str] = []
        repo = MagicMock()
        repo.get_latest_version.return_value = version_entry("tams", "1.0.0")
        repo.update_connector.side_effect = lambda t, c, updates, user, **kw: (
            self.writes.append(copy.deepcopy(updates)) or {**self.item, **updates}
        )
        repo.apply_change.side_effect = lambda t, c, updates, user, **kw: (
            self.writes.append(copy.deepcopy(updates)) or {**self.item, **updates, "config_rev": 2}
        )
        repo.get_connector.side_effect = lambda *_a: dict(self.item)
        self.repo = repo

        def provision(**_kwargs):
            hook = plans._STEP_HOOK.get()
            for key in plans.counted_steps(plans.POLL_PLAN):
                if hook is not None:
                    hook(key)
                if key == fail_at:
                    raise RuntimeError("the function could not be created")
            return dict(INFRA)

        self.provision = provision

    def __call__(self, *, publish=None):
        flow = self.flow
        prov = MagicMock()
        prov.provision_poll_connector.side_effect = self.provision
        with (
            patch.object(flow, "repository", self.repo),
            patch.object(flow, "provisioner", prov),
            patch.object(flow, "_register_connector_runtime_resources"),
            patch.object(
                flow,
                "recording",
                side_effect=lambda t, by, **kw: (self.events.append(t) or (lambda a: []), []),
            ),
            patch.object(flow.connector_outbox, "publish"),
            patch.object(
                flow,
                "publish_realtime",
                side_effect=publish or (lambda **kw: self.frames.append(kw) or "id"),
            ),
        ):
            return flow.provision_connector_infrastructure(
                tenant_id="t-1", connector_id="c-1", user_id="u-1", item=self.item
            )


class TestProgress:
    def test_each_step_is_written_to_the_record_and_pushed_in_order(self, flow) -> None:
        run = _Run(flow, _provisioning())
        run()

        steps = [
            (w["provisioning"]["step"], w["provisioning"]["step_key"])
            for w in run.writes
            if "provisioning" in w
        ]
        assert steps == [
            (2, "worker_function_queues"),
            (3, "poll_worker_role"),
            (4, "poll_worker_function"),
            (5, "worker_functions"),
            (6, "tick_schedule"),
            (7, "register"),
            (8, "connectivity"),
            (9, "finish"),
            (9, "finish"),
        ]
        blocks = [w["provisioning"] for w in run.writes if "provisioning" in w]
        assert all(b["total_steps"] == 9 for b in blocks)
        # Every write names every step, and the step in progress is its own entry.
        assert all(b["step_keys"] == run_state.step_keys_for(POLL_KEYS) for b in blocks)
        assert all(b["step_keys"][b["step"] - 1] == b["step_key"] for b in blocks)
        assert len(run.frames) == 9
        frame = run.frames[1]
        assert frame["channels"] == ["connectors:tenant:t-1"]
        assert frame["message_type"] == "connector.provisioning"
        assert frame["coalesce_key"] == "c-1"
        assert frame["payload"]["connectorId"] == "c-1"
        assert frame["payload"]["stepKey"] == "poll_worker_role"
        assert frame["payload"]["state"] == "running"
        assert frame["payload"]["stepKeys"] == run_state.step_keys_for(POLL_KEYS)

    def test_the_record_leaves_provisioning_and_succeeds_in_one_write(self, flow) -> None:
        run = _Run(flow, _provisioning())
        run()

        final = run.writes[-1]
        assert final["status"] == "active"
        assert final["provisioning"]["state"] == "succeeded"
        assert final["provisioning"]["step"] == final["provisioning"]["total_steps"] == 9
        last = run.frames[-1]["payload"]
        assert (last["status"], last["state"], last["stepKey"]) == ("active", "succeeded", "finish")
        assert "error" not in last
        assert run.events == ["ConnectorEnabled"]
        assert all(w.get("status") != "active" for w in run.writes[:-1])

    def test_a_failed_step_marks_the_run_failed_with_its_error(self, flow) -> None:
        run = _Run(flow, _provisioning(), fail_at="poll_worker_function")
        with pytest.raises(flow.ProvisioningFailedError):
            run()

        failed = run.writes[-1]
        assert failed["status"] == "error"
        block = failed["provisioning"]
        assert (block["state"], block["step"], block["step_key"]) == (
            "failed",
            4,
            "poll_worker_function",
        )
        assert block["error"]["code"] == "PROVISIONING_FAILED"
        assert "rolled back" in block["error"]["message"]
        last = run.frames[-1]["payload"]
        assert (last["status"], last["state"], last["error"]["code"]) == (
            "error",
            "failed",
            "PROVISIONING_FAILED",
        )

    def test_a_frame_that_cannot_be_published_does_not_fail_the_run(self, flow) -> None:
        run = _Run(flow, _provisioning())

        def down(**_kw):
            raise RuntimeError("bus down")

        run(publish=down)
        assert run.writes[-1]["provisioning"]["state"] == "succeeded"

    def test_the_seeded_connector_keeps_its_status_and_gets_a_run(self, flow) -> None:
        item = _provisioning(status="active")
        del item["provisioning"]
        run = _Run(flow, item)
        run()

        assert run.events == []
        assert run.writes[-1]["provisioning"]["state"] == "succeeded"
        assert run.writes[-1]["provisioning"]["total_steps"] == 9
        # A run started by the flow itself (no route) names its steps too.
        assert run.writes[-1]["provisioning"]["step_keys"] == run_state.step_keys_for(POLL_KEYS)


class TestDispatch:
    def test_the_worker_is_fired_with_the_runs_id_and_a_first_frame_goes_out(self, flow) -> None:
        import webhook_flow

        item = _provisioning()
        with (
            patch.object(webhook_flow, "dispatch_provisioning") as dispatch,
            patch.object(flow, "publish_realtime") as publish,
        ):
            assert flow.dispatch_run(item, "u-1") is item
        assert dispatch.call_args.args[0] == {
            "tenantId": "t-1",
            "connectorId": "c-1",
            "userId": "u-1",
            "runId": "r1",
        }
        assert publish.call_args.kwargs["payload"]["stepKey"] == "record"

    def test_a_refused_dispatch_fails_the_run_instead_of_leaving_it_for_nobody(self, flow) -> None:
        import webhook_flow

        repo = MagicMock()
        with (
            patch.object(webhook_flow, "dispatch_provisioning", side_effect=RuntimeError("no")),
            patch.object(flow, "repository", repo),
            patch.object(flow, "publish_realtime") as publish,
        ):
            flow.dispatch_run(_provisioning(), "u-1")
        written = repo.update_connector.call_args.args[2]
        assert written["status"] == "error"
        assert written["provisioning"]["error"]["code"] == "PROVISIONING_DISPATCH_FAILED"
        assert publish.call_args.kwargs["payload"]["state"] == "failed"


@pytest.fixture
def worker():
    import provisioning_worker

    return provisioning_worker


EVENT = {"tenantId": "t-1", "connectorId": "c-1", "userId": "u-1", "runId": "r1"}


class TestWorker:
    def _handle(self, worker, *, claimed=True, event=None, provision=None):
        with (
            patch.object(worker, "repository") as repo,
            patch.object(worker, "provision_connector_infrastructure") as flow_call,
            patch.object(worker, "request_webhook_activation") as webhook,
        ):
            repo.get_connector.return_value = _provisioning()
            repo.claim_provisioning.return_value = claimed
            if provision is not None:
                flow_call.side_effect = provision
            result = worker.handler(dict(event or EVENT), MagicMock())
        return result, repo, flow_call, webhook

    def test_it_claims_the_run_then_provisions(self, worker) -> None:
        result, repo, flow_call, webhook = self._handle(worker)

        assert repo.claim_provisioning.call_args.kwargs["run_id"] == "r1"
        flow_call.assert_called_once()
        webhook.assert_called_once()
        assert result["connectorId"] == "c-1"

    @pytest.mark.parametrize("event", [EVENT, {**EVENT, "runId": ""}])
    def test_a_delivery_that_is_not_the_claimed_run_does_nothing(self, worker, event) -> None:
        result, _repo, flow_call, webhook = self._handle(worker, claimed=False, event=event)

        assert result == {"status": "skipped", "reason": "NOT_CLAIMED", "connectorId": "c-1"}
        flow_call.assert_not_called()
        webhook.assert_not_called()

    def test_a_failed_run_the_user_retries_is_not_retried_by_lambda(self, worker) -> None:
        failure = sys.modules["provisioning_flow"].ProvisioningFailedError("rolled back")
        result, repo, _flow, webhook = self._handle(worker, provision=failure)

        assert result == {"status": "failed", "reason": "PROVISIONING_FAILED", "connectorId": "c-1"}
        written = repo.update_connector.call_args.args[2]
        assert written["status"] == "error" and written["status_message"] == "rolled back"
        webhook.assert_not_called()

    def test_a_caller_without_a_run_id_still_lets_lambda_retry(self, worker) -> None:
        failure = sys.modules["provisioning_flow"].ProvisioningFailedError("rolled back")
        with pytest.raises(type(failure)):
            self._handle(worker, event={**EVENT, "runId": ""}, provision=failure)

    def test_a_crash_outside_the_flow_still_fails_the_run(self, worker) -> None:
        with patch.object(worker, "ProvisioningRun") as tracker:
            result, *_ = self._handle(worker, provision=RuntimeError("bug"))
        tracker.return_value.failed.assert_called_once()
        assert result["status"] == "failed"


class TestClaim:
    """The claim is a conditional write: proven against DynamoDB, not a mock."""

    @pytest.fixture
    def repo(self, monkeypatch):
        from connectors.api.repository import ConnectorRepository

        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        with mock_aws():
            ddb = boto3.resource("dynamodb", region_name="us-east-1")
            ddb.create_table(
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
            repository = ConnectorRepository(connectors_table_name="t", version_table_name="v")
            repository.table = ddb.Table("t")
            yield repository

    def _put(self, repo, provisioning=None):
        item = {"PK": repo._connector_pk("t-1", "c-1"), "SK": "INFO", "status": "provisioning"}
        if provisioning is not None:
            item["provisioning"] = provisioning
        repo.table.put_item(Item=item)

    def _claim(self, repo, run_id="r1"):
        return repo.claim_provisioning(
            "t-1",
            "c-1",
            run_id=run_id,
            now_iso="2026-12-01T12:00:00+00:00",
            fresh_block=run_state.initial_block(0, NOW, run_id="seed"),
        )

    def _stored(self, repo):
        key = {"PK": repo._connector_pk("t-1", "c-1"), "SK": "INFO"}
        return repo.table.get_item(Key=key)["Item"]

    def test_the_run_the_record_names_is_claimed_once(self, repo) -> None:
        self._put(repo, run_state.initial_block(9, NOW, run_id="r1"))

        assert self._claim(repo) is True
        assert self._claim(repo) is False
        assert self._stored(repo)["provisioning"]["claimed_at"] == "2026-12-01T12:00:00+00:00"

    def test_a_run_a_retry_replaced_or_that_ended_is_refused(self, repo) -> None:
        self._put(repo, run_state.initial_block(9, NOW, run_id="r2"))
        assert self._claim(repo, "r1") is False

        self._put(repo, run_state.initial_block(9, NOW, run_id="r1", state=run_state.FAILED))
        assert self._claim(repo, "r1") is False

    def test_the_seeder_claims_a_record_without_a_run_or_with_a_failed_one(self, repo) -> None:
        self._put(repo)
        assert self._claim(repo, "") is True
        assert self._stored(repo)["provisioning"]["claimed_at"]

        assert self._claim(repo, "") is False

        self._put(repo, run_state.initial_block(9, NOW, run_id="x", state=run_state.FAILED))
        assert self._claim(repo, "") is True
