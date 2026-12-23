"""Build step 1, end to end: a connector of a landing type, from the create route to the delete.

The real routes (the connectors API handler, called with API Gateway events), the real
provisioning worker and flow, the real provisioner and the real repository run unchanged.
AWS is moto: S3, IAM, Lambda, SQS, EventBridge, EventBridge Scheduler, Secrets Manager and
DynamoDB. Two seams are stand-ins, because they leave this service:

* the webhooks service (``webhook_endpoints._call``): an in-memory table of endpoints;
* the connector's own worker (``infra.worker_dispatch``'s Lambda client): a fake control
  worker that answers ``check_setup`` and records every other action it is asked for.

The type is ``fake-landing`` (``tests/_support/fake_landing.py``); nothing here names a
shipped connector type. What moto cannot cover: no function runs, no queue delivers to a
mapping, and IAM is not enforced, so a grant is checked by reading the policy.
"""

from __future__ import annotations

import io
import json
import sys
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from moto import mock_aws

from connectors.domain.keys import connector_pk
from tests._support import fake_landing
from tests._support.connector_templates import version_entry
from tests.connectors.domain.test_lifecycle_events_contract import _errors as schema_errors

REGION = "us-east-1"
ACCOUNT = "123456789012"
TENANT = "tenant-a"
OTHER_TENANT = "tenant-b"
USER = "user-a"
ARTIFACTS = "artifact-bucket"
KMS_KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/11111111-2222-3333-4444-555555555555"
CONNECTORS_TABLE = "e2e-connectors"
SYNC_TABLE = "e2e-sync-jobs"
PERMISSIONS = ",".join(
    f"connectors:{p}" for p in ("read", "create", "update", "delete", "sync", "manage")
)

SRC = Path(__file__).resolve().parents[3] / "src" / "connectors"

#: The same type with no ``setup`` block, for the one test of a type that needs nothing
#: from the customer.
PLAIN_TYPE = "fake-landing-plain"


def _zip(label: str = "") -> bytes:
    """A deployable package; ``label`` makes each version's bytes (and hash) its own."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "handler.py", f"# {label}\ndef handler(event, context):\n    return {{}}\n"
        )
    return buffer.getvalue()


def _table(dynamodb, name: str) -> Any:
    return dynamodb.create_table(
        TableName=name,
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


class FakeWebhooks:
    """The webhooks service's connector endpoints, in memory (``webhook_endpoints._call``)."""

    def __init__(self) -> None:
        self.endpoints: dict[tuple[str, str], dict[str, Any]] = {}
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, method, tenant_id, suffix, body, *, timeout):
        self.calls.append((method, tenant_id, suffix))
        endpoint_id = suffix.lstrip("/")
        if method == "POST":
            for (owner, known), record in self.endpoints.items():
                if owner == tenant_id and record["connectorId"] == body["connectorId"]:
                    return 200, {"endpointId": known, "url": record["url"], "status": "active"}
            endpoint_id = f"ep_{uuid.uuid4().hex[:8]}"
            record = {
                **body,
                "url": f"https://hooks.example/connector-endpoints/{endpoint_id}",
                "status": "active",
                "profileContext": {},
            }
            self.endpoints[(tenant_id, endpoint_id)] = record
            return 201, {"endpointId": endpoint_id, "url": record["url"], "status": "active"}
        record = self.endpoints.get((tenant_id, endpoint_id))
        if method == "DELETE":
            if record is None:
                return 404, {}
            del self.endpoints[(tenant_id, endpoint_id)]
            return 204, {}
        if record is None:
            from webhook_endpoints import EndpointCallFailed

            raise EndpointCallFailed("not found", status=404, code="not_found")
        if "status" in body:
            if self.fail_status_changes > 0:
                self.fail_status_changes -= 1
                from webhook_endpoints import EndpointCallFailed

                raise EndpointCallFailed("the webhooks service did not answer")
            record["status"] = body["status"]
        if "profileContext" in body:
            record["profileContext"] = dict(body["profileContext"])
        return 200, {"endpointId": endpoint_id, "url": record["url"], "status": record["status"]}

    #: Fail this many of the next status changes (the service did not answer).
    fail_status_changes = 0

    def of(self, tenant_id: str, connector_id: str) -> dict[str, Any] | None:
        for (owner, _id), record in self.endpoints.items():
            if owner == tenant_id and record["connectorId"] == connector_id:
                return record
        return None


class FakeWorker:
    """The connector's control worker behind the dispatch seam: a Lambda client.

    ``check_setup`` answers ``setup_answer``; every call is recorded as
    ``(function name, event)``. A synchronous call answers the envelope the platform parses.
    """

    PASS = {
        "ok": True,
        "checks": [
            {"name": "signin", "status": "pass", "code": "", "message": "signed in"},
            {"name": "read", "status": "pass", "code": "", "message": "listed a page"},
            {"name": "events", "status": "pass", "code": "", "message": "a hint arrived"},
        ],
    }
    FAIL = {
        "ok": False,
        "checks": [
            {"name": "signin", "status": "pass", "code": "", "message": "signed in"},
            {"name": "read", "status": "fail", "code": "ACCESS_DENIED", "message": "denied"},
        ],
    }

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.setup_answer: dict[str, Any] = self.FAIL
        #: What a synchronous call of an action answers (``{}`` when not listed).
        self.answers: dict[str, dict[str, Any]] = {}
        #: An action answered by code: ``handler(function_name, event) -> result``.
        self.handlers: dict[str, Any] = {}
        #: Actions Lambda refuses to run (the invoke raises).
        self.fail_actions: set[str] = set()

    def invoke(self, *, FunctionName, InvocationType, Payload):  # noqa: N803 — boto3's names
        event = json.loads(Payload)
        self.calls.append((FunctionName, event))
        if event["action"] in self.fail_actions:
            raise RuntimeError("Lambda refused the invocation")
        if InvocationType == "Event":
            return {"StatusCode": 202}
        if event["action"] in self.handlers:
            result = self.handlers[event["action"]](FunctionName, event)
        elif event["action"] == "check_setup":
            result = self.setup_answer
        else:
            result = self.answers.get(event["action"], {})
        body = json.dumps({"ok": True, "result": result}).encode()
        return {"StatusCode": 200, "Payload": io.BytesIO(body)}

    def actions(self, action: str) -> list[dict[str, Any]]:
        return [event for _name, event in self.calls if event["action"] == action]


class Stack:
    """One moto account with the real connectors API loaded over it."""

    def __init__(self, mp: pytest.MonkeyPatch) -> None:
        self.mp = mp
        self.webhooks = FakeWebhooks()
        self.worker = FakeWorker()
        self.events: list[Any] = []
        self.dispatched: list[dict[str, Any]] = []

        dynamodb = boto3.resource("dynamodb", region_name=REGION)
        self.table = _table(dynamodb, CONNECTORS_TABLE)
        self.sync_table = _table(dynamodb, SYNC_TABLE)
        self.s3 = boto3.client("s3", region_name=REGION)
        self.lam = boto3.client("lambda", region_name=REGION)
        self.sqs = boto3.client("sqs", region_name=REGION)
        self.iam = boto3.client("iam", region_name=REGION)
        self.scheduler = boto3.client("scheduler", region_name=REGION)
        self.s3.create_bucket(Bucket=ARTIFACTS)
        # The platform's dead-letter escalator: the queue shape's DLQ is attached to it.
        self.iam.create_role(RoleName="escalator", AssumeRolePolicyDocument="{}")
        escalator = self.lam.create_function(
            FunctionName="escalator",
            Runtime="python3.13",
            Role=f"arn:aws:iam::{ACCOUNT}:role/escalator",
            Handler="handler.handler",
            Code={"ZipFile": _zip()},
        )
        self.catalog: dict[tuple[str, str], Any] = {}
        self.entries = {
            fake_landing.FAKE_TYPE: self._publish(fake_landing.FAKE_TYPE, fake_landing.VERSION),
            PLAIN_TYPE: self._publish(PLAIN_TYPE, fake_landing.VERSION),
            "s3": self._publish("s3", "1.1.0"),
        }
        self.published_ingest = True
        self._environment(escalator["FunctionArn"])
        self._load()

    # ------------------------------------------------------------------ set-up

    def _publish(self, connector_type: str, version: str, *, template: dict | None = None):
        """Publish a version (its artifact, with content that differs per version)."""
        if template is not None or connector_type in (fake_landing.FAKE_TYPE, PLAIN_TYPE):
            # The same type; the plain one declares no ``setup`` (nothing for the customer).
            template = template or (
                fake_landing.TEMPLATE
                if connector_type == fake_landing.FAKE_TYPE
                else {**fake_landing.template_without_setup(), "name": PLAIN_TYPE}
            )
            entry = SimpleNamespace(
                connector_type=connector_type,
                version=version,
                s3_bucket=ARTIFACTS,
                s3_key=f"connectors/{connector_type}/{version}/handler.zip",
                status="available",
                template=template,
            )
        else:
            entry = version_entry(
                connector_type, version, release_date="2026-12-19", breaking=False
            )
            # The shipped S3 template stands in for a later S3 version too.
            entry.version = version
            entry.s3_key = f"connectors/{connector_type}/{version}/handler.zip"
        self.s3.put_object(
            Bucket=entry.s3_bucket,
            Key=entry.s3_key,
            Body=_zip(f"{connector_type}#{version}"),
        )
        self.catalog[(connector_type, version)] = entry
        return entry

    def publish_upgrade(self) -> None:
        """Publish ``fake-landing`` 1.1.0, which pins S3 ingest 1.2.0 (published here too)."""
        self._publish("s3", "1.2.0")
        pinned = fake_landing.template()
        pinned["landing_bucket"] = {"ingest": {"connector": "s3", "version": "1.2.0"}}
        # 1.1.0 also declares a worker function, which 1.0.0 did not: an upgrade builds it
        # and a rollback removes it.
        pinned["resources"] = {
            "functions": [
                {
                    "name": "copy",
                    "handler": "copy_handler.handler",
                    "timeout_seconds": 300,
                    "memory_mb": 512,
                    "ephemeral_storage_mb": 512,
                    "batch_size": 1,
                }
            ]
        }
        self.entries[fake_landing.FAKE_TYPE] = self._publish(
            fake_landing.FAKE_TYPE, "1.1.0", template=pinned
        )

    def withdraw_upgrade(self) -> None:
        self.entries[fake_landing.FAKE_TYPE] = self.catalog[(fake_landing.FAKE_TYPE, "1.0.0")]
        for key in (("s3", "1.2.0"), (fake_landing.FAKE_TYPE, "1.1.0")):
            self.catalog.pop(key, None)

    def _environment(self, escalator_arn: str) -> None:
        mp = self.mp
        for name, value in {
            "AWS_DEFAULT_REGION": REGION,
            "AWS_REGION": REGION,
            "RESOURCE_PREFIX": "ml",
            "ENVIRONMENT": "dev",
            "CONNECTORS_TABLE": CONNECTORS_TABLE,
            "VERSION_TABLE": "e2e-versions",
            "SYNC_JOB_TABLE": SYNC_TABLE,
            "ARTIFACT_BUCKET": ARTIFACTS,
            "EVENT_BUS_NAME": "ml-dev-bus",
            "LANDING_BUCKET_KMS_KEY_ARN": KMS_KEY,
            "CONNECTOR_TICK_ROLE_ARN": f"arn:aws:iam::{ACCOUNT}:role/tick",
            "ASSET_API_EXECUTE_ARN": f"arn:aws:execute-api:{REGION}:{ACCOUNT}:api1/v1/*/assets*",
            "ESCALATOR_FUNCTION_ARN": escalator_arn,
            "POWERTOOLS_TRACE_DISABLED": "true",
            "POWERTOOLS_METRICS_NAMESPACE": "test",
            "POWERTOOLS_SERVICE_NAME": "test-connectors",
        }.items():
            mp.setenv(name, value)
        for name in (
            "OUTBOX_TABLE_NAME",
            "INTEGRATION_API_EXECUTE_ARN",
            "INTEGRATIONS_CMK_ARN",
            "EVENT_BUS_ARN",
            "AWS_ACCOUNT_ID",
            "CONNECTOR_TEMPLATE_REPO",
            "CONNECTOR_TEMPLATE_REF",
            "WEBHOOKS_INGRESS_ROLE_NAME",
        ):
            mp.delenv(name, raising=False)

    def _load(self) -> None:
        """Import the connectors API under its runtime (bare) module names, fresh."""
        mp = self.mp
        api, root = SRC / "api", SRC
        names = {p.stem for d in (api, root) for p in d.glob("*.py")}
        names |= {p.name for d in (api, root) for p in d.iterdir() if (p / "__init__.py").exists()}
        names |= {"routes", "domain", "infra"}
        for module in list(sys.modules):
            if module.split(".")[0] in names and not module.startswith("connectors"):
                mp.delitem(sys.modules, module, raising=False)
        for path in (str(api), str(root)):
            mp.syspath_prepend(path)
        import handler  # noqa: PLC0415 — the runtime's own module name

        self.handler = handler
        import provisioning_flow  # noqa: PLC0415
        import provisioning_worker  # noqa: PLC0415
        import webhook_endpoints  # noqa: PLC0415
        import webhook_flow  # noqa: PLC0415
        from infra import connector_outbox, worker_dispatch  # noqa: PLC0415

        self.flow, self.worker_module = provisioning_flow, provisioning_worker
        repository = handler.repository
        mp.setattr(repository, "get_latest_version", lambda t: self.entries.get(t))
        mp.setattr(repository, "get_version_from_catalog", self._catalog)
        # The deployment counter lives in the version table, which this stack does not have.
        mp.setattr(repository, "increment_deployment_count", lambda *_a, **_k: None)
        mp.setattr(webhook_endpoints, "_call", self.webhooks)
        mp.setattr(worker_dispatch, "_client", self.worker)
        mp.setattr(connector_outbox, "publish", self._collect)
        mp.setattr(webhook_flow, "dispatch_provisioning", self.dispatched.append)
        mp.setattr(provisioning_flow, "publish_realtime", lambda **_kw: "id")
        mp.setattr(provisioning_flow, "base_url_configured", lambda: True)
        mp.setattr(provisioning_flow, "get_base_url", lambda: "https://api.example/v1")
        mp.setattr(provisioning_flow, "_parse_lambda_layers", lambda: [])
        mp.setattr(handler.provisioner.__class__, "_sleep_unused", None, raising=False)
        import provisioner as provisioner_module  # noqa: PLC0415

        mp.setattr(provisioner_module.time, "sleep", lambda _s: None)
        # The flow confirms a bucket's EventBridge setting by reading it back, which moto
        # cannot return: the stand-in reads what the client sent.
        mp.setattr(
            provisioning_flow,
            "_eventbridge_ready",
            lambda _prov, bucket: any(c["Bucket"] == bucket for c in self.notifications),
        )
        # Every request that turns a bucket's notifications on, as the client built it.
        self.notifications: list[dict[str, Any]] = []
        handler.provisioner.s3.meta.events.register(
            "provide-client-params.s3.PutBucketNotificationConfiguration",
            lambda params, **_kw: self.notifications.append(dict(params)),
        )
        # Every role policy written, by role name.
        self.role_policies: list[str] = []
        handler.provisioner.iam.meta.events.register(
            "provide-client-params.iam.PutRolePolicy",
            lambda params, **_kw: self.role_policies.append(params["RoleName"]),
        )

    def _catalog(self, connector_type: str, version: str):
        if not self.published_ingest and connector_type == "s3":
            return None
        return self.catalog.get((connector_type, version))

    def _collect(self, entries: list[Any]) -> int:
        self.events.extend(entries or [])
        return 0

    # ------------------------------------------------------------------ requests

    def call(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        tenant: str = TENANT,
        principal: dict | None = None,
        query: dict | None = None,
    ) -> tuple[int, Any]:
        authorizer = {
            "tenantId": tenant,
            "userId": USER,
            "permissions": PERMISSIONS,
            **(principal or {}),
        }
        event = {
            "httpMethod": method,
            "path": path,
            "resource": path,
            "headers": {"Content-Type": "application/json"},
            "queryStringParameters": query,
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
            "requestContext": {
                "stage": "v1",
                "requestId": str(uuid.uuid4()),
                "authorizer": authorizer,
                "identity": {},
            },
        }
        context = SimpleNamespace(
            function_name="connectors-api",
            memory_limit_in_mb=512,
            invoked_function_arn=f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:connectors-api",
            aws_request_id="r",
            get_remaining_time_in_millis=lambda: 900_000,
        )
        response = self.handler.handler(event, context)
        raw = response.get("body")
        return response["statusCode"], json.loads(raw) if raw else None

    def worker_call(self, method: str, path: str, connector_id: str, body: dict):
        """A call the connector's own worker makes (a signed service identity)."""
        return self.call(
            method,
            path,
            body,
            principal={
                "principalType": "service",
                "principalId": "worker",
                "callerConnectorId": connector_id,
            },
        )

    # ------------------------------------------------------------------ the run

    def create(self, name: str, *, connector_type: str = fake_landing.FAKE_TYPE, **config) -> str:
        status, body = self.call(
            "POST",
            "/connectors",
            {
                "name": name,
                "connectorType": connector_type,
                "config": {"sourceBucket": f"their-{name}", "projectId": "proj-1", **config},
            },
        )
        assert status == 202, body
        assert body["data"]["status"] == "provisioning"
        return body["data"]["connectorId"]

    def provision(self, connector_id: str) -> dict[str, Any]:
        """Run what the create route dispatched: the provisioning worker's invocation."""
        event = next(e for e in self.dispatched if e["connectorId"] == connector_id)
        context = SimpleNamespace(
            function_name="provisioner",
            aws_request_id="r",
            get_remaining_time_in_millis=lambda: 900_000,
        )
        return self.worker_module.handler(dict(event), context)

    def record(self, connector_id: str, tenant: str = TENANT) -> dict[str, Any]:
        item = self.handler.repository.get_connector(connector_id, tenant)
        assert item is not None
        return item


@pytest.fixture(scope="module")
def stack():
    with pytest.MonkeyPatch.context() as mp, mock_aws():
        saved = dict(sys.modules)
        try:
            yield Stack(mp)
        finally:
            for name in list(sys.modules):
                if name not in saved:
                    del sys.modules[name]
            sys.modules.update(saved)


def conform_errors(entry) -> list[str]:
    """The schema errors of a recorded event against ``contracts/events``.

    The contract lists the shipped connector type names, and the throwaway type is not
    one of them, so the event is checked as the type it stands in for (``gcs``): every
    other field is as the route wrote it.
    """
    event = entry.event
    detail = json.loads(event.detail_json)
    detail["connector_type"] = "gcs"
    shown = SimpleNamespace(
        event=SimpleNamespace(
            detail_type=event.detail_type, source=event.source, detail_json=json.dumps(detail)
        )
    )
    return schema_errors(shown)


def base_name(connector_id: str) -> str:
    return f"ml-dev-connector-{connector_id[:8]}"


def landing_bucket_of(connector_id: str) -> str:
    from domain.naming import ConnectorResourceNames

    return ConnectorResourceNames.from_env().landing_bucket(
        connector_id, account_id=ACCOUNT, region=REGION
    )


#: Every test below builds the connector it uses, so the tests are independent: they may run
#: in any order and on any pytest-xdist worker (only the moto account and the loaded API
#: are shared, once per worker).


@pytest.fixture
def created(stack):
    """A ``fake-landing`` connector of this test's own, built through the routes to
    ``awaiting_setup``."""
    connector_id = stack.create("main")
    answer = stack.provision(connector_id)
    record = stack.record(connector_id)
    assert record["status"] == "awaiting_setup", (answer, record.get("status_message"))
    return connector_id


def activate_created(stack: Stack, connector_id: str, *, finish_count: bool = True) -> None:
    """Pass the setup check of ``connector_id`` (the way a customer activates it).

    The check that activates a landing connector also starts its first ``count`` sync (E19).
    The control worker here is a stand-in that never reports, so the helper finishes that
    count (the worker's report) unless a test asks to see it running (``finish_count=False``):
    a connector that is ``syncing`` cannot be deleted or counted again.
    """
    stack.worker.setup_answer = FakeWorker.PASS
    before = len(stack.worker.actions("sync"))
    status, body = stack.call("POST", f"/connectors/{connector_id}/setup/check")
    assert status == 200 and body["data"]["status"] == "active", body
    assert len(stack.worker.actions("sync")) == before + 1, "the first count was not started"
    if finish_count:
        asked = stack.worker.actions("sync")[-1]
        _worker_reports(stack, connector_id, asked["syncId"], {"total_objects_scanned": 0})
        assert stack.record(connector_id)["status"] == "active"


def activate(stack: Stack, name: str) -> str:
    connector_id = stack.create(name)
    stack.provision(connector_id)
    activate_created(stack, connector_id)
    return connector_id


def test_create_answers_202_and_the_record_is_provisioning(stack):
    connector_id = stack.create("fresh")  # asserts the 202 and the provisioning status
    record = stack.record(connector_id)
    assert record["status"] == "provisioning"
    assert record["connector_type"] == fake_landing.FAKE_TYPE
    assert record["source_storage"] == {
        "provider": "gcs",
        "bucket": "their-fresh",
        "account": "proj-1",
    }
    # The run was handed to the provisioning worker: nothing is built yet.
    assert [e["connectorId"] for e in stack.dispatched].count(connector_id) == 1
    assert not record.get("lambda_function_name")


def test_provisioning_runs_to_awaiting_setup(stack, created):
    record = stack.record(created)
    assert record["status"] == "awaiting_setup"
    assert record["provisioning"]["state"] == "succeeded"
    assert record["connectivity_passed"] is False


def test_the_route_reconcile_leaves_a_new_landing_connector_alone(stack, created):
    """The record carries the pattern version its route was built with. Without it the
    liveness probe took the route for a stale one and rebuilt its filter (found live)."""
    from connectors.domain.route_refilter import (
        ROUTE_PATTERN_VERSION,
        VERSION_FIELD,
        plan_route_reconcile,
        route_bucket_name,
    )

    record = stack.record(created)

    assert record[VERSION_FIELD] == ROUTE_PATTERN_VERSION
    assert route_bucket_name(record) == record["landing_bucket_name"]
    assert plan_route_reconcile([record], main_account="1", main_region="us-east-1") == ([], [])


def _statements(document: dict) -> list[dict]:
    return [
        {**s, "Action": [s["Action"]] if isinstance(s["Action"], str) else s["Action"]}
        for s in document["Statement"]
    ]


def test_the_landing_bucket_has_every_setting_of_the_design(stack, created):
    bucket = landing_bucket_of(created)
    record = stack.record(created)
    assert record["landing_bucket_name"] == bucket
    assert record["landing_bucket_region"] == REGION
    s3 = stack.s3

    block = s3.get_public_access_block(Bucket=bucket)["PublicAccessBlockConfiguration"]
    assert block == {
        "BlockPublicAcls": True,
        "IgnorePublicAcls": True,
        "BlockPublicPolicy": True,
        "RestrictPublicBuckets": True,
    }
    rule = s3.get_bucket_encryption(Bucket=bucket)["ServerSideEncryptionConfiguration"]["Rules"][0]
    assert rule["ApplyServerSideEncryptionByDefault"] == {
        "SSEAlgorithm": "aws:kms",
        "KMSMasterKeyID": KMS_KEY,
    }
    assert rule["BucketKeyEnabled"] is True
    assert s3.get_bucket_versioning(Bucket=bucket)["Status"] == "Enabled"
    lifecycle = s3.get_bucket_lifecycle_configuration(Bucket=bucket)["Rules"]
    assert [r["AbortIncompleteMultipartUpload"]["DaysAfterInitiation"] for r in lifecycle] == [7]
    policy = json.loads(s3.get_bucket_policy(Bucket=bucket)["Policy"])
    refuses_plain_http = [
        s
        for s in policy["Statement"]
        if s["Effect"] == "Deny" and s["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}
    ]
    assert refuses_plain_http
    tags = {t["Key"]: t["Value"] for t in s3.get_bucket_tagging(Bucket=bucket)["TagSet"]}
    assert tags["ConnectorId"] == created
    assert tags["TenantId"] == TENANT
    assert tags["ManagedBy"]
    # moto does not return an EventBridge notification setting on a read, so the call that
    # turns it on is what is checked: made once, on this bucket, for EventBridge.
    # (the landing step and the queue shape's own notification step both do it).
    turned_on = [c for c in stack.notifications if c["Bucket"] == bucket]
    assert turned_on
    assert {json.dumps(c["NotificationConfiguration"]) for c in turned_on} == {
        json.dumps({"EventBridgeConfiguration": {}})
    }


def test_one_role_carries_the_landing_policy(stack, created):
    base = base_name(created)
    roles = [
        r["RoleName"] for r in stack.iam.list_roles()["Roles"] if r["RoleName"].startswith(base)
    ]
    assert roles == [f"{base}-role"]
    bucket = landing_bucket_of(created)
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
    actions = {a for s in s3_statements for a in s["Action"]}
    assert {"s3:GetObject", "s3:PutObject"} <= actions  # the ingest reads, the copy writes
    assert "sts:GetWebIdentityToken" not in {a for s in _statements(document) for a in s["Action"]}


def test_the_ingest_and_control_functions_exist_and_intake_is_off(stack, created):
    base = base_name(created)
    functions = {
        f["FunctionName"]
        for f in stack.lam.list_functions()["Functions"]
        if f["FunctionName"].startswith(base)
    }
    assert functions == {f"{base}-ingest", f"{base}-poll"}
    record = stack.record(created)
    assert record["lambda_function_name"] == f"{base}-poll"  # the control worker
    assert record["ingest_function_name"] == f"{base}-ingest"

    mapping = stack.lam.get_event_source_mapping(UUID=record["event_source_mapping_uuid"])
    assert mapping["FunctionArn"].endswith(f"{base}-ingest")
    assert mapping["State"] in ("Disabled", "Disabling")
    schedule = stack.scheduler.get_schedule(Name=record["tick_schedule_name"])
    assert schedule["State"] == "DISABLED"
    endpoint = stack.webhooks.of(TENANT, created)
    assert endpoint is not None and endpoint["status"] == "paused"
    assert endpoint["profile"] == "fake_profile"
    assert endpoint["profileContext"]["audience"] == endpoint["url"]
    assert record["webhook_endpoint_url"] == endpoint["url"]


def test_the_landing_bucket_is_registered_as_the_connectors_storage(stack, created):
    bucket = landing_bucket_of(created)
    roots, _rev = stack.handler.repository.storage_registered(TENANT, bucket)
    assert roots == {created: ""}
    # The same bucket is another tenant's to see nothing of.
    assert stack.handler.repository.storage_registered(OTHER_TENANT, bucket)[0] == {}


def test_the_lifecycle_events_conform_and_carry_both_storages(stack, created):
    mine = [e for e in stack.events if json.loads(e.event.detail_json)["connector_id"] == created]
    assert [e.event.detail_type for e in mine][:2] == ["ConnectorCreated", "ConnectorDisabled"]
    for entry in mine:
        assert conform_errors(entry) == [], entry.event.detail_type
    paused = json.loads(mine[1].event.detail_json)
    assert paused["reason"] == "awaiting_setup"
    assert paused["status"] == "awaiting_setup"
    assert paused["storage"]["ownership"] == "landing"
    assert paused["storage"]["bucket"] == landing_bucket_of(created)
    assert paused["storage"]["provider"] == "s3"
    assert paused["ingest_state"] == "paused"
    assert paused["source_storage"] == {
        "provider": "gcs",
        "bucket": "their-main",
        "account": "proj-1",
    }


# --------------------------------------------------------------------- the intake switches


def intake(stack: Stack, connector_id: str, tenant: str = TENANT) -> dict[str, str]:
    """The three switches of a landing connector, read from where they live."""
    record = stack.record(connector_id, tenant)
    mapping = stack.lam.get_event_source_mapping(UUID=record["event_source_mapping_uuid"])
    schedule = stack.scheduler.get_schedule(Name=record["tick_schedule_name"])
    endpoint = stack.webhooks.of(tenant, connector_id)
    return {
        "ingest_trigger": "on" if mapping["State"] in ("Enabled", "Enabling") else "off",
        "tick": "on" if schedule["State"] == "ENABLED" else "off",
        # A type without ``setup`` has no endpoint until webhook mode is turned on.
        "endpoint": (
            "none" if endpoint is None else "on" if endpoint["status"] == "active" else "off"
        ),
    }


OFF = {"ingest_trigger": "off", "tick": "off", "endpoint": "off"}
ON = {"ingest_trigger": "on", "tick": "on", "endpoint": "on"}


def test_the_setup_view_serves_the_declared_values_and_no_secret(stack, created):
    status, body = stack.call("GET", f"/connectors/{created}/setup")
    assert status == 200, body
    data = body["data"]
    values = {v["name"]: v["value"] for v in data["values"]}
    assert values == {
        "aws_account_id": ACCOUNT,
        "bucket_name": "their-main",
        "endpoint": stack.record(created)["webhook_endpoint_url"],
    }
    assert data["secrets"] == ["eventKey"]  # the name only
    assert data["outputs"] == [
        {"name": "clientId", "set": False},
        {"name": "audience", "set": False},
    ]
    # The key the platform made for the endpoint is in Secrets Manager, never in the view.
    secrets = boto3.client("secretsmanager", region_name=REGION)
    name = f"ml-dev/{TENANT}/connector/{created}/webhook-key"
    value = secrets.get_secret_value(SecretId=name)["SecretString"]
    assert value and value not in json.dumps(body)
    assert stack.record(created)["webhook_key_secret_arn"] not in json.dumps(body)


def test_a_failing_setup_check_changes_nothing(stack, created):
    stack.worker.setup_answer = FakeWorker.FAIL
    before_record = dict(stack.record(created))
    before_events = len(stack.events)

    status, body = stack.call("POST", f"/connectors/{created}/setup/check")

    assert status == 200, body
    assert body["data"]["passed"] is False
    assert body["data"]["status"] == "awaiting_setup"
    assert {c["name"]: c["status"] for c in body["data"]["checks"]} == {
        "signin": "pass",
        "read": "fail",
    }
    assert stack.record(created) == before_record
    assert intake(stack, created) == OFF
    assert len(stack.events) == before_events
    assert stack.worker.actions("check_setup")


def test_awaiting_setup_refuses_pause_and_resume(stack, created):
    for command in ("enable", "disable"):
        status, body = stack.call("POST", f"/connectors/{created}/{command}")
        assert status == 409, (command, body)
        assert body["error"]["code"] == "CONNECTOR_AWAITING_SETUP"
    assert intake(stack, created) == OFF


def test_a_passing_setup_check_activates_the_connector_and_turns_all_three_on(stack):
    own = stack.create("passing")
    stack.provision(own)
    assert intake(stack, own) == OFF
    stack.worker.setup_answer = FakeWorker.PASS
    before_events = len(stack.events)

    status, body = stack.call("POST", f"/connectors/{own}/setup/check")

    assert status == 200, body
    assert body["data"]["passed"] is True
    assert body["data"]["status"] == "active"
    # The first count was started (it is the connector's status now, until it reports).
    assert stack.record(own)["status"] == "syncing"
    assert intake(stack, own) == ON
    lifecycle = [
        e
        for e in stack.events[before_events:]
        if e.event.detail_type in ("ConnectorEnabled", "ConnectorDisabled")
    ]
    assert [e.event.detail_type for e in lifecycle] == ["ConnectorEnabled"]
    enabled = json.loads(lifecycle[0].event.detail_json)
    assert enabled["status"] == "active"
    assert enabled["ingest_state"] == "enabled"
    assert conform_errors(lifecycle[0]) == []


# --------------------------------------------------------------------- the first count (E19)


def _history(stack: Stack, connector_id: str) -> list[dict]:
    return [
        item
        for item in stack.table.scan()["Items"]
        if item["PK"] == connector_pk(TENANT, connector_id) and item["SK"].startswith("SYNC#")
    ]


def test_the_check_that_activates_a_landing_connector_starts_one_count_as_the_system(stack):
    own = stack.create("first-count")
    stack.provision(own)
    assert not _history(stack, own)  # nothing counted while it awaits its setup
    stack.worker.setup_answer = FakeWorker.PASS
    before_sync = len(stack.worker.actions("sync"))

    status, body = stack.call("POST", f"/connectors/{own}/setup/check")

    assert status == 200, body
    assert body["data"]["status"] == "active"
    # No warning row: every check the worker answered, and nothing else.
    assert [c["name"] for c in body["data"]["checks"]] == ["signin", "read", "events"]
    asked = stack.worker.actions("sync")[before_sync:]
    assert len(asked) == 1 and asked[0]["mode"] == "count"
    history = _history(stack, own)
    assert len(history) == 1
    assert history[0]["mode"] == "count" and history[0]["sync_id"] == asked[0]["syncId"]
    assert history[0]["triggered_by"] == "system"  # not the person who pressed Check
    assert history[0]["status"] == "running"
    # A count never starts the first copy.
    assert not stack.record(own).get("first_copy_started_at")


def test_a_second_check_on_the_active_connector_starts_no_other_count(stack):
    own = stack.create("second-check")
    stack.provision(own)
    activate_created(stack, own, finish_count=True)
    stack.worker.setup_answer = FakeWorker.PASS
    before = len(stack.worker.actions("sync"))

    status, body = stack.call("POST", f"/connectors/{own}/setup/check")

    assert status == 200 and body["data"]["status"] == "active"
    assert len(stack.worker.actions("sync")) == before
    assert [c["name"] for c in body["data"]["checks"]] == ["signin", "read", "events"]


def test_a_failing_check_starts_no_count(stack):
    own = stack.create("failing-check")
    stack.provision(own)
    stack.worker.setup_answer = FakeWorker.FAIL
    before_sync = len(stack.worker.actions("sync"))

    status, body = stack.call("POST", f"/connectors/{own}/setup/check")

    assert status == 200 and body["data"]["passed"] is False
    assert body["data"]["status"] == "awaiting_setup"
    assert len(stack.worker.actions("sync")) == before_sync
    assert not _history(stack, own)


def test_a_count_that_cannot_be_started_is_a_warning_row_and_the_connector_stays_active(stack):
    own = stack.create("count-fails")
    stack.provision(own)
    stack.worker.setup_answer = FakeWorker.PASS
    stack.worker.fail_actions.add("sync")
    try:
        status, body = stack.call("POST", f"/connectors/{own}/setup/check")
    finally:
        stack.worker.fail_actions.discard("sync")

    assert status == 200, body
    assert body["data"]["passed"] is True
    assert body["data"]["status"] == "active"
    warning = body["data"]["checks"][-1]
    assert (warning["name"], warning["status"], warning["code"]) == (
        "count",
        "warn",
        "COUNT_NOT_STARTED",
    )
    # The activation stands: active, intake on, and the sync lock is released so a person
    # can start the count again.
    record = stack.record(own)
    assert record["status"] == "active"
    assert intake(stack, own) == ON
    assert record.get("active_sync_job_id") in (None, "NONE")
    # The count that failed to start is on record as failed, not left running.
    assert [h["status"] for h in _history(stack, own)] == ["failed"]
    started = _start_sync(stack, own, "count")
    assert started["mode"] == "count"


# --------------------------------------------------------------------- pause and resume


def test_pause_turns_all_three_off_and_resume_turns_all_three_on(stack, created):
    activate_created(stack, created)
    status, body = stack.call("POST", f"/connectors/{created}/disable")
    assert status == 200, body
    assert stack.record(created)["status"] == "inactive"
    assert intake(stack, created) == OFF

    status, body = stack.call("POST", f"/connectors/{created}/enable")
    assert status == 200, body
    assert stack.record(created)["status"] == "active"
    assert intake(stack, created) == ON


def test_a_failed_pause_step_leaves_a_consistent_state_and_can_be_retried(stack, created):
    activate_created(stack, created)
    # Pausing closes the endpoint first: when that fails nothing else has moved.
    stack.webhooks.fail_status_changes = 1
    status, body = stack.call("POST", f"/connectors/{created}/disable")
    assert status == 502, body
    assert body["error"]["code"] == "CONNECTOR_TRIGGER_FAILED"
    assert stack.record(created)["status"] == "active"
    assert intake(stack, created) == ON

    status, _body = stack.call("POST", f"/connectors/{created}/disable")
    assert status == 200
    assert (stack.record(created)["status"], intake(stack, created)) == ("inactive", OFF)


def test_a_failed_resume_step_puts_the_earlier_ones_back_and_can_be_retried(stack, created):
    activate_created(stack, created)
    assert stack.call("POST", f"/connectors/{created}/disable")[0] == 200
    # Resuming opens the endpoint last: its failure puts the trigger and the tick back off.
    stack.webhooks.fail_status_changes = 1
    status, body = stack.call("POST", f"/connectors/{created}/enable")
    assert status == 502, body
    assert stack.record(created)["status"] == "inactive"
    assert intake(stack, created) == OFF

    status, _body = stack.call("POST", f"/connectors/{created}/enable")
    assert status == 200
    assert (stack.record(created)["status"], intake(stack, created)) == ("active", ON)


def test_patch_with_a_status_moves_all_three_too(stack, created):
    activate_created(stack, created)
    status, body = stack.call("PATCH", f"/connectors/{created}", {"status": "inactive"})
    assert status == 200, body
    assert intake(stack, created) == OFF
    status, body = stack.call("PATCH", f"/connectors/{created}", {"status": "active"})
    assert status == 200, body
    assert intake(stack, created) == ON


# --------------------------------------------------------------------- sync: count, then copy


def _start_sync(stack: Stack, connector_id: str, mode: str | None) -> dict:
    status, body = stack.call(
        "POST", f"/connectors/{connector_id}/sync", {"mode": mode} if mode else None
    )
    assert status == 200, body
    return body["data"]


def _worker_reports(stack: Stack, connector_id: str, job_id: str, stats: dict) -> None:
    status, body = stack.worker_call(
        "POST",
        f"/connectors/{connector_id}/sync/{job_id}/report",
        connector_id,
        {"status": "completed", "stats": stats},
    )
    assert status == 200, body


def test_a_count_reports_objects_and_bytes_and_does_not_start_the_first_copy(stack, created):
    activate_created(stack, created)
    assert not stack.record(created).get("first_copy_started_at")

    started = _start_sync(stack, created, "count")

    assert started["mode"] == "count"
    asked = stack.worker.actions("sync")[-1]
    assert (asked["mode"], asked["syncId"]) == ("count", started["syncId"])
    _worker_reports(
        stack,
        created,
        started["syncId"],
        {"total_objects_scanned": 42, "total_bytes_scanned": 123_456_789},
    )

    status, body = stack.call("GET", f"/connectors/{created}/sync")
    assert status == 200, body
    entry = body["data"]["items"][0]
    assert (entry["mode"], entry["status"]) == ("count", "completed")
    # On the wire, a count shows its objects and its bytes (camelCase, as every key is).
    assert entry["stats"]["totalObjectsScanned"] == 42
    assert entry["stats"]["totalBytesScanned"] == 123_456_789
    assert "total_objects_scanned" not in entry["stats"]
    assert "total_bytes_scanned" not in entry["stats"]
    assert entry["stats"]["objectsProcessed"] == 0  # nothing was copied
    assert entry["mode"] == "count"
    # The job row holds both totals too.
    job = stack.sync_table.get_item(Key={"PK": f"JOB#{started['syncId']}", "SK": "INFO"})["Item"]
    assert (job["stats"]["total_objects_scanned"], job["stats"]["total_bytes_scanned"]) == (
        42,
        123_456_789,
    )
    assert not stack.record(created).get("first_copy_started_at")
    assert stack.record(created)["status"] == "active"  # the sync lock is released


def test_a_copy_sets_the_first_copy_marker(stack, created):
    activate_created(stack, created)
    assert not stack.record(created).get("first_copy_started_at")
    started = _start_sync(stack, created, "copy")

    assert started["mode"] == "copy"
    assert stack.worker.actions("sync")[-1]["mode"] == "copy"
    assert stack.record(created)["first_copy_started_at"]
    _worker_reports(
        stack,
        created,
        started["syncId"],
        {"total_objects_scanned": 42, "total_bytes_scanned": 123_456_789, "bytes_copied": 1000},
    )
    status, body = stack.call("GET", f"/connectors/{created}/sync")
    first = body["data"]["items"][0]
    assert first["mode"] == "copy"
    assert first["stats"]["totalBytesScanned"] == 123_456_789


def test_an_omitted_mode_is_a_copy(stack, created):
    activate_created(stack, created)
    started = _start_sync(stack, created, None)
    assert started["mode"] == "copy"
    _worker_reports(stack, created, started["syncId"], {"total_objects_scanned": 1})
    status, body = stack.call("GET", f"/connectors/{created}/sync")
    stats = body["data"]["items"][0]["stats"]
    # A total the worker did not report is absent, not zero.
    assert stats["totalObjectsScanned"] == 1
    assert "totalBytesScanned" not in stats


# --------------------------------------------------------------------- another tenant


def test_a_second_tenant_gets_404_on_every_route(stack, created):
    activate_created(stack, created)
    calls_before = len(stack.worker.calls)
    record_before = dict(stack.record(created))
    events_before = len(stack.events)
    routes = [
        ("GET", f"/connectors/{created}", None),
        ("GET", f"/connectors/{created}/setup", None),
        ("POST", f"/connectors/{created}/setup/check", None),
        ("POST", f"/connectors/{created}/test", None),
        ("POST", f"/connectors/{created}/sync", {"mode": "count"}),
        ("POST", f"/connectors/{created}/sync", {"mode": "copy"}),
        ("GET", f"/connectors/{created}/sync", None),
        ("POST", f"/connectors/{created}/enable", None),
        ("POST", f"/connectors/{created}/disable", None),
        ("PATCH", f"/connectors/{created}", {"status": "inactive"}),
        ("DELETE", f"/connectors/{created}", {"confirm": True, "mode": "keep_assets"}),
    ]
    for method, path, body in routes:
        status, answer = stack.call(method, path, body, tenant=OTHER_TENANT)
        assert status == 404, (method, path, answer)
    # Nothing moved: no worker was asked, no event recorded, the record and switches are as they were.
    assert len(stack.worker.calls) == calls_before
    assert len(stack.events) == events_before
    assert stack.record(created) == record_before
    assert intake(stack, created) == ON
    # And the owner still sees it.
    assert stack.call("GET", f"/connectors/{created}")[0] == 200


# --------------------------------------------------------------------- a type without setup


def test_a_landing_type_without_setup_ends_active_with_intake_on(stack):
    connector_id = stack.create("plain", connector_type=PLAIN_TYPE)
    stack.provision(connector_id)

    record = stack.record(connector_id)
    assert record["status"] == "active", record.get("status_message")
    assert record["landing_bucket_name"] == landing_bucket_of(connector_id)
    # Poll mode: no endpoint, hooks queue or key (E20); they come with webhook mode.
    assert intake(stack, connector_id) == {**ON, "endpoint": "none"}
    assert not record.get("webhook")
    assert not record.get("webhook_endpoint_id")
    assert not record.get("hooks_queue_url")
    # Nothing to set up: the routes of a setup type answer 409.
    assert stack.call("GET", f"/connectors/{connector_id}/setup")[0] == 409
    assert stack.call("POST", f"/connectors/{connector_id}/setup/check")[0] == 409
    # Its first lifecycle events are created and enabled (no awaiting_setup pause).
    mine = [
        e for e in stack.events if json.loads(e.event.detail_json)["connector_id"] == connector_id
    ]
    assert [e.event.detail_type for e in mine] == ["ConnectorCreated", "ConnectorEnabled"]
    for entry in mine:
        assert conform_errors(entry) == []
    enabled = json.loads(mine[1].event.detail_json)
    assert enabled["storage"]["ownership"] == "landing"
    assert enabled["reason"] == "connectivity"
    # The worker is never asked to check a setup that does not exist.
    asked = [
        event for name, event in stack.worker.calls if name == f"{base_name(connector_id)}-poll"
    ]
    assert asked == []


# --------------------------------------------------------------------- delete


def _exists(call, *args, **kwargs) -> bool:
    from botocore.exceptions import ClientError

    try:
        call(*args, **kwargs)
    except ClientError as err:
        if err.response["Error"]["Code"] in (
            "ResourceNotFoundException",
            "NoSuchEntity",
            "404",
            "NoSuchBucket",
            "AWS.SimpleQueueService.NonExistentQueue",
            "QueueDoesNotExist",
        ):
            return False
        raise
    return True


@pytest.mark.parametrize("mode", ["keep_assets", "orphan_assets", "archive_assets"])
def test_delete_keeps_the_bucket_lists_it_and_removes_everything_else(stack, mode):
    connector_id = activate(stack, f"del-{mode.split('_')[0]}")
    record = stack.record(connector_id)
    bucket = landing_bucket_of(connector_id)
    base = base_name(connector_id)
    # A copy already in the bucket: it must still be there afterwards. (moto evaluates the
    # bucket policy's refusal of plain HTTP on the test's own calls, so the test takes the
    # policy off first; the policy itself is asserted above, on the main connector.)
    stack.s3.delete_bucket_policy(Bucket=bucket)
    stack.s3.put_object(Bucket=bucket, Key="media/clip.mxf", Body=b"customer bytes")
    secret_name = f"ml-dev/{TENANT}/connector/{connector_id}/webhook-key"
    secrets = boto3.client("secretsmanager", region_name=REGION)
    assert secrets.get_secret_value(SecretId=secret_name)["SecretString"]
    events_before = len(stack.events)

    # Without the confirmation nothing is deleted.
    status, preview = stack.call("DELETE", f"/connectors/{connector_id}", {"mode": mode})
    assert status == 200 and preview["data"]["requiresConfirmation"] is True
    assert stack.record(connector_id)["status"] == "active"

    status, body = stack.call(
        "DELETE", f"/connectors/{connector_id}", {"confirm": True, "mode": mode}
    )

    assert status == 200, body
    assert (body["data"]["status"], body["data"]["mode"]) == ("deleted", mode)
    # The kept bucket is listed in the answer.
    assert body["data"]["kept"] == [{"resourceType": "s3_bucket", "physicalId": bucket}]
    # A deleted connector is not found by its own tenant either; its row says why.
    assert stack.handler.repository.get_connector(connector_id, TENANT) is None
    assert stack.call("GET", f"/connectors/{connector_id}")[0] == 404
    row = stack.table.get_item(Key={"PK": connector_pk(TENANT, connector_id), "SK": "INFO"})
    assert row["Item"]["status"] == "deleted"

    # The bucket and its copy are still there.
    assert _exists(stack.s3.head_bucket, Bucket=bucket)
    assert (
        stack.s3.get_object(Bucket=bucket, Key="media/clip.mxf")["Body"].read() == b"customer bytes"
    )
    # Everything else is gone.
    assert not [
        f for f in stack.lam.list_functions()["Functions"] if f["FunctionName"].startswith(base)
    ]
    assert not [r for r in stack.iam.list_roles()["Roles"] if r["RoleName"].startswith(base)]
    assert not (stack.sqs.list_queues(QueueNamePrefix=base).get("QueueUrls") or [])
    assert not _exists(stack.scheduler.get_schedule, Name=record["tick_schedule_name"])
    assert not _exists(stack.lam.get_event_source_mapping, UUID=record["event_source_mapping_uuid"])
    assert not _exists(
        stack.lam.get_event_source_mapping, UUID=record["hooks_event_source_mapping_uuid"]
    )
    assert not stack.webhooks.of(TENANT, connector_id)
    assert not _exists(secrets.get_secret_value, SecretId=secret_name)
    events = boto3.client("events", region_name=REGION)
    assert not events.list_rules(NamePrefix=base)["Rules"]
    # The storage registry row is freed.
    assert stack.handler.repository.storage_registered(TENANT, bucket)[0] == {}
    # The runtime registry: only the kept bucket is recorded for this connector.
    rows = {
        (i["resource_type"], i["physical_id"])
        for i in stack.table.scan()["Items"]
        if i["SK"].startswith("RESOURCE#")
        and i.get("parent_entity_id") in (connector_id, None)
        and (connector_id[:8] in i["physical_id"])
    }
    assert rows == {("s3_bucket", bucket)}
    # ConnectorDeleted carries the mode and conforms.
    deleted = stack.events[events_before:][-1]
    assert deleted.event.detail_type == "ConnectorDeleted"
    assert json.loads(deleted.event.detail_json)["mode"] == mode
    assert conform_errors(deleted) == []


def test_deleting_one_connector_leaves_the_same_tenants_others_alone(stack, created):
    activate_created(stack, created)
    other = activate(stack, "neighbour")
    assert intake(stack, created) == ON
    status, _body = stack.call("DELETE", f"/connectors/{other}", {"confirm": True})
    assert status == 200
    # The first connector, in the same tenant, is untouched by the delete.
    assert stack.record(created)["status"] == "active"
    assert intake(stack, created) == ON
    assert _exists(stack.s3.head_bucket, Bucket=landing_bucket_of(created))


# --------------------------------------------------------------------- the storage registry


def test_a_landing_bucket_already_registered_to_another_connector_fails_the_run_and_rolls_back(
    stack,
):
    cid = stack.create("clash")
    bucket = landing_bucket_of(cid)
    squatter = "99999999-0000-4000-8000-000000000000"
    stack.handler.repository.register_storage(TENANT, squatter, bucket, "")
    base = base_name(cid)

    stack.provision(cid)

    record = stack.record(cid)
    assert record["status"] == "error"
    assert bucket in record["status_message"] and "already registered" in record["status_message"]
    # What the run built was deleted: no function, role, queue, schedule or endpoint remains.
    assert not [
        f for f in stack.lam.list_functions()["Functions"] if f["FunctionName"].startswith(base)
    ]
    assert not [r for r in stack.iam.list_roles()["Roles"] if r["RoleName"].startswith(base)]
    assert not (stack.sqs.list_queues(QueueNamePrefix=base).get("QueueUrls") or [])
    assert not stack.webhooks.of(TENANT, cid)
    # The other connector's claim is untouched, and this one holds none.
    roots, _rev = stack.handler.repository.storage_registered(TENANT, bucket)
    assert roots == {squatter: ""}
    assert cid not in roots


# --------------------------------------------------------------------- upgrade and rollback


def _function(stack: Stack, name: str) -> dict[str, Any]:
    """The code hash and the version marker a function carries now."""
    configuration = stack.lam.get_function(FunctionName=name)["Configuration"]
    return {
        "sha": configuration["CodeSha256"],
        "version": configuration.get("Environment", {})
        .get("Variables", {})
        .get("DEPLOYED_VERSION"),
    }


def _with_outputs(stack: Stack, name: str) -> str:
    """An active connector whose customer typed back the settings their deploy produced
    (an upgrade checks the settings against the target version)."""
    cid = activate(stack, name)
    status, body = stack.call(
        "PATCH", f"/connectors/{cid}", {"config": {"clientId": "client-1", "audience": "aud-1"}}
    )
    assert status == 200, body
    return cid


@pytest.fixture
def newer(stack):
    """``fake-landing`` 1.1.0 (pinning S3 ingest 1.2.0 and declaring a function) published
    for the length of one test; connectors made before it stay on 1.0.0."""
    yield stack.publish_upgrade
    stack.withdraw_upgrade()


def test_upgrade_and_rollback_move_every_function_together_and_refresh_the_role(stack, newer):
    cid = _with_outputs(stack, "moves")
    base = base_name(cid)
    control_v1 = _function(stack, f"{base}-poll")
    ingest_v1 = _function(stack, f"{base}-ingest")
    assert (control_v1["version"], ingest_v1["version"]) == ("fake-landing#1.0.0", "s3#1.1.0")
    newer()
    policies_before = stack.role_policies.count(f"{base}-role")

    status, body = stack.call("POST", f"/connectors/{cid}/upgrade", {"targetVersion": "1.1.0"})

    assert status == 200, body
    record = stack.record(cid)
    assert record["deployed_version"] == "fake-landing#1.1.0"
    # The control function, the declared one and the ingest function all moved: the first
    # two to 1.1.0's code, the ingest one to the package 1.1.0 pins.
    control_v2 = _function(stack, f"{base}-poll")
    ingest_v2 = _function(stack, f"{base}-ingest")
    assert control_v2["version"] == "fake-landing#1.1.0"
    assert control_v2["sha"] != control_v1["sha"]
    assert _function(stack, f"{base}-fn-copy")["sha"] == control_v2["sha"]
    assert ingest_v2["version"] == "s3#1.2.0"
    assert ingest_v2["sha"] != ingest_v1["sha"]
    assert record["ingest_deployed_version"] == "s3#1.2.0"
    assert f"{base}-fn-copy" in record["worker_function_names"].split(",")
    # The role's policy was written again for the target version.
    assert stack.role_policies.count(f"{base}-role") > policies_before

    status, body = stack.call("POST", f"/connectors/{cid}/rollback")

    assert status == 200, body
    record = stack.record(cid)
    assert record["deployed_version"] == "fake-landing#1.0.0"
    assert _function(stack, f"{base}-poll") == control_v1
    assert _function(stack, f"{base}-ingest") == ingest_v1
    assert record["ingest_deployed_version"] == "s3#1.1.0"
    # The function 1.0.0 does not declare is gone.
    assert not _exists(stack.lam.get_function, FunctionName=f"{base}-fn-copy")
    assert not record.get("worker_function_names")


def test_a_target_whose_ingest_package_is_not_published_is_refused_before_anything_changes(
    stack, newer
):
    cid = _with_outputs(stack, "refused")
    base = base_name(cid)
    newer()
    stack.catalog.pop(("s3", "1.2.0"))  # 1.1.0 pins it, but it is not published
    before = {
        "poll": _function(stack, f"{base}-poll"),
        "ingest": _function(stack, f"{base}-ingest"),
        "record": dict(stack.record(cid)),
        "policies": stack.role_policies.count(f"{base}-role"),
        "functions": {f["FunctionName"] for f in stack.lam.list_functions()["Functions"]},
    }

    status, body = stack.call("POST", f"/connectors/{cid}/upgrade", {"targetVersion": "1.1.0"})

    assert status == 409, body
    assert body["error"]["code"] == "NO_INGEST_VERSION"
    assert "s3#1.2.0" in body["error"]["message"]
    assert _function(stack, f"{base}-poll") == before["poll"]
    assert _function(stack, f"{base}-ingest") == before["ingest"]
    assert stack.role_policies.count(f"{base}-role") == before["policies"]
    assert {f["FunctionName"] for f in stack.lam.list_functions()["Functions"]} == before[
        "functions"
    ]
    assert stack.record(cid) == before["record"]


def test_another_tenant_cannot_upgrade_or_roll_back_a_landing_connector(stack, newer):
    cid = activate(stack, "foreign")
    newer()
    for path, body in (("upgrade", {"targetVersion": "1.1.0"}), ("rollback", None)):
        status, _answer = stack.call("POST", f"/connectors/{cid}/{path}", body, tenant=OTHER_TENANT)
        assert status == 404, path
    assert stack.record(cid)["deployed_version"] == "fake-landing#1.0.0"


def _runtime_rows_of(stack: Stack, connector_id: str) -> list[dict[str, Any]]:
    return [
        i
        for i in stack.table.scan()["Items"]
        if i["SK"].startswith("RESOURCE#") and connector_id[:8] in i["physical_id"]
    ]


def test_no_sweep_deletes_a_landing_bucket(stack):
    """An uninstall's sweep deletes a live connector's runtime resources, and never a landing
    bucket: that of a deleted connector is listed as kept (row and bytes left in place), and
    that of a live connector has no row to sweep.

    The sweep runs over a private copy of two connectors' rows, so it cannot touch what the
    other tests built.
    """
    from shared_utilities.resource_sweeper import sweep_tables

    gone, live = activate(stack, "swept-deleted"), activate(stack, "swept-live")
    gone_bucket, live_bucket = landing_bucket_of(gone), landing_bucket_of(live)
    stack.s3.delete_bucket_policy(Bucket=gone_bucket)
    stack.s3.put_object(Bucket=gone_bucket, Key="copy.mxf", Body=b"bytes")
    assert stack.call("DELETE", f"/connectors/{gone}", {"confirm": True})[0] == 200
    live_record = stack.record(live)

    copy = _table(boto3.resource("dynamodb", region_name=REGION), f"sweep-{gone[:8]}")
    rows = _runtime_rows_of(stack, gone) + _runtime_rows_of(stack, live)
    for row in rows:
        copy.put_item(Item=row)
    assert [r["physical_id"] for r in rows if r["resource_type"] == "s3_bucket"] == [gone_bucket]

    result = sweep_tables([copy.name], region=REGION)

    assert [k["physical_id"] for k in result.kept] == [gone_bucket]
    assert not [
        d for d in result.deleted + result.already_absent if d["resource_type"] == "s3_bucket"
    ]
    assert result.failed == []
    assert result.deleted  # the live connector's runtime resources were swept
    # Its ingest function is gone; both buckets, and the kept bucket's bytes, are not.
    assert not _exists(stack.lam.get_function, FunctionName=live_record["ingest_function_name"])
    assert _exists(stack.s3.head_bucket, Bucket=live_bucket)
    assert _exists(stack.s3.head_bucket, Bucket=gone_bucket)
    assert stack.s3.list_objects_v2(Bucket=gone_bucket)["KeyCount"] == 1
    left = [i["physical_id"] for i in copy.scan()["Items"] if i["resource_type"] == "s3_bucket"]
    assert left == [gone_bucket]  # the row that lists it stays
