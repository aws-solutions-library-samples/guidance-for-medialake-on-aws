"""Box 2.0.0 on the landing shape, end to end, with the real type definition.

The same moto stack as ``test_landing_end_to_end``: the real routes, the real provisioning
worker and flow, the real provisioner and repository. The type is the shipped
``extensions/connectors/box/2.0.0/template.yaml``, read as the version catalog stores it.
Two stand-ins, as there: the webhooks service and the control worker (which answers
``webhook_activate`` the way Box's worker does: it registers a store webhook and writes its
``WEBHOOK#`` row). The Box worker's own behaviour is covered by its suite
(``extensions/connectors/box/2.0.0/tests``).

Covered: create to ``active`` with no setup state, a landing bucket and one role; the three
functions; poll mode has no endpoint; webhook mode makes the endpoint and turning it off
removes it; pause and resume; delete keeps the bucket.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest
from moto import mock_aws

from connectors.domain.declaration import declaration_of
from connectors.domain.integration_fit import IntegrationFit
from tests._support.connector_templates import template
from tests.connectors.api.test_landing_end_to_end import (
    OFF,
    ON,
    TENANT,
    Stack,
    _statements,
    base_name,
    intake,
    landing_bucket_of,
)
from tests.connectors.api.test_landing_store_webhook import (
    register_store_hook,
    run_next,
)

BOX = "box"
INTEGRATION = "int-1"
INTEGRATION_SECRET = (
    "arn:aws:secretsmanager:us-east-1:123456789012:secret:ml-dev/tenant-a/integration/int-1-AbC123"
)


@pytest.fixture(scope="module")
def stack():
    with pytest.MonkeyPatch.context() as mp, mock_aws():
        saved = dict(sys.modules)
        try:
            built = Stack(mp)
            built.entries[BOX] = built._publish(BOX, "2.0.0", template=template(BOX, "2.0.0"))
            manage = sys.modules["routes.manage_connectors"]
            # The integrations service (a Box sign-in that can read, and holds a key).
            mp.setattr(
                manage,
                "lookup_integration",
                lambda _tenant, _integration: IntegrationFit(
                    provider="box",
                    auth_method="oauth2_authorization_code",
                    integration_type="storage_connector",
                ),
            )
            mp.setattr(
                manage,
                "test_integration",
                lambda *_a: SimpleNamespace(passed=True, reason="OK", message="ok"),
            )
            import webhook_flow  # noqa: PLC0415 — the runtime's bare module name

            mp.setattr(webhook_flow, "hooks_available", lambda: True)
            mp.setattr(webhook_flow, "_worker_client", built.worker)
            mp.setattr(webhook_flow, "ACTIVATION_PRE_WAIT", {"Delay": 1, "MaxAttempts": 5})
            mp.setattr(webhook_flow, "integration_secret_arn", lambda *_a: INTEGRATION_SECRET)
            built.webhook_flow = webhook_flow
            built.worker.handlers["webhook_activate"] = lambda name, _event: register_store_hook(
                built, name
            )
            # Box declares ``cleanup``: a delete asks the worker, until it answers done.
            built.worker.answers["cleanup"] = {"done": True, "phase": "done"}
            yield built
        finally:
            for name in list(sys.modules):
                if name not in saved:
                    del sys.modules[name]
            sys.modules.update(saved)


def create_box(stack: Stack, name: str, **config) -> tuple[int, dict]:
    return stack.call(
        "POST",
        "/connectors",
        {
            "name": name,
            "connectorType": BOX,
            "config": {"integrationId": INTEGRATION, **config},
        },
    )


def new_box(stack: Stack, name: str, **config) -> str:
    status, body = create_box(stack, name, **config)
    assert status == 202, body
    connector_id = body["data"]["connectorId"]
    stack.provision(connector_id)
    assert stack.record(connector_id)["status"] == "active", stack.record(connector_id).get(
        "status_message"
    )
    return connector_id


def webhook_mode(stack: Stack, name: str) -> str:
    connector_id = new_box(stack, name, ingestMode="webhook")
    answer = run_next(stack, connector_id, "webhook-activate")
    assert answer["status"] == "active", answer
    return connector_id


# --------------------------------------------------------------------- the type definition


def test_the_real_type_definition_is_a_landing_type_with_no_setup_and_no_copy_target():
    declaration = declaration_of(template(BOX, "2.0.0"), strict=True)
    assert declaration.landing_bucket.ingest_connector == "s3"
    assert declaration.setup is None
    assert declaration.source_storage.provider == "box"
    assert not hasattr(declaration, "copy_target")
    assert [f.name for f in declaration.functions] == ["copy", "report"]


# --------------------------------------------------------------------- create


def test_create_is_accepted_and_the_removed_settings_are_refused(stack):
    status, body = create_box(
        stack, "removed", destinationConnectorId="s3-1", destinationPrefix="p/"
    )
    assert status == 400, body
    status, body = create_box(stack, "plain")
    assert status == 202, body
    assert body["data"]["status"] == "provisioning"
    record = stack.record(body["data"]["connectorId"])
    assert record["source_storage"] == {"provider": "box"}
    assert not [k for k in record if "copy_target" in k]
    assert "destinationConnectorId" not in record["config"]


def test_provisioning_ends_active_with_no_setup_state(stack):
    connector_id = new_box(stack, "active")
    record = stack.record(connector_id)
    assert record["status"] == "active"
    assert record["provisioning"]["state"] == "succeeded"
    assert record["landing_bucket_name"] == landing_bucket_of(connector_id)
    assert record["deployed_version"] == "box#2.0.0"
    # No setup: the routes of a setup type answer 409, and the connector was never waiting.
    assert stack.call("GET", f"/connectors/{connector_id}/setup")[0] == 409
    assert stack.call("POST", f"/connectors/{connector_id}/setup/check")[0] == 409
    types = [
        e.event.detail_type
        for e in stack.events
        if json.loads(e.event.detail_json)["connector_id"] == connector_id
    ]
    assert types == ["ConnectorCreated", "ConnectorEnabled"]  # no awaiting_setup pause
    assert not [
        c for c in stack.worker.calls if c[1]["action"] == "check_setup" and connector_id in c[0]
    ]


def test_the_landing_bucket_is_its_storage_and_one_role_writes_nowhere_else(stack):
    connector_id = new_box(stack, "one-role")
    record = stack.record(connector_id)
    bucket = landing_bucket_of(connector_id)
    roots, _rev = stack.handler.repository.storage_registered(TENANT, bucket)
    assert roots == {connector_id: ""}
    assert stack.s3.get_bucket_versioning(Bucket=bucket)["Status"] == "Enabled"

    base = base_name(connector_id)
    roles = [
        r["RoleName"] for r in stack.iam.list_roles()["Roles"] if r["RoleName"].startswith(base)
    ]
    assert roles == [f"{base}-role"]
    name = stack.iam.list_role_policies(RoleName=roles[0])["PolicyNames"][0]
    document = stack.iam.get_role_policy(RoleName=roles[0], PolicyName=name)["PolicyDocument"]
    s3_statements = [
        s for s in _statements(document) if any(a.startswith("s3:") for a in s["Action"])
    ]
    assert s3_statements
    for statement in s3_statements:
        resources = statement["Resource"]
        resources = [resources] if isinstance(resources, str) else resources
        assert set(resources) <= {f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*"}, statement
    sids = {s["Sid"] for s in _statements(document)}
    assert not {"CopyTargetWrites", "CopyTargetKmsViaS3"} & sids
    assert record["lambda_function_name"] == f"{base}-poll"


def test_the_three_functions_of_box_exist_and_the_workers_know_their_bucket(stack):
    connector_id = new_box(stack, "functions")
    base = base_name(connector_id)
    functions = {
        f["FunctionName"]: f
        for f in stack.lam.list_functions()["Functions"]
        if f["FunctionName"].startswith(base)
    }
    # The ingest function (the S3 package), the control worker, and Box's two functions.
    assert set(functions) == {
        f"{base}-ingest",
        f"{base}-poll",
        f"{base}-fn-copy",
        f"{base}-fn-report",
    }
    bucket = landing_bucket_of(connector_id)
    for name in (f"{base}-poll", f"{base}-fn-copy", f"{base}-fn-report"):
        variables = functions[name]["Environment"]["Variables"]
        assert variables["LANDING_BUCKET"] == bucket, name
        assert not [v for v in variables if v.startswith("COPY_TARGET")], name
    record = stack.record(connector_id)
    assert record["ingest_function_name"] == f"{base}-ingest"
    assert stack.lam.get_event_source_mapping(UUID=record["event_source_mapping_uuid"])[
        "FunctionArn"
    ].endswith(f"{base}-ingest")


# --------------------------------------------------------------------- poll and webhook mode


def test_poll_mode_has_no_endpoint_and_all_switches_are_on(stack):
    connector_id = new_box(stack, "poll")
    record = stack.record(connector_id)
    assert intake(stack, connector_id) == {**ON, "endpoint": "none"}
    assert stack.webhooks.of(TENANT, connector_id) is None
    for field in ("hooks_queue_url", "webhook_endpoint_id", "webhook_key_secret_arn", "webhook"):
        assert not record.get(field), field


def test_turning_webhook_mode_on_makes_the_endpoint_and_off_removes_it(stack):
    connector_id = new_box(stack, "toggle")
    assert stack.webhooks.of(TENANT, connector_id) is None

    status, body = stack.call(
        "PATCH", f"/connectors/{connector_id}", {"config": {"ingestMode": "webhook"}}
    )
    assert status == 200, body
    assert run_next(stack, connector_id, "webhook-activate")["status"] == "active"
    record = stack.record(connector_id)
    endpoint = stack.webhooks.of(TENANT, connector_id)
    assert endpoint["status"] == "active" and endpoint["profile"] == "box"
    assert record["webhook"]["state"] == "active"
    assert record["webhook_endpoint_url"] == endpoint["url"]
    # Box keeps its signing keys on the integration: the platform made no key secret.
    assert not record.get("webhook_key_secret_arn")
    # The hooks queue feeds the control worker; the ingest function keeps its own trigger.
    mapping = stack.lam.get_event_source_mapping(UUID=record["hooks_event_source_mapping_uuid"])
    assert mapping["FunctionArn"].endswith(f"{base_name(connector_id)}-poll")
    assert intake(stack, connector_id) == ON

    status, body = stack.call(
        "PATCH", f"/connectors/{connector_id}", {"config": {"ingestMode": "poll"}}
    )
    assert status == 200, body
    assert run_next(stack, connector_id, "webhook-deactivate")["status"] == "deactivated"
    record = stack.record(connector_id)
    assert stack.webhooks.of(TENANT, connector_id) is None
    for field in ("hooks_queue_url", "webhook_endpoint_id", "webhook"):
        assert not record.get(field), field
    assert intake(stack, connector_id) == {**ON, "endpoint": "none"}
    assert stack.s3.head_bucket(Bucket=landing_bucket_of(connector_id))


# --------------------------------------------------------------------- pause and resume


def test_pause_and_resume_in_poll_mode_move_the_trigger_and_the_tick(stack):
    connector_id = new_box(stack, "pause-poll")
    assert stack.call("POST", f"/connectors/{connector_id}/disable")[0] == 200
    assert stack.record(connector_id)["status"] == "inactive"
    assert intake(stack, connector_id) == {**OFF, "endpoint": "none"}
    assert stack.call("POST", f"/connectors/{connector_id}/enable")[0] == 200
    assert stack.record(connector_id)["status"] == "active"
    assert intake(stack, connector_id) == {**ON, "endpoint": "none"}


def test_box_has_no_key_of_its_own_to_rotate(stack):
    connector_id = webhook_mode(stack, "no-key")

    status, body = stack.call("POST", f"/connectors/{connector_id}/webhook/rotate")

    assert status == 409, body
    assert body["error"]["code"] == "WEBHOOK_KEY_ON_INTEGRATION"


def test_pause_and_resume_in_webhook_mode_move_the_endpoint_too(stack):
    connector_id = webhook_mode(stack, "pause-hooks")
    assert stack.call("POST", f"/connectors/{connector_id}/disable")[0] == 200
    assert intake(stack, connector_id) == OFF
    assert stack.worker.actions("webhook_pause")
    assert stack.call("POST", f"/connectors/{connector_id}/enable")[0] == 200
    assert intake(stack, connector_id) == ON
    assert stack.worker.actions("webhook_resume")


# --------------------------------------------------------------------- delete


def test_delete_keeps_the_landing_bucket_and_removes_the_rest(stack):
    connector_id = webhook_mode(stack, "delete")
    base = base_name(connector_id)
    bucket = landing_bucket_of(connector_id)
    status, body = stack.call(
        "DELETE", f"/connectors/{connector_id}", {"confirm": True, "mode": "keep_assets"}
    )
    assert status == 200, body
    # The worker was asked to clean up (its Box webhooks and open uploads) before the delete.
    assert any(
        event["action"] == "cleanup" and name.endswith(f"{base}-poll")
        for name, event in stack.worker.calls
    )
    assert {"resourceType": "s3_bucket", "physicalId": bucket} in body["data"]["kept"]
    assert stack.s3.head_bucket(Bucket=bucket)
    assert stack.webhooks.of(TENANT, connector_id) is None
    assert not [
        f["FunctionName"]
        for f in stack.lam.list_functions()["Functions"]
        if f["FunctionName"].startswith(base)
    ]
    assert not [
        r["RoleName"] for r in stack.iam.list_roles()["Roles"] if r["RoleName"].startswith(base)
    ]
    assert stack.handler.repository.get_connector(connector_id, TENANT) is None
    # Nothing in the registry names the bucket for another connector to take either.
    roots, _rev = stack.handler.repository.storage_registered(TENANT, bucket)
    assert connector_id not in roots
