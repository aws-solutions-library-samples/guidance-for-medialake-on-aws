"""``scripts/teardown-sweep-orphans.py`` sweeps the PLATFORM model rows.

The script is the fallback for a DeprovisionStack sweep that did not run. Deployment-
wide model resources — endpoints bill per instance-hour — are ``PLATFORM`` rows in
``models-runtime``; these tests pin that the script's row filter selects exactly
those, in the sweeper's order, for both ``--apply`` (the sweep) and ``--verify`` (the
live-row count), and that its standalone copies of the sentinel and the order agree
with ``shared_utilities``.
"""

from __future__ import annotations

import importlib.util
import pathlib
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from shared_utilities.reserved_tenants import PLATFORM_TENANT_ID
from shared_utilities.runtime_registry import DELETION_ORDER, ResourceType

SCRIPT = pathlib.Path(__file__).resolve().parents[3] / "scripts" / "teardown-sweep-orphans.py"


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("teardown_sweep_orphans", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _row(resource_type: str, physical_id: str, tenant: str | None = "PLATFORM", **kw):
    row = {
        "table": kw.pop("table", "ml2-dev-models-runtime"),
        "resource_type": resource_type,
        "physical_id": physical_id,
        "extra": kw.pop("extra", {}),
    }
    if tenant is not None:
        row["tenant_id"] = tenant
    row.update(kw)
    return row


SCALING = {
    "service_namespace": "sagemaker",
    "resource_id": "endpoint/ml2-dev-model-a-ep/variant/AllTraffic",
    "scalable_dimension": "sagemaker:variant:DesiredInstanceCount",
}


class TestStandaloneCopiesMatchSharedUtilities:
    def test_platform_sentinel(self, script):
        assert script.PLATFORM_TENANT_ID == PLATFORM_TENANT_ID

    def test_model_order_mirrors_deletion_order(self, script):
        ranks = [DELETION_ORDER[ResourceType(t)] for t in script.MODEL_SWEEP_ORDER]
        assert ranks == sorted(ranks)
        assert set(script.MODEL_SWEEP_ORDER) == {
            "cloudwatch_alarm",
            "autoscaling_target",
            "sagemaker_endpoint",
            "sagemaker_endpoint_config",
            "sagemaker_model",
        }

    def test_models_runtime_is_snapshotted(self, script):
        assert "models-runtime" in script.SERVICE_TABLE_SHORT_NAMES


class TestPlatformRowFilter:
    def test_selects_platform_model_rows_in_deletion_order(self, script):
        registry = [
            _row("sagemaker_model", "ml2-dev-model-a"),
            _row("sagemaker_endpoint", "ml2-dev-model-a-ep"),
            _row("cloudwatch_alarm", "ml2-dev-model-a-5xx"),
            _row("sagemaker_endpoint_config", "ml2-dev-model-a-cfg"),
            _row("autoscaling_target", SCALING["resource_id"], extra=SCALING),
        ]
        selected = script.select_platform_model_rows(registry)
        assert [r["resource_type"] for r in selected] == list(script.MODEL_SWEEP_ORDER)

    def test_tenant_rows_are_never_selected(self, script):
        registry = [
            _row("sagemaker_endpoint", "ml2-dev-model-t-ep", tenant="t-123"),
            _row(
                "cloudwatch_alarm", "ml2-dev-pipe-alarm", tenant="t-123", table="ml2-dev-pipelines"
            ),
        ]
        assert script.select_platform_model_rows(registry) == []

    def test_non_model_platform_rows_are_left_to_the_other_sweeps(self, script):
        assert script.select_platform_model_rows([_row("lambda", "ml2-dev-model-fn")]) == []

    @pytest.mark.parametrize("spelling", ["PLATFORM", "platform", " Platform "])
    def test_platform_matches_case_insensitively(self, script, spelling):
        rows = script.select_platform_model_rows([_row("sagemaker_model", "m", tenant=spelling)])
        assert len(rows) == 1

    def test_owner_recovered_from_pk_when_tenant_id_absent(self, script):
        row = _row("sagemaker_model", "m", tenant=None, table="ml2-dev-other", PK="TENANT#PLATFORM")
        assert script.select_platform_model_rows([row]) == [row]

    def test_legacy_snapshot_row_from_models_runtime_is_selected(self, script):
        """Pre-tenant_id snapshots: models-runtime holds only PLATFORM rows by design."""
        legacy = _row("sagemaker_endpoint", "ml2-dev-model-a-ep", tenant=None)
        elsewhere = _row("sagemaker_endpoint", "x", tenant=None, table="ml2-dev-pipelines")
        assert script.select_platform_model_rows([legacy, elsewhere]) == [legacy]

    def test_snapshot_records_the_owner(self, script):
        assert script.row_tenant_id({"PK": "TENANT#PLATFORM"}) == "PLATFORM"
        assert script.row_tenant_id({"tenant_id": "t-1", "PK": "TENANT#x"}) == "t-1"
        assert script.row_tenant_id({"PK": "OTHER#x"}) == ""


def _session(clients: dict[str, MagicMock]) -> MagicMock:
    session = MagicMock()
    session.client.side_effect = lambda name: clients[name]
    return session


class TestApplyAndVerifyUseTheFilter:
    def _registry(self):
        return [
            _row("sagemaker_model", "ml2-dev-model-a"),
            _row("sagemaker_endpoint", "ml2-dev-model-a-ep"),
            _row("autoscaling_target", SCALING["resource_id"], extra=SCALING),
            _row("sagemaker_endpoint", "ml2-dev-model-t-ep", tenant="t-123"),
        ]

    def test_dry_run_deletes_nothing(self, script):
        sm, aas = MagicMock(), MagicMock()
        failures: list[str] = []
        count = script.sweep_registry_models(
            _session({"sagemaker": sm, "application-autoscaling": aas}),
            self._registry(),
            False,
            failures,
        )
        assert count == 3
        sm.delete_endpoint.assert_not_called()
        aas.deregister_scalable_target.assert_not_called()

    def test_apply_deletes_platform_rows_in_order_and_skips_tenant_rows(self, script):
        calls: list[str] = []
        sm, aas = MagicMock(), MagicMock()
        aas.get_paginator.return_value.paginate.return_value = [
            {"ScalingPolicies": [{"PolicyName": "p"}]}
        ]
        aas.delete_scaling_policy.side_effect = lambda **kw: calls.append("policy")
        aas.deregister_scalable_target.side_effect = lambda **kw: calls.append("target")
        sm.delete_endpoint.side_effect = lambda **kw: calls.append(kw["EndpointName"])
        sm.delete_model.side_effect = lambda **kw: calls.append(kw["ModelName"])
        failures: list[str] = []
        done = script.sweep_registry_models(
            _session({"sagemaker": sm, "application-autoscaling": aas}),
            self._registry(),
            True,
            failures,
        )
        assert failures == []
        assert done == 3
        assert calls == ["policy", "target", "ml2-dev-model-a-ep", "ml2-dev-model-a"]
        sm.get_waiter.assert_called_once_with("endpoint_deleted")

    def test_sagemaker_could_not_find_is_already_gone_not_a_failure(self, script):
        sm = MagicMock()
        sm.delete_model.side_effect = ClientError(
            {"Error": {"Code": "ValidationException", "Message": 'Could not find model "x".'}},
            "DeleteModel",
        )
        failures: list[str] = []
        script.sweep_registry_models(
            _session({"sagemaker": sm}), [_row("sagemaker_model", "x")], True, failures
        )
        assert failures == []

    def test_verify_counts_live_platform_rows_only(self, script):
        sm, aas = MagicMock(), MagicMock()
        not_found = ClientError(
            {"Error": {"Code": "ValidationException", "Message": "Could not find endpoint"}},
            "DescribeEndpoint",
        )
        # PLATFORM endpoint is gone; PLATFORM model still exists; target still registered.
        sm.describe_endpoint.side_effect = not_found
        sm.describe_model.return_value = {"ModelName": "ml2-dev-model-a"}
        aas.describe_scalable_targets.return_value = {"ScalableTargets": [{"ResourceId": "x"}]}
        session = _session({"sagemaker": sm, "application-autoscaling": aas})
        live = sum(
            script._model_row_exists(session, row)  # noqa: SLF001
            for row in script.select_platform_model_rows(self._registry())
        )
        assert live == 2
        # The tenant row's endpoint was never asked about.
        names = [c.kwargs.get("EndpointName") for c in sm.describe_endpoint.call_args_list]
        assert names == ["ml2-dev-model-a-ep"]

    def test_verify_reports_the_new_categories(self, script):
        for category in (
            "sagemaker endpoints",
            "sagemaker endpoint configs",
            "sagemaker models",
            "autoscaling targets",
            "model alarms",
            "registry platform model rows still live",
        ):
            assert category in script.VERIFY_CATEGORIES
