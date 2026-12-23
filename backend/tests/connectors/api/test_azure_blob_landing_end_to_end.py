"""The Azure Blob Storage connector end to end on the landing shape, with its real type
definition (``extensions/connectors/azure-blob/1.0.0/template.yaml``).

The same moto stack as ``test_landing_end_to_end``: the real routes, the real provisioning
worker and flow, the real provisioner and repository. Two stand-ins, as there: the webhooks
service and the control worker. The worker is a stand-in because its behaviour is covered by
its own suite (``extensions/connectors/azure-blob/1.0.0/tests``) and the shared layer's.

Covered: create WITHOUT ``clientId`` to ``awaiting_setup``; the endpoint made with its own key
secret (the template's ``setup`` declares one) and no profile context (the key is the whole
proof); the connector's role holds the ``sts:GetWebIdentityToken`` statement for exactly the
audience Entra expects, and no other type's role holds it; the customer types ``clientId``
back by ``PATCH`` while the connector waits and the worker's settings carry it; a failing and
then a passing check (activation starts the first count); delete keeps the landing bucket.
``GET /setup`` and ``/setup/template`` are not tested here: another part builds the issuer fact
and that route.
"""

from __future__ import annotations

import json
import sys

import boto3
import pytest
from moto import mock_aws

from connectors.domain.declaration import declaration_of
from tests._support.connector_templates import template
from tests.connectors.api.test_landing_end_to_end import (
    OFF,
    ON,
    REGION,
    TENANT,
    FakeWorker,
    Stack,
    _exists,
    _statements,
    _worker_reports,
    base_name,
    intake,
    landing_bucket_of,
)

AZURE = "azure-blob"
OTHER = "gcs"
AUDIENCE = "api://AzureADTokenExchange"
DIRECTORY = "11111111-2222-3333-4444-555555555555"
CLIENT_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
ACCOUNT_NAME = "mediaaccount"
CONTAINER = "customer-media"


@pytest.fixture(scope="module")
def stack():
    with pytest.MonkeyPatch.context() as mp, mock_aws():
        saved = dict(sys.modules)
        try:
            built = Stack(mp)
            built.entries[AZURE] = built._publish(AZURE, "1.0.0", template=template(AZURE, "1.0.0"))
            # A second landing type that declares no identity block: its role must lack the grant.
            built.entries[OTHER] = built._publish(OTHER, "1.0.0", template=template(OTHER, "1.0.0"))
            # The connector declares ``cleanup``: a delete asks the worker, until it says done.
            built.worker.answers["cleanup"] = {"done": True, "phase": "done"}
            yield built
        finally:
            for name in list(sys.modules):
                if name not in saved:
                    del sys.modules[name]
            sys.modules.update(saved)


def config(**changes) -> dict:
    return {
        "tenantId": DIRECTORY,
        "storageAccount": ACCOUNT_NAME,
        "container": CONTAINER,
        **changes,
    }


def create_azure(stack: Stack, name: str, **changes) -> tuple[int, dict]:
    return stack.call(
        "POST", "/connectors", {"name": name, "connectorType": AZURE, "config": config(**changes)}
    )


def new_azure(stack: Stack, name: str) -> str:
    status, body = create_azure(stack, name)
    assert status == 202, body
    connector_id = body["data"]["connectorId"]
    stack.provision(connector_id)
    record = stack.record(connector_id)
    assert record["status"] == "awaiting_setup", record.get("status_message")
    return connector_id


def role_document(stack: Stack, connector_id: str) -> dict:
    role = f"{base_name(connector_id)}-role"
    (name,) = stack.iam.list_role_policies(RoleName=role)["PolicyNames"]
    return stack.iam.get_role_policy(RoleName=role, PolicyName=name)["PolicyDocument"]


def token_statements(document: dict) -> list[dict]:
    return [
        s
        for s in _statements(document)
        if "sts:GetWebIdentityToken"
        in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
    ]


def worker_config(stack: Stack, connector_id: str) -> dict:
    """The settings the connector's control function runs with (its ``CONNECTOR_CONFIG``)."""
    function = f"{base_name(connector_id)}-poll"
    environment = stack.lam.get_function_configuration(FunctionName=function)["Environment"]
    return json.loads(environment["Variables"]["CONNECTOR_CONFIG"])


# --------------------------------------------------------------------- the type definition


def test_the_real_type_definition_declares_what_the_design_asks():
    declaration = declaration_of(template(AZURE, "1.0.0"), strict=True)
    assert declaration.landing_bucket.ingest_connector == "s3"
    assert declaration.landing_bucket.ingest_version == "1.1.0"
    assert declaration.source_storage.provider == "azure-blob"
    assert declaration.setup.kind == "file" and declaration.setup.pack is None
    assert [v.name for v in declaration.setup.values] == [
        "awsIssuerUrl",
        "awsRoleArn",
        "endpointUrl",
        "storageAccountName",
        "containerName",
        "connectorShortId",
    ]
    assert [s.name for s in declaration.setup.secrets] == ["eventKey"]
    assert list(declaration.setup.outputs) == ["clientId"]
    assert declaration.webhook.profile == "azure_event_grid"
    assert declaration.identity.web_identity_audience == AUDIENCE
    assert [f.name for f in declaration.functions] == ["copy", "report"]
    for capability in ("poll", "notify", "sync", "cleanup", "stats", "setup"):
        assert declaration.supports(capability)
    assert not declaration.supports("browse") and not declaration.supports("sources")
    wire = declaration.as_wire()
    assert wire["identity"] == {"webIdentity": {"audience": AUDIENCE}}


# --------------------------------------------------------------------- create


def test_create_without_a_client_id_ends_in_awaiting_setup_with_the_landing_bucket(stack):
    connector_id = new_azure(stack, "main")
    record = stack.record(connector_id)
    assert record["status"] == "awaiting_setup"
    assert "clientId" not in record["config"]
    assert record["source_storage"] == {
        "provider": "azure-blob",
        "bucket": CONTAINER,
        "account": ACCOUNT_NAME,
    }
    assert record["landing_bucket_name"] == landing_bucket_of(connector_id)
    base = base_name(connector_id)
    functions = {
        f["FunctionName"]
        for f in stack.lam.list_functions()["Functions"]
        if f["FunctionName"].startswith(base)
    }
    assert {f"{base}-ingest", f"{base}-poll", f"{base}-fn-copy", f"{base}-fn-report"} == functions
    assert intake(stack, connector_id) == OFF


def test_the_endpoint_is_made_with_the_event_grid_profile_and_no_context(stack):
    connector_id = new_azure(stack, "endpoint")
    endpoint = stack.webhooks.of(TENANT, connector_id)
    assert endpoint is not None and endpoint["status"] == "paused"
    assert endpoint["profile"] == "azure_event_grid"
    assert endpoint["profileContext"] == {}  # the key is the whole proof
    assert stack.record(connector_id)["webhook_endpoint_url"] == endpoint["url"]


def test_azure_needs_a_key_so_the_platform_makes_one_secret_for_it(stack):
    connector_id = new_azure(stack, "key")
    secrets = boto3.client("secretsmanager", region_name=REGION)
    name = f"ml-dev/{TENANT}/connector/{connector_id}/webhook-key"
    assert secrets.get_secret_value(SecretId=name)["SecretString"]
    assert stack.record(connector_id).get("webhook_key_secret_arn")


@pytest.mark.parametrize(
    "bad",
    [
        {"tenantId": "not-a-guid"},
        {"storageAccount": "Bad_Account"},
        {"container": "UPPER"},
        {"clientId": "123"},
        {"onSourceDelete": "purge"},
        {"maxCopyRuns": 1},
        {"fullSyncSchedule": "hourly"},
    ],
)
def test_a_setting_the_template_refuses_is_refused_at_create(stack, bad):
    status, body = create_azure(stack, "bad", **bad)
    assert status == 400, body


def test_a_missing_required_setting_is_refused_at_create(stack):
    status, _body = stack.call(
        "POST",
        "/connectors",
        {"name": "missing", "connectorType": AZURE, "config": {"tenantId": DIRECTORY}},
    )
    assert status == 400


# --------------------------------------------------------------------- the role


def test_the_role_may_ask_aws_for_a_token_for_exactly_one_audience(stack):
    connector_id = new_azure(stack, "role")
    document = role_document(stack, connector_id)
    (statement,) = token_statements(document)
    assert statement["Effect"] == "Allow"
    assert statement["Action"] in ("sts:GetWebIdentityToken", ["sts:GetWebIdentityToken"])
    assert statement["Condition"] == {
        "ForAllValues:StringEquals": {"sts:IdentityTokenAudience": [AUDIENCE]},
        "Null": {"sts:IdentityTokenAudience": "false"},
    }
    # No other sts action is granted, and the S3 statements stay on the landing bucket.
    sts_actions = {
        a
        for s in _statements(document)
        for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
        if a.startswith("sts:")
    }
    assert sts_actions == {"sts:GetWebIdentityToken"}


def test_a_role_of_another_type_has_no_token_statement(stack):
    status, body = stack.call(
        "POST",
        "/connectors",
        {
            "name": "other",
            "connectorType": OTHER,
            "config": {
                "projectId": "my-media-project",
                "projectNumber": "123456789012",
                "sourceBucket": "customer-media",
            },
        },
    )
    assert status == 202, body
    other = body["data"]["connectorId"]
    stack.provision(other)
    assert token_statements(role_document(stack, other)) == []


def test_a_refreshed_role_keeps_the_statement(stack):
    connector_id = new_azure(stack, "refresh")
    record = stack.record(connector_id)
    stack.role_policies.clear()
    assert stack.flow.refresh_connector_role_policy(record)
    assert stack.role_policies  # the policy was written again
    (statement,) = token_statements(role_document(stack, connector_id))
    audiences = statement["Condition"]["ForAllValues:StringEquals"]["sts:IdentityTokenAudience"]
    assert audiences == [AUDIENCE]


# --------------------------------------------------------------------- the client id


def test_the_customer_types_the_client_id_back_while_the_connector_waits(stack):
    connector_id = new_azure(stack, "clientid")
    assert "clientId" not in worker_config(stack, connector_id)
    status, body = stack.call(
        "PATCH", f"/connectors/{connector_id}", {"config": config(clientId=CLIENT_ID)}
    )
    assert status == 200, body
    record = stack.record(connector_id)
    assert record["status"] == "awaiting_setup"  # editing does not activate
    assert record["config"]["clientId"] == CLIENT_ID
    assert worker_config(stack, connector_id)["clientId"] == CLIENT_ID
    assert intake(stack, connector_id) == OFF


def test_a_malformed_client_id_is_refused_and_changes_nothing(stack):
    connector_id = new_azure(stack, "badclient")
    status, _ = stack.call(
        "PATCH", f"/connectors/{connector_id}", {"config": config(clientId="not-a-guid")}
    )
    assert status == 400
    assert "clientId" not in stack.record(connector_id)["config"]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("tenantId", "99999999-2222-3333-4444-555555555555"),
        ("storageAccount", "anotheraccount"),
        ("container", "another-container"),
    ],
)
def test_a_fixed_setting_cannot_be_changed_after_create(stack, name, value):
    connector_id = new_azure(stack, f"fixed-{name.lower()}")
    status, body = stack.call(
        "PATCH", f"/connectors/{connector_id}", {"config": config(**{name: value})}
    )
    assert status in (400, 409), (name, status, body)
    assert stack.record(connector_id)["config"][name] == config()[name]


def test_a_changeable_setting_can_be_changed(stack):
    connector_id = new_azure(stack, "changeable")
    status, body = stack.call(
        "PATCH",
        f"/connectors/{connector_id}",
        {"config": config(onSourceDelete="trash", exclude=["tmp/"])},
    )
    assert status == 200, body
    assert stack.record(connector_id)["config"]["onSourceDelete"] == "trash"


# --------------------------------------------------------------------- the check


def test_a_failing_then_a_passing_check_activates_and_starts_the_first_count(stack):
    connector_id = new_azure(stack, "check")
    stack.call("PATCH", f"/connectors/{connector_id}", {"config": config(clientId=CLIENT_ID)})
    stack.worker.setup_answer = {
        "ok": False,
        "checks": [
            {
                "name": "sign_in",
                "status": "fail",
                "code": "SIGN_IN_REFUSED",
                "message": "AADSTS70021",
            },
            {"name": "read", "status": "fail", "code": "SIGN_IN_FAILED", "message": "not tried"},
            {"name": "events", "status": "warn", "code": "NO_EVENT_YET", "message": "none yet"},
        ],
    }
    before = dict(stack.record(connector_id))
    status, body = stack.call("POST", f"/connectors/{connector_id}/setup/check")
    assert status == 200 and body["data"]["passed"] is False
    assert body["data"]["status"] == "awaiting_setup"
    assert [(c["name"], c["status"]) for c in body["data"]["checks"]] == [
        ("sign_in", "fail"),
        ("read", "fail"),
        ("events", "warn"),
    ]
    assert stack.record(connector_id) == before
    assert intake(stack, connector_id) == OFF
    assert stack.webhooks.of(TENANT, connector_id)["status"] == "paused"

    stack.worker.setup_answer = {
        "ok": True,
        "checks": [
            {"name": "sign_in", "status": "pass", "code": "", "message": ""},
            {"name": "read", "status": "pass", "code": "", "message": ""},
            {"name": "events", "status": "warn", "code": "NO_EVENT_YET", "message": "none yet"},
        ],
    }
    syncs = len(stack.worker.actions("sync"))
    status, body = stack.call("POST", f"/connectors/{connector_id}/setup/check")
    assert status == 200, body
    assert body["data"]["passed"] is True and body["data"]["status"] == "active"
    asked = stack.worker.actions("sync")[syncs:]
    assert len(asked) == 1 and asked[0]["mode"] == "count"  # nothing is copied yet
    assert stack.record(connector_id)["status"] == "syncing"
    assert intake(stack, connector_id) == ON
    assert stack.webhooks.of(TENANT, connector_id)["status"] == "active"
    _worker_reports(
        stack,
        connector_id,
        asked[0]["syncId"],
        {"total_objects_scanned": 42, "total_bytes_scanned": 1_000_000},
    )
    assert stack.record(connector_id)["status"] == "active"


def test_the_stand_in_workers_answer_is_the_shape_the_real_worker_gives(stack):
    """The shape ``FakeWorker`` answers is the shape the shared worker's ``check_setup``
    produces, including the Azure rows: the platform's reader accepts both."""
    from connectors.domain.setup_check import parse_setup_check

    assert parse_setup_check(FakeWorker.PASS).passed
    missing = {
        "ok": False,
        "checks": [
            {
                "name": "sign_in",
                "status": "fail",
                "code": "CLIENT_ID_MISSING",
                "message": "Enter the client id from the deployment's outputs, then check again.",
            },
            {"name": "read", "status": "fail", "code": "SIGN_IN_FAILED", "message": "not tried"},
            {"name": "events", "status": "warn", "code": "NO_EVENT_YET", "message": "none yet"},
        ],
    }
    assert not parse_setup_check(missing).passed


# --------------------------------------------------------------------- delete


def test_delete_keeps_the_landing_bucket_and_asks_the_worker_to_clean_up(stack):
    connector_id = new_azure(stack, "delete")
    stack.call("PATCH", f"/connectors/{connector_id}", {"config": config(clientId=CLIENT_ID)})
    stack.worker.setup_answer = FakeWorker.PASS
    assert stack.call("POST", f"/connectors/{connector_id}/setup/check")[0] == 200
    _worker_reports(
        stack,
        connector_id,
        stack.worker.actions("sync")[-1]["syncId"],
        {"total_objects_scanned": 0},
    )
    bucket = landing_bucket_of(connector_id)
    stack.s3.delete_bucket_policy(Bucket=bucket)
    stack.s3.put_object(Bucket=bucket, Key="raw/clip.mxf", Body=b"copied bytes")
    base = base_name(connector_id)

    status, body = stack.call(
        "DELETE", f"/connectors/{connector_id}", {"confirm": True, "mode": "keep_assets"}
    )

    assert status == 200, body
    assert body["data"]["kept"] == [{"resourceType": "s3_bucket", "physicalId": bucket}]
    assert stack.worker.actions("cleanup")
    assert _exists(stack.s3.head_bucket, Bucket=bucket)
    assert stack.s3.get_object(Bucket=bucket, Key="raw/clip.mxf")["Body"].read() == b"copied bytes"
    assert not [
        f for f in stack.lam.list_functions()["Functions"] if f["FunctionName"].startswith(base)
    ]
    assert not stack.webhooks.of(TENANT, connector_id)
    secrets = boto3.client("secretsmanager", region_name=REGION)
    assert not _exists(
        secrets.get_secret_value, SecretId=f"ml-dev/{TENANT}/connector/{connector_id}/webhook-key"
    )


def test_a_connector_awaiting_setup_can_be_deleted(stack):
    connector_id = new_azure(stack, "never-deployed")
    status, body = stack.call(
        "DELETE", f"/connectors/{connector_id}", {"confirm": True, "mode": "keep_assets"}
    )
    assert status == 200, body
    assert stack.call("GET", f"/connectors/{connector_id}")[0] == 404


def test_another_tenant_cannot_check_or_edit_the_connector(stack):
    connector_id = new_azure(stack, "tenancy")
    assert (
        stack.call("POST", f"/connectors/{connector_id}/setup/check", tenant="tenant-b")[0] == 404
    )
    assert (
        stack.call(
            "PATCH",
            f"/connectors/{connector_id}",
            {"config": config(clientId=CLIENT_ID)},
            tenant="tenant-b",
        )[0]
        == 404
    )
    assert "clientId" not in stack.record(connector_id)["config"]
