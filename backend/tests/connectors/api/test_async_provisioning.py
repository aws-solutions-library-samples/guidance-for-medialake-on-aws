"""Asynchronous connector provisioning — one flow, two callers.

Provisioning used to exist only inside ``POST /connectors``, where API Gateway's
29-second cap bounds it. A create that exceeded the cap left the caller with a
timeout and no way to learn whether infrastructure had been built. These tests
cover the extracted flow and the worker that runs it off the request path.

What is actually load-bearing here is **idempotency**. Asynchronous invocation is
at-least-once, and a second run that re-provisioned would build a second Lambda,
queue, rule and role that the connector record does not reference — so nothing
would ever tear them down.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests._support.connector_templates import version_entry

SRC = Path(__file__).resolve().parents[3] / "src" / "connectors"
for _p in (str(SRC / "api"), str(SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ``handler`` builds the whole Powertools app, the repository and the provisioner at
# import time from a dozen required environment variables. The flow only borrows four
# names from it, so stub it — importing it for real would test the API's bootstrap
# rather than provisioning.
_handler_stub = MagicMock()
_handler_stub._parse_lambda_layers = lambda: []
sys.modules.setdefault("handler", _handler_stub)


@pytest.fixture
def flow():
    import provisioning_flow

    return provisioning_flow


BUCKET = "ml-dev-uploads-123456789012-us-east-1"


def _item(**overrides):
    item = {
        "connector_id": "c-1",
        "tenant_id": "t-1",
        "name": "Managed intake",
        "connector_type": "s3",
        "status": "inactive",
        # As the managed-intake seeder writes it: only what differs from the defaults.
        "config": {"bucketName": BUCKET, "bucketRegion": "us-east-1"},
    }
    item.update(overrides)
    return item


class TestIdempotency:
    """A connector that already has a Worker Lambda is already provisioned."""

    def test_second_run_provisions_nothing(self, flow):
        item = _item(lambda_function_name="ml-dev-connector-c-1")
        with patch.object(flow, "provisioner") as prov:
            result = flow.provision_connector_infrastructure(
                tenant_id="t-1", connector_id="c-1", user_id="u-1", item=item
            )
        assert result == {}
        # The check that matters: no second Lambda, queue, rule or role.
        prov.provision_connector.assert_not_called()

    def test_second_run_does_not_touch_the_record(self, flow):
        # Re-writing infra identifiers would be harmless, but re-running the
        # connectivity gate would not: it can move an active connector back to
        # inactive on a transient EventBridge read.
        item = _item(lambda_function_name="ml-dev-connector-c-1", status="active")
        with patch.object(flow, "repository") as repo, patch.object(flow, "provisioner"):
            flow.provision_connector_infrastructure(
                tenant_id="t-1", connector_id="c-1", user_id="u-1", item=item
            )
        repo.update_connector.assert_not_called()
        assert item["status"] == "active"


class TestActivationGate:
    """What the record says once the gate has run."""

    def test_activation_clears_the_awaiting_message(self, flow):
        # status_message is the only channel a caller that fired provisioning
        # asynchronously has. Leaving "Awaiting asynchronous provisioning" on an
        # active connector contradicts the field beside it.
        item = _item(status="inactive", status_message="Awaiting asynchronous provisioning")
        recorded: list = []
        with (
            patch.object(flow, "repository") as repo,
            patch.object(flow, "connectivity_passed", return_value=True),
            patch.object(flow, "_eventbridge_ready", return_value=True),
            patch.object(
                flow,
                "recording",
                side_effect=lambda t, by, **kw: (recorded.append((t, kw)) or (lambda a: []), []),
            ),
            patch.object(flow.connector_outbox, "publish"),
        ):
            repo.get_connector.return_value = dict(item)
            repo.apply_change.return_value = {**item, "status": "active", "config_rev": 2}
            flow._gate_activation_on_connectivity(
                tenant_id="t-1",
                user_id="u-1",
                item=item,
                active_provisioner=MagicMock(),
                infra_snake={},
            )
        # inactive -> active is a state change: recorded as ConnectorEnabled.
        written = repo.apply_change.call_args[0][2]
        assert written["status"] == "active"
        assert written["status_message"] == ""
        assert item["status_message"] == "" and item["config_rev"] == 2
        assert recorded == [("ConnectorEnabled", {"extra": {"reason": "connectivity"}})]


class TestErrorClassification:
    """The HTTP shape the route used to return inline now travels on the exception."""

    def test_missing_worker_version_is_a_409(self, flow):
        with patch.object(flow, "repository") as repo:
            repo.get_latest_version.return_value = None
            with pytest.raises(flow.NoWorkerVersionError) as exc:
                flow.provision_connector_infrastructure(
                    tenant_id="t-1", connector_id="c-1", user_id="u-1", item=_item()
                )
        assert exc.value.http_status == 409
        assert exc.value.code == "NO_WORKER_VERSION"
        # The record is marked before the raise; the route relied on that. The run is
        # failed with the same code, so a client reading the record sees why.
        assert repo.update_connector.call_args_list[0][0][2] == {"status": "error"}
        failed = repo.update_connector.call_args_list[-1][0][2]
        assert failed["status"] == "error"
        assert failed["provisioning"]["state"] == "failed"
        assert failed["provisioning"]["error"]["code"] == "NO_WORKER_VERSION"

    def test_a_missing_version_is_not_reported_as_an_infra_failure(self, flow):
        # The broad ``except Exception`` that maps everything to PROVISIONING_FAILED
        # must not swallow the 409 — retrying cannot publish a Worker version.
        with patch.object(flow, "repository") as repo:
            repo.get_latest_version.return_value = None
            with pytest.raises(flow.NoWorkerVersionError):
                flow.provision_connector_infrastructure(
                    tenant_id="t-1", connector_id="c-1", user_id="u-1", item=_item()
                )

    def test_provisioning_failure_is_a_500(self, flow):
        with (
            patch.object(flow, "repository") as repo,
            patch.object(flow, "provisioner") as prov,
        ):
            repo.get_latest_version.return_value = version_entry("s3")
            prov.provision_connector.side_effect = RuntimeError("boom")
            with pytest.raises(flow.ProvisioningFailedError) as exc:
                flow.provision_connector_infrastructure(
                    tenant_id="t-1", connector_id="c-1", user_id="u-1", item=_item()
                )
        assert exc.value.http_status == 500
        assert exc.value.code == "PROVISIONING_FAILED"
        failed = repo.update_connector.call_args[0][2]
        assert failed["status"] == "error"
        assert failed["provisioning"]["state"] == "failed"
        assert failed["provisioning"]["error"]["code"] == "PROVISIONING_FAILED"

    def test_both_errors_share_one_catchable_base(self, flow):
        # The route catches ``ProvisioningError`` once and reads the status off it.
        assert issubclass(flow.NoWorkerVersionError, flow.ProvisioningError)
        assert issubclass(flow.ProvisioningFailedError, flow.ProvisioningError)


class TestSettingsComeFromTheRecord:
    """Provisioning reads the connector's declared settings, validated against the
    version it deploys — the route and the worker run the same check."""

    def _run(self, flow, item, entry=None):
        # Required by the provisioner call and read straight from the environment.
        os.environ.setdefault("EVENT_BUS_NAME", "test-bus")
        with (
            patch.object(flow, "repository") as repo,
            patch.object(flow, "provisioner") as prov,
            patch.object(flow, "_register_connector_runtime_resources"),
            patch.object(flow, "_gate_activation_on_connectivity"),
        ):
            repo.get_latest_version.return_value = entry or version_entry("s3")
            prov.provision_connector.return_value = {"lambdaFunctionName": "fn"}
            flow.provision_connector_infrastructure(
                tenant_id="t-1", connector_id="c-1", user_id="u-1", item=item
            )
            return prov.provision_connector.call_args.kwargs, repo

    def test_the_worker_gets_the_validated_settings_with_defaults(self, flow):
        item = _item()
        kwargs, repo = self._run(flow, item)
        assert kwargs["bucket_name"] == BUCKET
        assert kwargs["bucket_region"] == "us-east-1"
        assert kwargs["connector_config"] == {
            "bucketName": BUCKET,
            "bucketRegion": "us-east-1",
            "uploadPermission": "read_only",
            "prefixFilter": {"include": [], "exclude": []},
            "dedupStrategy": "link_and_review",
        }
        assert kwargs["max_concurrency"] is None
        # The defaults are recorded, so the record says what the worker runs on.
        assert repo.update_connector.call_args_list[0][0][2] == {
            "config": kwargs["connector_config"]
        }
        assert item["config"] == kwargs["connector_config"]

    def test_platform_settings_reach_provisioning(self, flow):
        item = _item(
            ownership="managed",
            config={
                "bucketName": BUCKET,
                "prefix": "media/",
                "uploadPermission": "read_write",
                "maxConcurrency": 4,
            },
        )
        kwargs, _ = self._run(flow, item)
        assert (kwargs["prefix"], kwargs["upload_permission"], kwargs["max_concurrency"]) == (
            "media/",
            "read_write",
            4,
        )
        assert kwargs["ownership"] == "managed"

    def test_invalid_settings_build_nothing(self, flow):
        with (
            patch.object(flow, "repository") as repo,
            patch.object(flow, "provisioner") as prov,
        ):
            repo.get_latest_version.return_value = version_entry("s3")
            with pytest.raises(flow.InvalidSettingsError) as exc:
                flow.provision_connector_infrastructure(
                    tenant_id="t-1",
                    connector_id="c-1",
                    user_id="u-1",
                    item=_item(config={"bucketRegion": "us-east-1"}),
                )
        prov.provision_connector.assert_not_called()
        assert exc.value.retryable is False
        written = repo.update_connector.call_args_list[0][0][2]
        assert written["status"] == "error"
        assert "bucketName" in written["status_message"]
        failed = repo.update_connector.call_args_list[-1][0][2]["provisioning"]
        assert (failed["state"], failed["error"]["code"]) == ("failed", "INVALID_CONFIG")

    def test_an_undeclared_version_builds_nothing(self, flow):
        with (
            patch.object(flow, "repository") as repo,
            patch.object(flow, "provisioner") as prov,
        ):
            repo.get_latest_version.return_value = version_entry(
                "s3", "1.0.0", template={"name": "s3-connector"}
            )
            with pytest.raises(flow.UndeclaredVersionError) as exc:
                flow.provision_connector_infrastructure(
                    tenant_id="t-1", connector_id="c-1", user_id="u-1", item=_item()
                )
        prov.provision_connector.assert_not_called()
        assert exc.value.retryable is False
        assert repo.update_connector.call_args[0][2]["status"] == "error"


class TestWorker:
    @pytest.fixture
    def worker(self):
        import provisioning_worker

        return provisioning_worker

    def test_a_malformed_payload_is_rejected_without_retrying(self, worker):
        # Raising would burn two Lambda retries and land on the DLQ as though
        # provisioning had failed, which is a different problem to diagnose.
        assert worker.handler({}, MagicMock())["reason"] == "MISSING_IDENTIFIERS"

    def test_a_deleted_connector_is_skipped(self, worker):
        with patch.object(worker, "repository") as repo:
            repo.get_connector.return_value = None
            result = worker.handler({"tenantId": "t-1", "connectorId": "c-1"}, MagicMock())
        assert result["status"] == "skipped"
        assert result["reason"] == "NOT_FOUND"

    def test_redelivery_is_a_no_op(self, worker):
        with (
            patch.object(worker, "repository") as repo,
            patch.object(worker, "provision_connector_infrastructure") as provision,
        ):
            repo.get_connector.return_value = _item(lambda_function_name="fn")
            result = worker.handler({"tenantId": "t-1", "connectorId": "c-1"}, MagicMock())
        assert result["status"] == "already_provisioned"
        provision.assert_not_called()

    def test_success_publishes_nothing_itself(self, worker):
        # ConnectorCreated is recorded with the connector record (outbox); the
        # connectivity gate records Enabled/Disabled if provisioning changes the state.
        # The module still imports ``_publish_event`` for the fleet upgrade's
        # ConnectorVersionUpgraded, so the provisioning path must not call it.
        with (
            patch.object(worker, "repository") as repo,
            patch.object(worker, "provision_connector_infrastructure") as provision,
            patch.object(worker, "_publish_event") as publish,
        ):
            repo.get_connector.return_value = _item()
            provision.return_value = {"lambda_function_name": "fn"}
            result = worker.handler({"tenantId": "t-1", "connectorId": "c-1"}, MagicMock())
        provision.assert_called_once()
        assert result["connectorId"] == "c-1" and result["lambdaFunctionName"] == "fn"
        publish.assert_not_called()

    def test_a_missing_worker_version_records_why_and_stops(self, worker):
        from provisioning_flow import NoWorkerVersionError

        with (
            patch.object(worker, "repository") as repo,
            patch.object(worker, "provision_connector_infrastructure") as provision,
        ):
            repo.get_connector.return_value = _item()
            provision.side_effect = NoWorkerVersionError("no version for 's3'")
            result = worker.handler({"tenantId": "t-1", "connectorId": "c-1"}, MagicMock())

        # status_message is the only signal a fire-and-forget caller ever sees.
        written = repo.update_connector.call_args[0][2]
        assert written["status"] == "error"
        assert "no version" in written["status_message"]
        assert result["reason"] == "NO_WORKER_VERSION"

    def test_an_infrastructure_failure_records_why_and_re_raises(self, worker):
        from provisioning_flow import ProvisioningFailedError

        with (
            patch.object(worker, "repository") as repo,
            patch.object(worker, "provision_connector_infrastructure") as provision,
        ):
            repo.get_connector.return_value = _item()
            provision.side_effect = ProvisioningFailedError("rolled back")
            # Re-raised deliberately: provisioning rolled its own resources back, so
            # a Lambda retry starts clean and is worth having.
            with pytest.raises(ProvisioningFailedError):
                worker.handler({"tenantId": "t-1", "connectorId": "c-1"}, MagicMock())
        assert repo.update_connector.call_args[0][2]["status"] == "error"


PRIMARY = "123456789012"
ROLE_ENV = {
    "AWS_ACCOUNT_ID": PRIMARY,
    "EVENT_BUS_NAME": "ml-dev-bus",
    "ASSET_API_EXECUTE_ARN": f"arn:aws:execute-api:us-east-1:{PRIMARY}:api/v1/*/assets*",
    "HUMAN_REVIEW_TABLE": "ml-dev-human-review",
    "CHECKSUM_COMPUTE_QUEUE_ARN": f"arn:aws:sqs:us-east-1:{PRIMARY}:ml-dev-checksum-compute",
}


def _provisioned(region="us-east-1", account=PRIMARY, **overrides):
    return _item(
        lambda_function_name="ml-dev-connector-c-1-ingest",
        sqs_queue_arn=f"arn:aws:sqs:{region}:{account}:ml-dev-connector-c-1-queue",
        dlq_tier1_arn=f"arn:aws:sqs:{region}:{account}:ml-dev-connector-c-1-dlq",
        **overrides,
    )


class TestRolePolicyRefresh:
    """An existing Worker's role is re-written from the builder new roles use.

    Observed live: the managed-intake Worker's role had no ``kms:Decrypt``, and nothing
    rewrote a role after creation, so a grant added to the builder could not reach it.
    """

    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch, flow):
        for name, value in ROLE_ENV.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(flow, "AWS_REGION", "us-east-1")

    def test_a_provisioned_connector_gets_the_policy_provisioning_would_write(self, flow):
        item = _provisioned(
            config={"bucketName": BUCKET, "uploadPermission": "read_write", "prefix": "uploads/"}
        )
        with patch.object(flow, "provisioner") as prov:
            assert flow.refresh_connector_role_policy(item) is True
        prov.refresh_connector_role_policy.assert_called_once_with(
            "c-1",
            bucket_name=BUCKET,
            queue_arn=item["sqs_queue_arn"],
            dlq_t1_arn=item["dlq_tier1_arn"],
            event_bus_name="ml-dev-bus",
            asset_api_execute_arn=ROLE_ENV["ASSET_API_EXECUTE_ARN"],
            human_review_table="ml-dev-human-review",
            checksum_compute_queue_arn=ROLE_ENV["CHECKSUM_COMPUTE_QUEUE_ARN"],
            upload_permission="read_write",
            prefix="uploads/",
            # Converges the role's identity tags too (signed service identity),
            # including the connector type the authorizer forwards.
            tenant_id=item["tenant_id"],
            connector_type=item["connector_type"],
            part_ingest=False,
        )

    def test_a_part_ingest_connector_keeps_its_part_ingest_grants(self, flow):
        """A refresh rebuilds the S3 GetPart grants, or it would strip them."""
        item = {**_provisioned(), "part_ingest": True}
        with patch.object(flow, "provisioner") as prov:
            assert flow.refresh_connector_role_policy(item) is True
        kwargs = prov.refresh_connector_role_policy.call_args.kwargs
        assert kwargs["part_ingest"] is True

    def test_a_satellite_is_left_to_its_own_provisioner(self, flow):
        # Its role lives in the satellite account, where this role cannot write.
        with patch.object(flow, "provisioner") as prov:
            assert flow.refresh_connector_role_policy(_provisioned(account="222222222222")) is False
        prov.refresh_connector_role_policy.assert_not_called()

    def test_another_region_is_rebuilt_as_provisioning_built_it(self, flow):
        """Same account, other region: that region's provisioner, and none of the
        same-account-only grants provisioning withheld."""
        regional = MagicMock()
        with (
            patch.object(flow, "provisioner") as prov,
            patch.object(flow, "ConnectorProvisioner", return_value=regional) as cls,
        ):
            assert flow.refresh_connector_role_policy(_provisioned(region="eu-west-1")) is True
        cls.assert_called_once_with(region="eu-west-1")
        prov.refresh_connector_role_policy.assert_not_called()
        kwargs = regional.refresh_connector_role_policy.call_args.kwargs
        assert kwargs["human_review_table"] == ""
        assert kwargs["checksum_compute_queue_arn"] == ""

    @pytest.mark.parametrize(
        "item",
        [
            _item(),  # never provisioned
            _item(lambda_function_name="fn"),  # no queue identifiers recorded
            _item(
                lambda_function_name="fn",
                sqs_queue_arn=f"arn:aws:sqs:us-east-1:{PRIMARY}:q",
                dlq_tier1_arn=f"arn:aws:sqs:us-east-1:{PRIMARY}:d",
                config={},  # no bucket to scope the role to
            ),
        ],
    )
    def test_nothing_is_guessed_for_an_incomplete_record(self, flow, item):
        with patch.object(flow, "provisioner") as prov:
            assert flow.refresh_connector_role_policy(item) is False
        prov.refresh_connector_role_policy.assert_not_called()


class TestWorkerRefreshesAnExistingRole:
    @pytest.fixture
    def worker(self):
        import provisioning_worker

        return provisioning_worker

    def test_redelivery_refreshes_the_role_and_provisions_nothing(self, worker):
        """The managed-intake seeder re-fires this worker on every seed revision; that
        is how the existing intake Worker picks up a new grant."""
        with (
            patch.object(worker, "repository") as repo,
            patch.object(worker, "provision_connector_infrastructure") as provision,
            patch.object(worker, "refresh_connector_role_policy", return_value=True) as refresh,
        ):
            repo.get_connector.return_value = _provisioned()
            result = worker.handler({"tenantId": "t-1", "connectorId": "c-1"}, MagicMock())
        assert result == {
            "status": "already_provisioned",
            "connectorId": "c-1",
            "rolePolicyRefreshed": True,
            "busEnvironmentRefreshed": False,
            "layersRefreshed": False,
        }
        refresh.assert_called_once()
        provision.assert_not_called()
        repo.update_connector.assert_not_called()

    def test_redelivery_also_refreshes_the_worker_bus_variable(self, worker):
        with (
            patch.object(worker, "repository") as repo,
            patch.object(worker, "provision_connector_infrastructure"),
            patch.object(worker, "refresh_connector_role_policy", return_value=True),
            patch.object(worker, "refresh_worker_runtime", return_value=(True, True)) as runtime,
        ):
            repo.get_connector.return_value = _provisioned()
            result = worker.handler({"tenantId": "t-1", "connectorId": "c-1"}, MagicMock())
        assert result["busEnvironmentRefreshed"] is True
        assert result["layersRefreshed"] is True
        runtime.assert_called_once()


V2_BUS = f"arn:aws:events:us-east-1:{PRIMARY}:event-busv2/ml-dev-bus/abcdefghijklmnopqrstuvwxy"


class TestWorkerBusEnvironmentRefresh:
    """An existing Worker learns this deployment's EventsV2 bus on a re-fire (EventsV2
    pipeline triggers are subscribers; nothing forwards a classic publish to them)."""

    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch, flow):
        for name, value in ROLE_ENV.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setenv("EVENT_BUS_ARN", V2_BUS)
        monkeypatch.setattr(flow, "AWS_REGION", "us-east-1")

    def _lambda(self, variables):
        client = MagicMock()
        client.get_function_configuration.return_value = {
            "Environment": {"Variables": dict(variables)}
        }
        return client

    def test_a_publishing_worker_gets_the_v2_arn_once(self, flow):
        client = self._lambda({"EVENT_BUS_NAME": "ml-dev-bus", "CONNECTOR_ID": "c-1"})
        with patch.object(flow, "provisioner") as prov:
            prov.account_id = PRIMARY
            prov.lambda_client = client
            assert flow.refresh_worker_runtime(_provisioned()) == (True, False)
        written = client.update_function_configuration.call_args.kwargs
        assert written["Environment"]["Variables"] == {
            "EVENT_BUS_NAME": "ml-dev-bus",
            "CONNECTOR_ID": "c-1",
            "EVENT_BUS_ARN": V2_BUS,
        }
        # Idempotent: an up-to-date worker is not rewritten.
        client = self._lambda(written["Environment"]["Variables"])
        with patch.object(flow, "provisioner") as prov:
            prov.account_id = PRIMARY
            prov.lambda_client = client
            assert flow.refresh_worker_runtime(_provisioned()) == (False, False)
        client.update_function_configuration.assert_not_called()

    def test_a_worker_that_publishes_nothing_is_left_alone(self, flow):
        client = self._lambda({"CONNECTOR_ID": "c-1"})
        with patch.object(flow, "provisioner") as prov:
            prov.account_id = PRIMARY
            prov.lambda_client = client
            assert flow.refresh_worker_runtime(_provisioned()) == (False, False)
        client.update_function_configuration.assert_not_called()

    @pytest.mark.parametrize(
        "item",
        [
            _provisioned(account="999999999999"),
            _provisioned(region="eu-west-1"),
            _provisioned(satellite_account_id="999999999999"),
        ],
    )
    def test_satellites_and_other_regions_are_skipped(self, flow, item):
        with patch.object(flow, "provisioner") as prov:
            prov.account_id = PRIMARY
            assert flow.refresh_worker_runtime(item) == (False, False)
        prov.lambda_client.get_function_configuration.assert_not_called()

    def test_without_a_v2_bus_nothing_changes(self, flow, monkeypatch):
        monkeypatch.setenv("EVENT_BUS_ARN", "")
        with patch.object(flow, "provisioner") as prov:
            assert flow.refresh_worker_runtime(_provisioned()) == (False, False)
        prov.lambda_client.get_function_configuration.assert_not_called()


OLD_LAYERS = [
    "arn:aws:lambda:us-east-1:017000801446:layer:Powertools:23",
    f"arn:aws:lambda:us-east-1:{PRIMARY}:layer:ml-dev-layer-shared-utilities:17",
    f"arn:aws:lambda:us-east-1:{PRIMARY}:layer:ml-dev-layer-connector:17",
]
NEW_LAYERS = [
    OLD_LAYERS[0],
    f"arn:aws:lambda:us-east-1:{PRIMARY}:layer:ml-dev-layer-shared-utilities:18",
    f"arn:aws:lambda:us-east-1:{PRIMARY}:layer:ml-dev-layer-connector:18",
]


class TestWorkerLayerRefresh:
    """A re-fire moves an existing Worker to the layers provisioning attaches today.

    Observed live: after a platform deploy published shared-utilities 18 (the EventsV2
    transport), every Worker still ran 17 and published classic only, and an upgrade
    to the version it already runs is refused, so nothing could move it.
    """

    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch, flow):
        for name, value in ROLE_ENV.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setenv("EVENT_BUS_ARN", V2_BUS)
        monkeypatch.setattr(flow, "AWS_REGION", "us-east-1")
        monkeypatch.setattr(flow, "_parse_lambda_layers", lambda: list(NEW_LAYERS))

    def _lambda(self, variables, layers):
        client = MagicMock()
        client.get_function_configuration.return_value = {
            "Environment": {"Variables": dict(variables)},
            "Layers": [{"Arn": arn, "CodeSize": 1} for arn in layers],
        }
        return client

    def _refresh(self, flow, client, item=None):
        with patch.object(flow, "provisioner") as prov:
            prov.account_id = PRIMARY
            prov.lambda_client = client
            return flow.refresh_worker_runtime(item or _provisioned())

    def test_old_layers_move_to_the_current_set_in_one_update(self, flow):
        client = self._lambda({"EVENT_BUS_NAME": "ml-dev-bus"}, OLD_LAYERS)
        assert self._refresh(flow, client) == (True, True)
        client.update_function_configuration.assert_called_once()
        written = client.update_function_configuration.call_args.kwargs
        assert written["Layers"] == NEW_LAYERS
        assert written["Environment"]["Variables"]["EVENT_BUS_ARN"] == V2_BUS

    def test_layers_move_even_when_the_bus_variable_is_current(self, flow):
        variables = {"EVENT_BUS_NAME": "ml-dev-bus", "EVENT_BUS_ARN": V2_BUS}
        client = self._lambda(variables, OLD_LAYERS)
        assert self._refresh(flow, client) == (False, True)
        written = client.update_function_configuration.call_args.kwargs
        assert written == {"FunctionName": "ml-dev-connector-c-1-ingest", "Layers": NEW_LAYERS}

    def test_layers_move_without_a_v2_bus(self, flow, monkeypatch):
        monkeypatch.setenv("EVENT_BUS_ARN", "")
        client = self._lambda({"EVENT_BUS_NAME": "ml-dev-bus"}, OLD_LAYERS)
        assert self._refresh(flow, client) == (False, True)
        assert client.update_function_configuration.call_args.kwargs["Layers"] == NEW_LAYERS

    def test_an_up_to_date_worker_is_not_rewritten(self, flow):
        variables = {"EVENT_BUS_NAME": "ml-dev-bus", "EVENT_BUS_ARN": V2_BUS}
        client = self._lambda(variables, NEW_LAYERS)
        assert self._refresh(flow, client) == (False, False)
        client.update_function_configuration.assert_not_called()

    def test_no_configured_layers_never_strips_a_worker(self, flow, monkeypatch):
        monkeypatch.setattr(flow, "_parse_lambda_layers", lambda: [])
        variables = {"EVENT_BUS_NAME": "ml-dev-bus", "EVENT_BUS_ARN": V2_BUS}
        client = self._lambda(variables, OLD_LAYERS)
        assert self._refresh(flow, client) == (False, False)
        client.update_function_configuration.assert_not_called()

    def test_a_satellite_worker_keeps_its_layers(self, flow):
        client = self._lambda({}, OLD_LAYERS)
        item = _provisioned(satellite_account_id="999999999999")
        assert self._refresh(flow, client, item) == (False, False)
        client.get_function_configuration.assert_not_called()

    def test_a_failed_update_is_reported_not_raised(self, flow):
        client = self._lambda({}, OLD_LAYERS)
        client.update_function_configuration.side_effect = RuntimeError("conflict")
        assert self._refresh(flow, client) == (False, False)


@pytest.fixture
def worker():
    import provisioning_worker

    return provisioning_worker


def _extract(version: str):
    connector_type, semver = version.split("#", 1)
    return connector_type, semver, int(semver.split(".", 1)[0])


class TestUpgradeAction:
    """``action=upgrade``: the route's upgrade, for the service-identity migration."""

    EVENT = {
        "action": "upgrade",
        "tenantId": "t-1",
        "connectorId": "c-1",
        "targetVersion": "4.0.0",
        "userId": "service-identity-migration",
    }

    def _run(self, worker, item, *, catalog=None, missing=False):
        catalog = None if missing else (catalog or version_entry("s3", "1.0.0"))
        order: list[str] = []
        with (
            patch.object(worker, "repository") as repo,
            patch.object(worker, "extract_version_info", _extract),
            patch.object(
                worker,
                "refresh_connector_role_policy",
                side_effect=lambda *_a: order.append("role"),
            ),
            patch.object(
                worker, "deploy_connector_version", side_effect=lambda *_a: order.append("code")
            ) as deploy,
            patch.object(worker, "_publish_event"),
        ):
            repo.get_connector.return_value = item
            repo.get_version_from_catalog.return_value = catalog
            result = worker.handler(dict(self.EVENT), MagicMock())
        return result, repo, deploy, order

    def test_the_role_is_refreshed_before_the_code_and_the_record_last(self, worker):
        catalog = version_entry("s3", "1.0.0")
        result, repo, deploy, order = self._run(
            worker, _provisioned(deployed_version="s3#3.4.1"), catalog=catalog
        )
        assert result["status"] == "upgraded"
        assert order == ["role", "code"]
        entry, version, config = deploy.call_args.args[1:]
        assert (entry, version) == (catalog, "s3#4.0.0")
        # The settings it deploys are the stored ones, validated against 4.0.0.
        assert config["bucketName"] == BUCKET
        repo.get_version_from_catalog.assert_called_once_with("s3", "4.0.0")
        repo.update_connector_version.assert_called_once_with(
            "c-1", "s3#4.0.0", "service-identity-migration", "s3#3.4.1", "t-1"
        )

    def test_a_connector_already_there_is_left_alone(self, worker):
        result, repo, deploy, _ = self._run(worker, _provisioned(deployed_version="s3#4.0.0"))
        assert result["reason"] == "ALREADY_AT_VERSION"
        deploy.assert_not_called()
        repo.update_connector_version.assert_not_called()

    def test_an_unprovisioned_connector_is_skipped(self, worker):
        result, _, deploy, _ = self._run(worker, _item(deployed_version="s3#3.4.1"))
        assert result["reason"] == "NOT_PROVISIONED"
        deploy.assert_not_called()

    def test_a_version_missing_from_the_catalog_fails_without_touching_anything(self, worker):
        result, repo, deploy, order = self._run(
            worker, _provisioned(deployed_version="s3#3.4.1"), missing=True
        )
        assert result["reason"] == "VERSION_NOT_IN_CATALOG"
        assert order == []
        repo.update_connector_version.assert_not_called()

    def test_a_version_without_declared_settings_is_refused_before_anything_changes(self, worker):
        undeclared = version_entry("s3", "1.0.0", template={"connector": {"type": "s3"}})
        result, repo, deploy, order = self._run(
            worker, _provisioned(deployed_version="s3#3.4.1"), catalog=undeclared
        )
        assert result["status"] == "failed"
        assert result["reason"] == "UNDECLARED_VERSION"
        assert order == []
        repo.update_connector_version.assert_not_called()

    def test_settings_the_target_refuses_leave_the_connector_as_it_was(self, worker):
        result, repo, _, order = self._run(
            worker, _provisioned(deployed_version="s3#3.4.1", config={"bucketRegion": "x"})
        )
        assert result["status"] == "failed"
        assert order == []
        repo.update_connector.assert_not_called()
        repo.update_connector_version.assert_not_called()

    def test_a_failed_swap_raises_and_records_nothing(self, worker):
        with (
            patch.object(worker, "repository") as repo,
            patch.object(worker, "extract_version_info", _extract),
            patch.object(worker, "refresh_connector_role_policy"),
            patch.object(worker, "deploy_connector_version", side_effect=RuntimeError("boom")),
            patch.object(worker, "_publish_event"),
        ):
            repo.get_connector.return_value = _provisioned(deployed_version="s3#3.4.1")
            repo.get_version_from_catalog.return_value = version_entry("s3", "1.0.0")
            with pytest.raises(RuntimeError):
                worker.handler(dict(self.EVENT), MagicMock())
        repo.update_connector_version.assert_not_called()

    def test_an_upgrade_to_a_publishing_version_grants_its_role_the_bus_and_updates(
        self, worker, flow, monkeypatch
    ):
        """The role is refreshed before the record names the new version, so it must be
        built from the target's declaration: TAMS 1.0.0 declares ``publish_events``,
        and every ``SOURCESTATE#`` write is an ``UpdateItem``."""
        from domain.declaration import declaration_of
        from provisioner import ConnectorProvisioner

        for name, value in {
            **ROLE_ENV,
            "RESOURCE_PREFIX": "ml",
            "ENVIRONMENT": "dev",
            "EVENT_BUS_NAME": "ml-dev-events",
        }.items():
            monkeypatch.setenv(name, value)
        iam = MagicMock()
        prov = ConnectorProvisioner(
            region="us-east-1",
            account_id=PRIMARY,
            **{
                f"{name}_client": MagicMock()
                for name in ("sqs", "events", "s3", "scheduler", "lambda", "cloudwatch", "logs")
            },
            iam_client=iam,
        )

        def declaration_for(item):
            version = item["deployed_version"].split("#", 1)[1]
            return declaration_of(version_entry("tams", version).template)

        config = {"integrationId": "int-1", "completeAfterSeconds": 3600}
        record = _provisioned(
            connector_type="tams",
            deployed_version="tams#0.9.0",  # a stand-in older record; only 1.0.0 ships
            tick_schedule_name="ml-dev-connector-c-1-tick",
            config=config,
        )
        with (
            patch.object(worker, "repository") as repo,
            patch.object(worker, "extract_version_info", _extract),
            patch.object(worker, "settings_for_version", return_value=config),
            patch.object(worker, "deploy_connector_version"),
            patch.object(worker, "_publish_event"),
            patch.object(flow, "provisioner", prov),
            patch.object(sys.modules["handler"], "declaration_for", declaration_for, create=True),
        ):
            repo.get_connector.return_value = record
            repo.get_version_from_catalog.return_value = version_entry("tams", "1.0.0")
            result = worker.handler({**self.EVENT, "targetVersion": "1.0.0"}, MagicMock())

        assert result["status"] == "upgraded"
        document = json.loads(iam.put_role_policy.call_args.kwargs["PolicyDocument"])
        statements = {statement["Sid"]: statement for statement in document["Statement"]}
        assert "dynamodb:UpdateItem" in statements["ConnectorPartition"]["Action"]
        publish = statements["PublishConnectorEvents"]
        assert publish["Action"] == "events:PutEvents" or publish["Action"] == ["events:PutEvents"]
        assert "TamsSourceWatched" in publish["Condition"]["StringEquals"]["events:detail-type"]


def _legacy_provisioned(**overrides):
    """An S3 record and Worker as main left them: settings as attributes, 3.4.1."""
    fields = {
        "deployed_version": "s3#3.4.1",
        "bucket_name": BUCKET,
        "bucket_region": "us-east-1",
        "upload_permission": "read_write",
        "bucket_ownership": "customer",
        "prefix_filter": {"mode": "blacklist", "patterns": ["tmp/"], "exclude_patterns": []},
        "processing_config": {"lambda_concurrency": 10, "batch_size": 10},
        "sync_config": {"mode": "event_driven"},
        "event_source_mapping_uuid": "esm-1",
        "updated_at": "2026-10-01T00:00:00+00:00",
        **overrides,
    }
    record = _provisioned(**fields)
    if "config" not in overrides:
        record.pop("config")
    return record


def _written(repo) -> list[dict]:
    """The updates written to the record, in order."""
    return [call.args[2] for call in repo.update_connector.call_args_list]


class TestMigrateSettingsAction:
    """``action=migrate-settings``: the connector settings migration, one record at a time."""

    EVENT = {
        "action": "migrate-settings",
        "tenantId": "t-1",
        "connectorId": "c-1",
        "targetVersion": "4.0.0",
        "userId": "connector-settings-migration",
    }

    def _run(self, worker, record, *, esm=None, upgrade_result=None, entry="declared"):
        catalog = version_entry("s3", "1.0.0") if entry == "declared" else entry
        lambda_client = MagicMock()
        lambda_client.get_event_source_mapping.return_value = esm or {}
        with (
            patch.object(worker, "repository") as repo,
            patch.object(
                worker, "worker_provisioner", return_value=MagicMock(lambda_client=lambda_client)
            ),
            patch.object(
                worker,
                "upgrade",
                return_value=upgrade_result or {"status": "upgraded", "connectorId": "c-1"},
            ) as upgrade,
            patch.object(worker, "apply_full_sync_schedule") as schedule,
        ):
            repo.get_connector.return_value = record
            repo.get_version_from_catalog.return_value = catalog
            repo.update_connector.side_effect = lambda _t, _c, updates, _u, **_kw: {
                **{k: v for k, v in record.items() if k not in updates},
                **{k: v for k, v in updates.items() if v is not None},
            }
            result = worker.handler(dict(self.EVENT), MagicMock())
        return result, repo, upgrade, schedule

    def test_a_legacy_record_gets_its_settings_and_its_worker_the_target(self, worker):
        result, repo, upgrade, schedule = self._run(
            worker,
            _legacy_provisioned(),
            esm={"ScalingConfig": {"MaximumConcurrency": 6}},
        )
        assert result["status"] == "migrated"
        assert result["settingsMigrated"] is True
        (tenant, connector, updates, actor), kwargs = repo.update_connector.call_args
        assert (tenant, connector, actor) == ("t-1", "c-1", "connector-settings-migration")
        # Written only if nothing changed since it was read.
        assert kwargs == {"expected_updated_at": "2026-10-01T00:00:00+00:00"}
        assert updates["ownership"] == "customer"
        config = updates["config"]
        assert config["bucketName"] == BUCKET
        assert config["uploadPermission"] == "read_write"
        assert config["prefixFilter"] == {"include": [], "exclude": ["tmp/"]}
        # The cap the event-source mapping actually has, not the create-time default.
        assert config["maxConcurrency"] == 6
        # Validated against 4.0.0: its defaults are filled in.
        assert config["dedupStrategy"] == "link_and_review"
        # Every attribute that carried a setting is removed.
        for name in ("bucket_name", "prefix_filter", "processing_config", "sync_config"):
            assert updates[name] is None
        upgrade.assert_called_once_with(
            {
                "tenantId": "t-1",
                "connectorId": "c-1",
                "targetVersion": "4.0.0",
                "userId": "connector-settings-migration",
            }
        )
        schedule.assert_not_called()  # none was set

    def test_a_full_sync_schedule_is_re_created_with_what_the_sync_needs(self, worker):
        record = _legacy_provisioned(
            sync_config={"mode": "event_driven", "full_sync_schedule": "0 3 * * ? *"}
        )
        result, _, _, schedule = self._run(worker, record)
        assert result["scheduleRecreated"] is True
        schedule.assert_called_once_with(
            tenant_id="t-1",
            connector_id="c-1",
            bucket_name=BUCKET,
            schedule="0 3 * * ? *",
            user_id="connector-settings-migration",
        )

    def test_a_seeded_record_keeps_its_settings_and_loses_the_attributes(self, worker):
        record = _legacy_provisioned(
            config={"bucketName": BUCKET, "uploadPermission": "read_write"}, ownership="managed"
        )
        result, repo, upgrade, _ = self._run(worker, record)
        assert result["settingsMigrated"] is False
        updates = repo.update_connector.call_args.args[2]
        assert updates["config"] == {"bucketName": BUCKET, "uploadPermission": "read_write"}
        assert updates["ownership"] == "managed"
        assert updates["bucket_name"] is None
        upgrade.assert_called_once()

    def test_settings_4_0_0_refuses_are_not_written(self, worker):
        record = _legacy_provisioned(prefix="x" * 2000)  # over 4.0.0's max_length
        result, repo, upgrade, _ = self._run(worker, record)
        assert (result["status"], result["reason"]) == ("failed", "INVALID_CONFIG")
        assert _written(repo) == [{"ownership": "customer"}]
        upgrade.assert_not_called()

    def test_a_managed_record_that_cannot_migrate_still_cannot_be_deleted(self, worker):
        """The delete guard reads ``ownership``: it is written first, on its own."""
        record = _legacy_provisioned(bucket_ownership="managed", prefix="x" * 2000)
        result, repo, _, _ = self._run(worker, record)
        assert result["status"] == "failed"
        assert _written(repo) == [{"ownership": "managed"}]

    def test_a_record_without_a_bucket_is_not_written(self, worker):
        result, repo, _, _ = self._run(worker, _legacy_provisioned(bucket_name=""))
        assert result["reason"] == "NOT_DERIVABLE"
        assert _written(repo) == [{"ownership": "customer"}]

    def test_a_record_edited_meanwhile_is_left_for_the_next_run(self, worker):
        with (
            patch.object(worker, "repository") as repo,
            patch.object(worker, "_worker_max_concurrency", return_value=None),
            patch.object(worker, "upgrade") as upgrade,
        ):
            repo.get_connector.return_value = _legacy_provisioned()
            repo.get_version_from_catalog.return_value = version_entry("s3", "1.0.0")
            repo.update_connector.return_value = None  # the condition failed
            result = worker.handler(dict(self.EVENT), MagicMock())
        assert result["reason"] == "CHANGED_CONCURRENTLY"
        upgrade.assert_not_called()

    def test_a_failed_upgrade_is_reported_with_its_reason(self, worker):
        result, _, _, _ = self._run(
            worker,
            _legacy_provisioned(),
            upgrade_result={"status": "failed", "reason": "INVALID_CONFIG"},
        )
        assert (result["status"], result["reason"]) == ("failed", "INVALID_CONFIG")

    def test_an_unprovisioned_record_gets_settings_and_no_upgrade(self, worker):
        record = _legacy_provisioned()
        record.pop("lambda_function_name")
        record.pop("event_source_mapping_uuid")
        result, repo, upgrade, _ = self._run(worker, record)
        assert result["status"] == "migrated"
        assert _written(repo)[-1]["config"]["bucketName"] == BUCKET
        upgrade.assert_not_called()

    def test_a_newer_worker_is_never_moved_back(self, worker):
        record = _provisioned(deployed_version="s3#4.1.0", ownership="customer")
        result, repo, upgrade, _ = self._run(worker, record)
        assert result["status"] == "migrated"
        repo.update_connector.assert_not_called()
        upgrade.assert_not_called()

    @pytest.mark.parametrize(
        ("record", "reason"),
        [
            (None, "NOT_FOUND"),
            (_item(status="deleted"), "NOT_FOUND"),
            (_item(connector_type="tams"), "NOT_S3"),
        ],
    )
    def test_what_is_skipped(self, worker, record, reason):
        result, repo, _, _ = self._run(worker, record)
        assert (result["status"], result["reason"]) == ("skipped", reason)
        repo.update_connector.assert_not_called()

    def test_a_target_missing_from_the_catalog_touches_nothing(self, worker):
        result, repo, _, _ = self._run(worker, _legacy_provisioned(), entry=None)
        assert result["reason"] == "VERSION_NOT_IN_CATALOG"
        repo.update_connector.assert_not_called()


class TestRoleRegistration:
    """A same-account connector role carries the stack-owned boundary, so its teardown
    row records it."""

    ROLE_ARN = "arn:aws:iam::123456789012:role/ml-dev-connector-c1234567-role"

    def _registered_role(self, flow, role_arn):
        registry = MagicMock()
        with patch.object(flow, "_connector_registry", return_value=registry):
            flow._register_connector_runtime_resources(
                tenant_id="t-1",
                connector_id="c-1",
                resources={"connector_role_arn": role_arn},
                user_id="u-1",
            )
        (call,) = [
            c for c in registry.register.call_args_list if c.kwargs["resource_type"] == "iam_role"
        ]
        return call.kwargs

    def test_a_same_account_role_is_registered_with_its_boundary(self, flow, monkeypatch):
        monkeypatch.setenv("AWS_ACCOUNT_ID", "123456789012")
        kwargs = self._registered_role(flow, self.ROLE_ARN)
        assert kwargs["physical_id"] == "ml-dev-connector-c1234567-role"
        assert kwargs["permissions_boundary_arn"] == os.environ["CONNECTOR_ROLE_BOUNDARY_ARN"]

    def test_a_satellite_role_records_no_boundary(self, flow, monkeypatch):
        monkeypatch.setenv("AWS_ACCOUNT_ID", "999999999999")
        assert self._registered_role(flow, self.ROLE_ARN)["permissions_boundary_arn"] == ""


class TestPurgeRowsAction:
    """``action=purge-rows``: the rest of a forced delete's row sweep."""

    EVENT = {"action": "purge-rows", "tenantId": "t-1", "connectorId": "c-1", "userId": "u-1"}

    def _context(self, remaining_ms: int = 300_000):
        return SimpleNamespace(get_remaining_time_in_millis=lambda: remaining_ms)

    def test_a_live_connectors_rows_are_never_removed(self, worker):
        with patch.object(worker, "repository") as repo:
            repo.is_deleted.return_value = False
            result = worker.handler(dict(self.EVENT), self._context())
        assert result["reason"] == "NOT_DELETED"
        repo.delete_partition_rows.assert_not_called()

    def test_a_deleted_connectors_rows_are_removed_but_its_record(self, worker):
        from connectors.domain import force_delete

        with (
            patch.object(worker, "repository") as repo,
            patch("webhook_flow.dispatch_provisioning") as dispatch,
        ):
            repo.is_deleted.return_value = True
            repo.delete_partition_rows.return_value = (40, True)
            result = worker.handler(dict(self.EVENT), self._context())
        assert result == {"connectorId": "c-1", "status": "purged", "removed": 40}
        assert repo.delete_partition_rows.call_args.kwargs["keep"]("INFO") is True
        assert repo.delete_partition_rows.call_args.kwargs["keep"]("FILE#1") is False
        assert force_delete.keeps_row("SYNC#x")
        dispatch.assert_not_called()

    def test_it_sends_itself_again_when_its_time_runs_out(self, worker):
        with (
            patch.object(worker, "repository") as repo,
            patch("webhook_flow.dispatch_provisioning") as dispatch,
        ):
            repo.is_deleted.return_value = True
            repo.delete_partition_rows.return_value = (500, False)
            result = worker.handler(dict(self.EVENT), self._context(30_000))
        assert result["status"] == "continued"
        dispatch.assert_called_once_with(self.EVENT)
        assert repo.delete_partition_rows.call_args.kwargs["out_of_time"]() is True
