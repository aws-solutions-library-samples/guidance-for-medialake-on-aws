"""The provisioning flow of a type that declares ``landing_bucket``.

The shape comes from the declaration, so these tests use a throwaway type definition
(``fake-landing``) and run it under another type's name as well: nothing in the flow may
read the name.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tests._support import fake_landing
from tests._support.connector_templates import version_entry

SRC = Path(__file__).resolve().parents[3] / "src" / "connectors"
for _p in (str(SRC / "api"), str(SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_handler_stub = MagicMock()
_handler_stub._parse_lambda_layers = lambda: []
sys.modules.setdefault("handler", _handler_stub)

ACCOUNT = "123456789012"
BUCKET = "ml-dev-connector-c-1-x1234567"


def _template(**changes):
    """The shared ``fake-landing`` type (``tests/_support/fake_landing.py``), with changes."""
    return fake_landing.template(**changes)


def _without_setup(template):
    """``template`` as a type that needs nothing from the customer (no ``setup``, so no
    settings typed back after a deploy)."""
    template["capabilities"] = ["poll", "notify", "sync"]
    template.pop("setup")
    template["parameters"] = [
        p for p in template["parameters"] if p["name"] not in ("clientId", "audience")
    ]
    return template


INFRA = {
    "sqsQueueUrl": "https://sqs/q",
    "sqsQueueArn": "arn:aws:sqs:us-east-1:123456789012:ml-dev-connector-c-1-ingestion",
    "dlqTier1Url": "https://sqs/dlq",
    "dlqTier1Arn": "arn:aws:sqs:us-east-1:123456789012:ml-dev-connector-c-1-dlq",
    "eventBridgeRuleName": "rule",
    "eventSourceMappingUUID": "esm-ingest",
    "ingestFunctionName": "ml-dev-connector-c-1-ingest",
    "ingestFunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:ml-dev-connector-c-1-ingest",
    "lambdaFunctionName": "ml-dev-connector-c-1-poll",
    "lambdaFunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:ml-dev-connector-c-1-poll",
    "connectorRoleArn": "arn:aws:iam::123456789012:role/ml-dev-connector-c-1-role",
    "tickScheduleName": "ml-dev-connector-c-1-tick",
    "deployedVersion": "fake-landing#1.0.0",
    "landingBucketName": BUCKET,
    "landingBucketRegion": "us-east-1",
}


@pytest.fixture
def flow(monkeypatch):
    import provisioning_flow

    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-bus")
    monkeypatch.setenv("LANDING_BUCKET_KMS_KEY_ARN", "arn:aws:kms:us-east-1:1:key/k")
    monkeypatch.setenv("CONNECTOR_TICK_ROLE_ARN", "arn:aws:iam::1:role/ml-dev-tick")
    monkeypatch.setenv("ASSET_API_EXECUTE_ARN", "arn:aws:execute-api:us-east-1:1:api1/v1/*/assets*")
    monkeypatch.delenv("INTEGRATION_API_EXECUTE_ARN", raising=False)
    monkeypatch.delenv("INTEGRATIONS_CMK_ARN", raising=False)
    monkeypatch.setattr(provisioning_flow, "CONNECTORS_TABLE", "ml-dev-connectors")
    monkeypatch.setattr(provisioning_flow, "base_url_configured", lambda: True)
    monkeypatch.setattr(provisioning_flow, "get_base_url", lambda: "https://api.example/v1")
    monkeypatch.setattr(provisioning_flow, "_parse_lambda_layers", lambda: ["layer-1"])
    return provisioning_flow


def _item(**overrides):
    item = {
        "connector_id": "c-1",
        "tenant_id": "t-1",
        "name": "Studio bucket",
        "connector_type": "fake-landing",
        "status": "provisioning",
        "config": {"projectId": "demo", "sourceBucket": "src"},
    }
    item.update(overrides)
    return item


def _run(flow, item, *, template=None, ingest="published", provision=None, verified=True):
    from domain.naming import ConnectorResourceNames

    with (
        patch.object(flow, "repository") as repo,
        patch.object(flow, "provisioner") as prov,
        patch.object(flow, "_register_connector_runtime_resources") as register,
        patch.object(flow, "_gate_activation_on_connectivity") as gate,
        patch.object(flow, "_set_intake") as set_intake,
        patch.object(flow, "_eventbridge_ready", return_value=verified),
        patch.object(flow, "clear_unfinished_build", return_value=[]),
    ):
        prov._region = "us-east-1"
        prov.account_id = ACCOUNT
        prov._names = ConnectorResourceNames.from_env()
        entry = MagicMock(
            connector_type="fake-landing",
            version="1.0.0",
            s3_bucket="artifact-bucket",
            s3_key="connectors/fake-landing/1.0.0/handler.zip",
            template=template or _template(),
        )
        repo.get_latest_version.return_value = entry
        repo.get_version_from_catalog.return_value = (
            version_entry("s3", "1.1.0") if ingest == "published" else None
        )
        repo.get_connector.return_value = {"connector_id": "c-1"}
        prov.provision_landing_connector.return_value = dict(INFRA)
        if provision is not None:
            prov.provision_landing_connector.side_effect = provision
        try:
            result = flow.provision_connector_infrastructure(
                tenant_id="t-1", connector_id="c-1", user_id="u-1", item=item
            )
        except Exception as exc:  # noqa: BLE001 — each test reads the outcome it expects
            result = exc
        return result, repo, prov, register, gate, set_intake


def _declaration(template=None):
    from domain.declaration import declaration_of

    return declaration_of(template or _template(), strict=True)


# ------------------------------------------------------------------ the plan keys


def test_the_plan_keys_of_a_landing_type_with_an_endpoint(flow):
    keys = flow.plan_keys_for(_declaration())
    assert keys[0] == "landing_bucket"
    assert "landing_endpoint" in keys
    assert keys.index("landing_endpoint") < keys.index("landing_tick_schedule")
    assert "landing_shape_result" not in keys  # bookkeeping is not a step


def test_a_landing_type_without_notify_has_no_endpoint_step(flow):
    template = _without_setup(_template())
    template["capabilities"] = ["poll", "sync"]
    template.pop("webhook")
    assert "landing_endpoint" not in flow.plan_keys_for(_declaration(template))


def test_the_other_shapes_keep_their_plan_keys(flow):
    from domain.declaration import declaration_of

    from tests._support.connector_templates import template

    s3 = flow.plan_keys_for(declaration_of(template("s3", "1.1.0")))
    tams = flow.plan_keys_for(declaration_of(template("tams", "1.0.0")))
    assert s3[0] == "dead_letter_queue"
    assert "landing_bucket" not in s3 + tams
    assert tams[-1] == "poll_shape_functions_result" or "tick_schedule" in tams


def test_the_step_keys_reach_the_run_block(flow):
    from domain import provisioning as run_state

    keys = flow.plan_keys_for(_declaration())
    assert run_state.step_keys_for(keys)[:2] == ["record", "landing_bucket"]
    assert run_state.total_steps(keys) == len(keys) + 4


# -------------------------------------------------------------- provisioning


def test_a_landing_type_is_provisioned_as_one_connector_with_two_functions(flow):
    item = _item()
    result, _repo, prov, _register, _gate, _intake = _run(flow, item)
    assert not isinstance(result, Exception), result
    prov.provision_connector.assert_not_called()
    prov.provision_poll_connector.assert_not_called()
    spec = prov.provision_landing_connector.call_args.args[0]
    from domain.naming import ConnectorResourceNames

    assert spec.bucket_name == ConnectorResourceNames.from_env().landing_bucket(
        "c-1", account_id=ACCOUNT, region="us-east-1"
    )
    assert spec.bucket_name.startswith("ml-dev-connector-c-1-x")
    assert spec.bucket_region == "us-east-1"
    assert spec.kms_key_arn == "arn:aws:kms:us-east-1:1:key/k"
    # The ingest function is the pinned package of the pinned version.
    assert spec.queue.version_s3_key == "connectors/s3/1.1.0/handler.zip"
    assert spec.queue.deployed_version == "s3#1.1.0"
    assert spec.queue.bucket_name == spec.bucket_name
    # The control function is the type's own.
    assert spec.poll.version_s3_key == "connectors/fake-landing/1.0.0/handler.zip"
    assert spec.poll.deployed_version == "fake-landing#1.0.0"
    assert spec.poll.connector_config["projectId"] == "demo"
    assert spec.endpoint is not None


def test_the_ingest_package_is_looked_up_by_what_the_declaration_pins(flow):
    template = _template(
        landing_bucket={"ingest": {"connector": "other-ingest", "version": "2.3.4"}}
    )
    _result, repo, _prov, *_ = _run(flow, _item(), template=template)
    repo.get_version_from_catalog.assert_called_once_with("other-ingest", "2.3.4")


def test_an_unpublished_ingest_package_fails_clearly_before_anything_is_built(flow):
    item = _item()
    result, repo, prov, _register, _gate, _intake = _run(flow, item, ingest="missing")
    assert isinstance(result, flow.NoIngestVersionError)
    assert result.code == "NO_INGEST_VERSION"
    assert result.http_status == 409
    assert "s3#1.1.0" in str(result)
    prov.provision_landing_connector.assert_not_called()
    written = [c.args[2] for c in repo.update_connector.call_args_list]
    assert any(w.get("status") == "error" and "s3#1.1.0" in w["status_message"] for w in written)


def test_the_ingest_settings_are_the_empty_filter_and_the_declared_dedup_strategy(flow):
    template = _template()
    template["parameters"].append(
        {
            "name": "dedupStrategy",
            "type": "select",
            "label": "Duplicates",
            "default": "link_and_review",
            "options": [
                {"value": "link_and_review", "label": "A"},
                {"value": "prevent", "label": "B"},
            ],
        }
    )
    item = _item(config={"projectId": "demo", "sourceBucket": "src", "dedupStrategy": "prevent"})
    # Whatever the settings, the ingest function is given these two and nothing else.
    _result, _repo, prov, *_ = _run(flow, item, template=template)
    assert prov.provision_landing_connector.call_args.args[0].queue.connector_config == {
        "prefixFilter": {"include": [], "exclude": []},
        "dedupStrategy": "prevent",
    }


def test_a_type_that_declares_no_dedup_setting_passes_none(flow):
    _result, _repo, prov, *_ = _run(flow, _item())
    assert prov.provision_landing_connector.call_args.args[0].queue.connector_config == {
        "prefixFilter": {"include": [], "exclude": []}
    }


def test_the_shape_follows_the_declaration_whatever_the_type_is_called(flow):
    for name in ("fake-landing", "s3", "tams", "anything-else"):
        _result, _repo, prov, *_ = _run(flow, _item(connector_type=name))
        prov.provision_landing_connector.assert_called_once()
        prov.provision_connector.assert_not_called()
        prov.provision_poll_connector.assert_not_called()


def test_the_record_gets_the_landing_attributes(flow):
    item = _item()
    _run(flow, item)
    assert item["landing_bucket_name"] == BUCKET
    assert item["landing_bucket_region"] == "us-east-1"
    assert item["ingest_function_name"] == INFRA["ingestFunctionName"]
    assert item["ingest_function_arn"] == INFRA["ingestFunctionArn"]
    # ``lambda_function_name`` is the control worker.
    assert item["lambda_function_name"] == INFRA["lambdaFunctionName"]
    assert item["sqs_queue_arn"] == INFRA["sqsQueueArn"]
    assert item["event_source_mapping_uuid"] == "esm-ingest"
    assert item["tick_schedule_name"] == INFRA["tickScheduleName"]


def test_a_type_with_an_endpoint_keeps_its_address_where_webhook_mode_does(flow):
    infra = {
        **INFRA,
        "webhookEndpointId": "ep-1",
        "webhookEndpointUrl": "https://hooks.example/hooks/ep-1",
        "hooksQueueUrl": "https://sqs/hooks",
        "hooksMappingUUID": "esm-hooks",
    }
    item = _item()
    _run(flow, item, provision=lambda _spec: dict(infra))
    assert item["webhook"]["state"] == "active"
    assert "attempt_id" in item["webhook"]
    assert item["webhook_endpoint_id"] == "ep-1"
    assert item["webhook_endpoint_url"] == "https://hooks.example/hooks/ep-1"
    assert item["hooks_queue_url"] == "https://sqs/hooks"
    assert item["hooks_event_source_mapping_uuid"] == "esm-hooks"


def test_a_type_without_an_endpoint_writes_no_webhook_block(flow):
    template = _without_setup(_template())
    template["capabilities"] = ["poll", "sync"]
    template.pop("webhook")
    item = _item()
    _run(flow, item, template=template)
    assert "webhook" not in item


def test_a_failure_is_the_classified_provisioning_failure_and_marks_the_record(flow):
    result, repo, _prov, register, gate, _intake = _run(
        flow, _item(), provision=RuntimeError("no tick role")
    )
    assert isinstance(result, flow.ProvisioningFailedError)
    register.assert_not_called()
    gate.assert_not_called()
    assert any(c.args[2].get("status") == "error" for c in repo.update_connector.call_args_list)


# ----------------------------------------------------------------- the end state


def test_a_type_that_declares_setup_ends_awaiting_setup_with_intake_paused(flow):
    item = _item()
    result, _repo, prov, _register, gate, set_intake = _run(flow, item)
    assert not isinstance(result, Exception), result
    gate.assert_not_called()  # no connectivity gate: nothing is connected yet
    update = set_intake.call_args.args[3]
    assert update["status"] == "awaiting_setup"
    assert update["status_message"] == ""
    assert update["provisioning"]["state"] == "succeeded"
    assert set_intake.call_args.kwargs["reason"] == "awaiting_setup"
    # Intake paused: the ingest mapping and the tick schedule are off; the hooks stay up.
    prov.lambda_client.update_event_source_mapping.assert_called_once_with(
        UUID="esm-ingest", Enabled=False
    )
    prov.set_tick_schedule_enabled.assert_called_once_with(
        "ml-dev-connector-c-1-tick", enabled=False
    )
    # No endpoint in the default answer, so none is paused here (see the next test).
    assert result["tick_schedule_name"] == INFRA["tickScheduleName"]


def test_a_setup_type_leaves_its_endpoint_paused_and_the_record_names_address_and_role(flow):
    infra = {
        **INFRA,
        "webhookEndpointId": "ep-1",
        "webhookEndpointUrl": "https://hooks.example/hooks/ep-1",
    }
    item = _item()
    with patch("webhook_endpoints.set_endpoint_status") as paused:
        _run(flow, item, provision=lambda _spec: dict(infra))
    paused.assert_called_once_with("t-1", "ep-1", "paused")
    assert item["webhook_endpoint_url"] == "https://hooks.example/hooks/ep-1"
    assert item["connector_role_arn"] == INFRA["connectorRoleArn"]


def test_a_type_without_setup_leaves_its_endpoint_active(flow):
    infra = {**INFRA, "webhookEndpointId": "ep-1", "webhookEndpointUrl": "u"}
    with patch("webhook_endpoints.set_endpoint_status") as paused:
        _run(flow, _item(), template=_without_setup(_template()), provision=lambda _s: dict(infra))
    paused.assert_not_called()


def test_the_connectivity_check_is_skipped_for_a_type_that_declares_setup(flow):
    with patch.object(flow, "_eventbridge_ready") as ready:
        _run(flow, _item(), verified=False)
    ready.assert_not_called()


def test_a_type_without_setup_ends_active_exactly_as_today(flow):
    template = _without_setup(_template())
    item = _item()
    _result, _repo, prov, _register, gate, set_intake = _run(flow, item, template=template)
    set_intake.assert_not_called()
    kwargs = gate.call_args.kwargs
    assert kwargs["passed"] is True
    assert kwargs["provisioning"]["state"] == "succeeded"
    prov.lambda_client.update_event_source_mapping.assert_not_called()
    prov.set_tick_schedule_enabled.assert_not_called()


def test_a_type_without_setup_whose_bucket_is_not_confirmed_stays_paused_by_the_gate(flow):
    template = _without_setup(_template())
    _result, _repo, _prov, _register, gate, _intake = _run(
        flow, _item(), template=template, verified=False
    )
    assert gate.call_args.kwargs["passed"] is False


# ---------------------------------------------------------- the lifecycle event


def test_awaiting_setup_records_the_paused_event_not_the_enabled_one(flow):
    from domain import lifecycle_events

    item = _item()
    seen = []

    def recording(event_type, user_id, *, extra=None):
        seen.append((event_type, extra))
        return (lambda after: []), []

    with (
        patch.object(flow, "repository") as repo,
        patch.object(flow, "recording", recording),
        patch.object(flow, "connector_outbox"),
    ):
        repo.get_connector.return_value = item
        repo.apply_change.return_value = {"config_rev": 1}
        flow._set_intake(
            "t-1",
            "u-1",
            item,
            {"status": "awaiting_setup", "status_message": ""},
            reason="awaiting_setup",
        )
    assert seen == [(lifecycle_events.DISABLED, {"reason": "awaiting_setup"})]
    assert item["status"] == "awaiting_setup"


def test_an_active_verdict_still_records_the_enabled_event(flow):
    from domain import lifecycle_events

    seen = []

    def recording(event_type, user_id, *, extra=None):
        seen.append((event_type, extra))
        return (lambda after: []), []

    item = _item()
    with (
        patch.object(flow, "repository") as repo,
        patch.object(flow, "recording", recording),
        patch.object(flow, "connector_outbox"),
    ):
        repo.get_connector.return_value = item
        repo.apply_change.return_value = {"config_rev": 1}
        flow._set_intake("t-1", "u-1", item, {"status": "active"})
    assert seen == [(lifecycle_events.ENABLED, {"reason": "connectivity"})]


# -------------------------------------------------------- the record's resources


def test_the_runtime_rows_cover_the_landing_resources(flow):
    rows = flow._runtime_rows(
        {
            "lambda_function_name": "ctl",
            "ingest_function_name": "ing",
            "ingest_function_arn": "arn:ing",
            "hooks_queue_url": "https://sqs.us-east-1.amazonaws.com/1/ml-dev-connector-c-1-hooks.fifo",
            "hooks_dlq_url": "https://sqs.us-east-1.amazonaws.com/1/ml-dev-connector-c-1-hooks-dlq.fifo",
            "hooks_event_source_mapping_uuid": "esm-hooks",
            "webhook_key_secret_arn": "arn:aws:secretsmanager:us-east-1:1:secret:ml-dev/t/connector/c-1/webhook-key-AbCdEf",
        }
    )
    found = {(str(t), p) for t, p, _arn, _f in rows}
    assert ("lambda", "ctl") in found and ("lambda", "ing") in found
    assert ("log_group", "/aws/lambda/ing") in found
    assert ("sqs_queue", "ml-dev-connector-c-1-hooks.fifo") in found
    assert ("sqs_queue", "ml-dev-connector-c-1-hooks-dlq.fifo") in found
    assert ("event_source_mapping", "esm-hooks") in found
    assert ("secret", "ml-dev/t/connector/c-1/webhook-key") in found


def test_the_teardown_resources_of_a_landing_connector(flow):
    item = _item(
        ingest_function_name="ing",
        landing_bucket_name=BUCKET,
        hooks_event_source_mapping_uuid="esm-hooks",
        webhook_endpoint_id="ep-1",
        hooks_queue_url="https://sqs/hooks",
        hooks_dlq_url="https://sqs/hooks-dlq",
        webhook_key_secret_arn="arn:secret",
    )
    assert flow.landing_teardown_resources(item) == {
        "ingestFunctionName": "ing",
        "landingBucketName": BUCKET,
        "hooksMappingUUID": "esm-hooks",
        "webhookEndpointId": "ep-1",
        "hooksQueueUrl": "https://sqs/hooks",
        "hooksDlqUrl": "https://sqs/hooks-dlq",
        "webhookKeySecretArn": "arn:secret",
        "tenantId": "t-1",
    }
    assert flow.landing_teardown_resources(_item()) == {}


def test_the_role_refresh_of_a_landing_connector_writes_the_landing_policy(flow, monkeypatch):
    from domain.declaration import declaration_of

    handler = sys.modules["handler"]
    monkeypatch.setattr(
        handler, "declaration_for", lambda item: declaration_of(_template()), raising=False
    )
    item = _item(
        lambda_function_name="ctl",
        tick_schedule_name="tick",
        landing_bucket_name=BUCKET,
        sqs_queue_arn="arn:aws:sqs:us-east-1:1:ing",
        dlq_tier1_arn="arn:aws:sqs:us-east-1:1:dlq",
    )
    with patch.object(flow, "provisioner") as prov:
        prov._region = "us-east-1"
        prov.account_id = ACCOUNT
        from domain.naming import ConnectorResourceNames

        prov._names = ConnectorResourceNames.from_env()
        assert flow.refresh_connector_role_policy(item) is True
    kwargs = prov.refresh_landing_role_policy.call_args.kwargs
    assert kwargs["tenant_id"] == "t-1"
    grants = kwargs["grants"]
    assert grants.bucket_name == BUCKET
    assert grants.queue.queue_arn == "arn:aws:sqs:us-east-1:1:ing"
    prov.refresh_poll_role_policy.assert_not_called()
    prov.refresh_connector_role_policy.assert_not_called()
