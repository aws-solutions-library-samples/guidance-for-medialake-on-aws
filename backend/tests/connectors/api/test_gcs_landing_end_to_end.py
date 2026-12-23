"""The Google Cloud Storage connector end to end on the landing shape, with its real type
definition (``extensions/connectors/gcs/1.0.0/template.yaml``).

The same moto stack as ``test_landing_end_to_end``: the real routes, the real provisioning
worker and flow, the real provisioner and repository. Two stand-ins, as there: the webhooks
service and the control worker. The worker is a stand-in because its behaviour is covered by
its own suite (``extensions/connectors/gcs/1.0.0/tests``) and the shared layer's.

Covered: create to ``awaiting_setup`` with the endpoint made and its ``profileContext``
rendered (audience = the endpoint address, sender = the push service account of the project);
``GET /setup`` (kind git, the folder, the ref and the packed ``medialake_setup`` value whose
decoded JSON has exactly six keys and no secret); a failing check changes nothing; a passing
check activates the connector and starts the first count; delete keeps the landing bucket.
"""

from __future__ import annotations

import base64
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
    base_name,
    intake,
    landing_bucket_of,
)

GCS = "gcs"
ACCOUNT = "123456789012"
PROJECT_ID = "my-media-project"
PROJECT_NUMBER = "123456789012"
BUCKET = "customer-media"
SIX_KEYS = {
    "aws_account_id",
    "aws_role_name",
    "endpoint_url",
    "bucket_name",
    "connector_short_id",
    "project_id",
}


@pytest.fixture(scope="module")
def stack():
    with pytest.MonkeyPatch.context() as mp, mock_aws():
        saved = dict(sys.modules)
        try:
            built = Stack(mp)
            built.entries[GCS] = built._publish(GCS, "1.0.0", template=template(GCS, "1.0.0"))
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
        "projectId": PROJECT_ID,
        "projectNumber": PROJECT_NUMBER,
        "sourceBucket": BUCKET,
        **changes,
    }


def create_gcs(stack: Stack, name: str, **changes) -> tuple[int, dict]:
    return stack.call(
        "POST",
        "/connectors",
        {"name": name, "connectorType": GCS, "config": config(**changes)},
    )


def new_gcs(stack: Stack, name: str) -> str:
    status, body = create_gcs(stack, name)
    assert status == 202, body
    connector_id = body["data"]["connectorId"]
    stack.provision(connector_id)
    record = stack.record(connector_id)
    assert record["status"] == "awaiting_setup", record.get("status_message")
    return connector_id


# --------------------------------------------------------------------- the type definition


def test_the_real_type_definition_declares_what_the_design_asks():
    declaration = declaration_of(template(GCS, "1.0.0"), strict=True)
    assert declaration.landing_bucket.ingest_connector == "s3"
    assert declaration.landing_bucket.ingest_version == "1.1.0"
    assert declaration.source_storage.provider == "gcs"
    assert declaration.setup.kind == "git" and declaration.setup.pack == "medialake_setup"
    assert [v.name for v in declaration.setup.values] == [
        "aws_account_id",
        "aws_role_name",
        "endpoint_url",
        "bucket_name",
        "connector_short_id",
        "project_id",
    ]
    assert declaration.webhook.profile == "gcs_pubsub"
    assert [f.name for f in declaration.functions] == ["copy", "report"]
    for capability in ("poll", "notify", "sync", "cleanup", "stats", "setup"):
        assert declaration.supports(capability)
    assert not declaration.supports("browse") and not declaration.supports("sources")


# --------------------------------------------------------------------- create


def test_create_ends_in_awaiting_setup_with_the_landing_bucket_and_one_role(stack):
    connector_id = new_gcs(stack, "main")
    record = stack.record(connector_id)
    assert record["status"] == "awaiting_setup"
    assert record["source_storage"] == {
        "provider": "gcs",
        "bucket": BUCKET,
        "account": PROJECT_ID,
    }
    bucket = landing_bucket_of(connector_id)
    assert record["landing_bucket_name"] == bucket
    base = base_name(connector_id)
    functions = {
        f["FunctionName"]
        for f in stack.lam.list_functions()["Functions"]
        if f["FunctionName"].startswith(base)
    }
    assert {f"{base}-ingest", f"{base}-poll", f"{base}-fn-copy", f"{base}-fn-report"} == functions
    assert intake(stack, connector_id) == OFF


def test_the_endpoint_is_made_with_the_google_profile_and_its_context_rendered(stack):
    connector_id = new_gcs(stack, "endpoint")
    endpoint = stack.webhooks.of(TENANT, connector_id)
    assert endpoint is not None and endpoint["status"] == "paused"
    assert endpoint["profile"] == "gcs_pubsub"
    assert endpoint["profileContext"] == {
        "audience": endpoint["url"],
        "sender": f"medialake-push-{connector_id[:8]}@{PROJECT_ID}.iam.gserviceaccount.com",
    }
    assert stack.record(connector_id)["webhook_endpoint_url"] == endpoint["url"]


def test_google_needs_no_key_so_the_platform_makes_none(stack):
    connector_id = new_gcs(stack, "nokey")
    secrets = boto3.client("secretsmanager", region_name=REGION)
    name = f"ml-dev/{TENANT}/connector/{connector_id}/webhook-key"
    assert not _exists(secrets.get_secret_value, SecretId=name)
    assert not stack.record(connector_id).get("webhook_key_secret_arn")


@pytest.mark.parametrize(
    "bad",
    [
        {"projectId": "Bad_ID"},
        {"projectNumber": "12ab"},
        {"sourceBucket": "ab"},
        {"onSourceDelete": "purge"},
        {"maxCopyRuns": 1},
        {"fullSyncSchedule": "hourly"},
    ],
)
def test_a_setting_the_template_refuses_is_refused_at_create(stack, bad):
    status, body = create_gcs(stack, "bad", **bad)
    assert status == 400, body


def test_a_missing_required_setting_is_refused_at_create(stack):
    status, _body = stack.call(
        "POST",
        "/connectors",
        {
            "name": "missing",
            "connectorType": GCS,
            "config": {"projectId": PROJECT_ID, "projectNumber": PROJECT_NUMBER},
        },
    )
    assert status == 400


# --------------------------------------------------------------------- GET /setup


def test_the_setup_view_gives_git_the_folder_the_ref_and_the_packed_value(stack):
    connector_id = new_gcs(stack, "view")
    status, body = stack.call("GET", f"/connectors/{connector_id}/setup")
    assert status == 200, body
    data = body["data"]
    assert data["kind"] == "git"
    assert data["template"] == {
        "repo": "aws-solutions-library-samples/guidance-for-medialake-on-aws",
        # The type's folder joined with the declared ``customer/`` (the platform keeps the
        # trailing slash of the declaration; it names the same folder).
        "path": "extensions/connectors/gcs/1.0.0/customer/",
        "ref": "v2-beta",
    }
    assert data["pack"]["name"] == "medialake_setup"
    packed = json.loads(base64.b64decode(data["pack"]["value"]))
    endpoint = stack.webhooks.of(TENANT, connector_id)
    assert set(packed) == SIX_KEYS  # exactly these six, nothing else
    assert packed == {
        "aws_account_id": ACCOUNT,
        "aws_role_name": f"{base_name(connector_id)}-role",
        "endpoint_url": endpoint["url"],
        "bucket_name": BUCKET,
        "connector_short_id": connector_id[:8],
        "project_id": PROJECT_ID,
    }
    # The shown values and the packed ones are the same, and nothing in the view is secret.
    assert {v["name"]: v["value"] for v in data["values"]} == packed
    assert data["secrets"] == [] and data["outputs"] == []
    text = json.dumps(body)
    secrets = boto3.client("secretsmanager", region_name=REGION)
    assert not secrets.list_secrets()["SecretList"] or all(
        s["Name"].split("/")[-1] not in text for s in secrets.list_secrets()["SecretList"]
    )
    for forbidden in ("password", "secretAccessKey", "privateKey", "client_secret", "token"):
        assert forbidden.lower() not in text.lower()


def test_the_setup_view_is_the_owners_alone(stack):
    connector_id = new_gcs(stack, "tenancy")
    assert stack.call("GET", f"/connectors/{connector_id}/setup")[0] == 200
    assert stack.call("GET", f"/connectors/{connector_id}/setup", tenant="tenant-b")[0] == 404
    assert (
        stack.call("POST", f"/connectors/{connector_id}/setup/check", tenant="tenant-b")[0] == 404
    )


# --------------------------------------------------------------------- the check


def test_a_failing_check_changes_nothing_and_names_the_failed_row(stack):
    connector_id = new_gcs(stack, "failing")
    stack.worker.setup_answer = {
        "ok": False,
        "checks": [
            {"name": "sign_in", "status": "pass", "code": "", "message": ""},
            {"name": "read", "status": "fail", "code": "READ_DENIED", "message": "denied"},
            {"name": "events", "status": "warn", "code": "NO_EVENT_YET", "message": "none yet"},
        ],
    }
    before = dict(stack.record(connector_id))
    status, body = stack.call("POST", f"/connectors/{connector_id}/setup/check")
    assert status == 200 and body["data"]["passed"] is False
    assert body["data"]["status"] == "awaiting_setup"
    assert [(c["name"], c["status"]) for c in body["data"]["checks"]] == [
        ("sign_in", "pass"),
        ("read", "fail"),
        ("events", "warn"),
    ]
    assert stack.record(connector_id) == before
    assert intake(stack, connector_id) == OFF


def test_a_passing_check_with_the_events_warning_activates_and_starts_the_first_count(stack):
    connector_id = new_gcs(stack, "passing")
    stack.worker.setup_answer = {
        "ok": True,
        "checks": [
            {"name": "sign_in", "status": "pass", "code": "", "message": ""},
            {"name": "read", "status": "pass", "code": "", "message": ""},
            {"name": "events", "status": "warn", "code": "NO_EVENT_YET", "message": "none yet"},
        ],
    }
    before = len(stack.worker.actions("sync"))
    status, body = stack.call("POST", f"/connectors/{connector_id}/setup/check")
    assert status == 200, body
    assert body["data"]["passed"] is True and body["data"]["status"] == "active"
    asked = stack.worker.actions("sync")[before:]
    assert len(asked) == 1 and asked[0]["mode"] == "count"  # nothing is copied yet
    assert stack.record(connector_id)["status"] == "syncing"
    assert intake(stack, connector_id) == ON
    # The worker reports the count; the connector is active again and can be copied.
    from tests.connectors.api.test_landing_end_to_end import _worker_reports

    _worker_reports(
        stack,
        connector_id,
        asked[0]["syncId"],
        {"total_objects_scanned": 42, "total_bytes_scanned": 1_000_000},
    )
    assert stack.record(connector_id)["status"] == "active"


def test_the_stand_in_workers_answer_is_the_one_the_real_worker_gives(stack):
    """The shape ``FakeWorker`` answers is the shape the shared worker's ``check_setup``
    produces: the platform's reader accepts both."""
    from connectors.domain.setup_check import parse_setup_check

    assert parse_setup_check(FakeWorker.PASS).passed
    real = {
        "ok": True,
        "checks": [
            {"name": "sign_in", "status": "pass", "code": "", "message": ""},
            {"name": "read", "status": "pass", "code": "", "message": ""},
            {
                "name": "events",
                "status": "warn",
                "code": "NO_EVENT_YET",
                "message": "No event has arrived yet.",
            },
        ],
    }
    assert parse_setup_check(real).passed


# --------------------------------------------------------------------- the settings stay put


def test_a_fixed_setting_cannot_be_changed_after_create(stack):
    connector_id = new_gcs(stack, "fixed")
    for name, value in (
        ("projectId", "another-project"),
        ("projectNumber", "999999999999"),
        ("sourceBucket", "another-bucket"),
    ):
        status, body = stack.call(
            "PATCH", f"/connectors/{connector_id}", {"config": config(**{name: value})}
        )
        assert status in (400, 409), (name, status, body)
    assert stack.record(connector_id)["config"]["sourceBucket"] == BUCKET


def test_a_changeable_setting_can_be_changed(stack):
    connector_id = new_gcs(stack, "changeable")
    status, body = stack.call(
        "PATCH",
        f"/connectors/{connector_id}",
        {"config": config(onSourceDelete="trash", exclude=["tmp/"])},
    )
    assert status == 200, body
    assert stack.record(connector_id)["config"]["onSourceDelete"] == "trash"


# --------------------------------------------------------------------- delete


def test_delete_keeps_the_landing_bucket_and_asks_the_worker_to_clean_up(stack):
    connector_id = new_gcs(stack, "delete")
    stack.worker.setup_answer = FakeWorker.PASS
    status, _ = stack.call("POST", f"/connectors/{connector_id}/setup/check")
    assert status == 200
    from tests.connectors.api.test_landing_end_to_end import _worker_reports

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


def test_a_connector_awaiting_setup_can_be_deleted(stack):
    connector_id = new_gcs(stack, "never-deployed")
    status, body = stack.call(
        "DELETE", f"/connectors/{connector_id}", {"confirm": True, "mode": "keep_assets"}
    )
    assert status == 200, body
    assert stack.call("GET", f"/connectors/{connector_id}")[0] == 404
