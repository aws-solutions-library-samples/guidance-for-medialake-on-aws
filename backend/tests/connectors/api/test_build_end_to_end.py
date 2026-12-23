"""A connector is built by its real plan against moto, then checked resource by resource.

The provisioning flow, the plans and the provisioner run unchanged; the AWS calls go to
moto's Lambda, SQS, IAM, EventBridge, EventBridge Scheduler, S3, DynamoDB and Secrets
Manager. The shipped templates decide what is built. A test asserts the queues,
dead-letter queues, event source mappings, schedule and rule that must exist afterwards,
which a test that mocks the provisioner cannot see (a deleted trigger leaves no trace in
a mock).

What moto cannot cover: it never runs a function, so no worker code executes (the worker
calls of webhook activation are stand-ins, as are the webhooks service, the role policy
refresh and the worker environment push); it does not enforce IAM, so a missing grant is
not seen; it does not deliver a queue's messages to a mapping; and it does not model
Lambda's mapping states, scaling cap or throttles as AWS does.
"""

from __future__ import annotations

import copy
import io
import sys
import zipfile

import boto3
import pytest

from connectors.domain import provisioning as run_state
from connectors.domain.declaration import declaration_of
from tests._support.connector_templates import template, version_entry
from tests.connectors.api.test_webhook_flow import (  # noqa: F401
    CID,
    ENDPOINT_URL,
    PK,
    TABLE,
    TENANT,
    _activating,
    _event,
    env,
    hooks,
)

REGION = "us-east-1"
ARTIFACTS = "artifact-bucket"
SOURCE_BUCKET = "media-source"
TARGET_BUCKET = "media-target"
TARGET_ID = "7a2e0000-0000-4000-8000-000000000001"
BASE = f"ml-dev-connector-{CID[:8]}"
INTEGRATION_ARN = (
    f"arn:aws:secretsmanager:{REGION}:1:secret:ml-dev/{TENANT}/integration/int-1-AbC123"
)


def _zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("handler.py", "def handler(event, context):\n    return {}\n")
    return buffer.getvalue()


class Build:
    """One moto account, the flow wired to it, and readers of what it holds."""

    def __init__(self, env_, monkeypatch) -> None:
        import provisioner as provisioner_module
        import provisioning_flow

        self.env = env_
        self.pf = provisioning_flow
        monkeypatch.setattr(provisioner_module.time, "sleep", lambda _s: None)
        monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-bus")
        monkeypatch.setenv("CONNECTOR_TICK_ROLE_ARN", "arn:aws:iam::123456789012:role/tick")
        monkeypatch.setenv(
            "ASSET_API_EXECUTE_ARN", f"arn:aws:execute-api:{REGION}:123456789012:api1/v1/*/assets*"
        )
        monkeypatch.delenv("INTEGRATION_API_EXECUTE_ARN", raising=False)
        monkeypatch.delenv("INTEGRATIONS_CMK_ARN", raising=False)
        monkeypatch.delenv("EVENT_BUS_ARN", raising=False)

        self.s3 = boto3.client("s3", region_name=REGION)
        self.lam = boto3.client("lambda", region_name=REGION)
        self.sqs = boto3.client("sqs", region_name=REGION)
        self.scheduler = boto3.client("scheduler", region_name=REGION)
        self.events = boto3.client("events", region_name=REGION)
        self.iam = boto3.client("iam", region_name=REGION)
        for bucket in (ARTIFACTS, SOURCE_BUCKET, TARGET_BUCKET):
            self.s3.create_bucket(Bucket=bucket)
        # The platform's DLQ escalator: queue-shape connectors attach their DLQ to it.
        self.iam.create_role(RoleName="escalator", AssumeRolePolicyDocument="{}")
        escalator = self.lam.create_function(
            FunctionName="escalator",
            Runtime="python3.13",
            Role="arn:aws:iam::123456789012:role/escalator",
            Handler="handler.handler",
            Code={"ZipFile": _zip()},
        )
        monkeypatch.setenv("ESCALATOR_FUNCTION_ARN", escalator["FunctionArn"])

        self.provisioner = provisioner_module.ConnectorProvisioner(region=REGION)
        monkeypatch.setattr(provisioning_flow, "provisioner", self.provisioner)
        monkeypatch.setattr(provisioning_flow, "repository", env_.repo)
        monkeypatch.setattr(provisioning_flow, "CONNECTORS_TABLE", TABLE)
        monkeypatch.setattr(provisioning_flow, "base_url_configured", lambda: True)
        monkeypatch.setattr(provisioning_flow, "get_base_url", lambda: "https://api.example/v1")
        monkeypatch.setattr(provisioning_flow, "_parse_lambda_layers", lambda: [])
        monkeypatch.setattr(provisioning_flow, "publish_realtime", lambda **_kw: "id")
        monkeypatch.setattr(provisioning_flow.connector_outbox, "publish", lambda *_a, **_k: None)
        env_.flow.provisioner = self.provisioner
        monkeypatch.setattr(env_.flow, "_connector_registry", provisioning_flow._connector_registry)

    # --- building -------------------------------------------------------------

    def build(
        self,
        connector_type: str,
        version: str,
        config: dict,
        entry_template: dict | None = None,
        **fields,
    ) -> dict:
        entry = version_entry(connector_type, version)
        if entry_template is not None:
            entry.template = entry_template
        self.s3.put_object(Bucket=entry.s3_bucket, Key=entry.s3_key, Body=_zip())
        item = {
            "PK": PK,
            "SK": "INFO",
            "connector_id": CID,
            "tenant_id": TENANT,
            "name": "Example",
            "connector_type": connector_type,
            "status": "provisioning",
            "config": config,
            "provisioning": run_state.initial_block(
                9, hooks_now(), run_id="r1", step_keys=run_state.step_keys_for([])
            ),
            **fields,
        }
        self.env.table.put_item(Item=item)
        self.env.repo.get_latest_version = lambda _type: entry
        self.pf.provision_connector_infrastructure(
            tenant_id=TENANT, connector_id=CID, user_id="u1", item=item
        )
        return self.env.table.get_item(Key={"PK": PK, "SK": "INFO"})["Item"]

    # --- what exists ----------------------------------------------------------

    def queues(self) -> dict[str, dict]:
        urls = self.sqs.list_queues().get("QueueUrls", [])
        return {
            url.rsplit("/", 1)[-1]: self.sqs.get_queue_attributes(
                QueueUrl=url, AttributeNames=["All"]
            )["Attributes"]
            for url in urls
        }

    def mappings(self) -> set[tuple[str, str]]:
        """``(queue name, function name)`` of every event source mapping."""
        out = set()
        for mapping in self.lam.list_event_source_mappings()["EventSourceMappings"]:
            out.add(
                (
                    mapping["EventSourceArn"].rsplit(":", 1)[-1],
                    mapping["FunctionArn"].rsplit(":", 1)[-1],
                )
            )
        return out

    def functions(self) -> set[str]:
        return {
            f["FunctionName"]
            for f in self.lam.list_functions()["Functions"]
            if f["FunctionName"].startswith(BASE)
        }

    def schedules(self) -> set[str]:
        return {s["Name"] for s in self.scheduler.list_schedules()["Schedules"]}

    def rules(self) -> set[str]:
        return {r["Name"] for r in self.events.list_rules()["Rules"]}

    def roles(self) -> set[str]:
        return {
            r["RoleName"] for r in self.iam.list_roles()["Roles"] if r["RoleName"].startswith(BASE)
        }

    def registered(self) -> set[tuple[str, str]]:
        items = self.env.table.scan()["Items"]
        return {
            (i["resource_type"], i["physical_id"]) for i in items if i["SK"].startswith("RESOURCE#")
        }

    def redrive_target(self, queue: str) -> str:
        import json

        return json.loads(self.queues()[queue]["RedrivePolicy"])["deadLetterTargetArn"].rsplit(
            ":", 1
        )[-1]


def hooks_now():
    from datetime import UTC, datetime

    return datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def build(env, monkeypatch):  # noqa: F811
    return Build(env, monkeypatch)


def _poll_box_template() -> dict:
    """The poll shape with two declared worker functions (a copy and a report function),
    a tick and a webhook profile: Box's 2.0.0 template without its ``landing_bucket`` and
    ``source_storage`` blocks.

    Box itself is built in the landing shape (``test_box_landing_end_to_end``); these tests
    are about what the poll shape and webhook activation do with worker functions, which a
    landing type reuses, so they keep Box's functions and drop the landing blocks.
    """
    declared = copy.deepcopy(template("box", "2.0.0"))
    declared.pop("landing_bucket")
    declared.pop("source_storage")
    # The bucket variable is the landing shape's; a poll shape cannot provide it.
    declared["environment"]["required"].remove("LANDING_BUCKET")
    return declared


def _box_fields(build) -> dict:
    """What a poll-shape record needs beside its settings: nothing (no copy target)."""
    return {}


BOX_CONFIG = {"integrationId": "int-1"}


def _build_box(build, config: dict | None = None) -> dict:
    return build.build("box", "2.0.0", config or BOX_CONFIG, entry_template=_poll_box_template())


def test_s3_1_1_0_builds_its_queues_trigger_rule_and_role(build) -> None:
    item = build.build("s3", "1.1.0", {"bucketName": SOURCE_BUCKET})

    queues = build.queues()
    assert {f"{BASE}-ingestion", f"{BASE}-dlq"} <= set(queues)
    assert build.redrive_target(f"{BASE}-ingestion") == f"{BASE}-dlq"
    assert (f"{BASE}-ingestion", f"{BASE}-ingest") in build.mappings()
    # The platform escalator reads the dead-letter queue.
    assert (f"{BASE}-dlq", "escalator") in build.mappings()
    assert build.functions() == {f"{BASE}-ingest"}
    assert build.rules() == {f"{BASE}-rule"}
    assert build.roles() == {f"{BASE}-role"}
    assert build.schedules() == set()
    assert item["deployed_version"] == "s3#1.1.0"
    # Not asserted: the connectivity gate reads the bucket notification back, which moto
    # does not return for EventBridge, so it leaves the connector inactive here.
    assert {
        ("sqs_queue", f"{BASE}-ingestion"),
        ("sqs_queue", f"{BASE}-dlq"),
        ("lambda", f"{BASE}-ingest"),
        ("eventbridge_rule", f"{BASE}-rule"),
        ("iam_role", f"{BASE}-role"),
    } <= build.registered()


def test_tams_1_1_0_builds_a_ticked_worker_and_no_queues(build) -> None:
    item = build.build("tams", "1.1.0", {"integrationId": "int-1"})

    assert build.functions() == {f"{BASE}-poll"}
    assert build.schedules() == {f"{BASE}-tick"}
    assert build.roles() == {f"{BASE}-role"}
    assert not build.queues()
    assert not build.mappings()
    assert item["deployed_version"] == "tams#1.1.0"
    assert {
        ("lambda", f"{BASE}-poll"),
        ("scheduler_schedule", f"{BASE}-tick"),
        ("iam_role", f"{BASE}-role"),
    } <= build.registered()


def test_box_in_poll_mode_builds_its_copy_function_queue_and_trigger(build) -> None:
    item = _build_box(build)

    assert build.functions() == {f"{BASE}-poll", f"{BASE}-fn-copy", f"{BASE}-fn-report"}
    queues = build.queues()
    assert {
        f"{BASE}-fn-copy",
        f"{BASE}-fn-copy-dlq",
        f"{BASE}-fn-report",
        f"{BASE}-fn-report-dlq",
    } <= set(queues)
    assert build.redrive_target(f"{BASE}-fn-copy") == f"{BASE}-fn-copy-dlq"
    assert build.redrive_target(f"{BASE}-fn-report") == f"{BASE}-fn-report-dlq"
    assert (f"{BASE}-fn-copy", f"{BASE}-fn-copy") in build.mappings()
    assert (f"{BASE}-fn-report", f"{BASE}-fn-report") in build.mappings()
    assert build.schedules() == {f"{BASE}-tick"}
    assert set(item["worker_function_names"].split(",")) == {
        f"{BASE}-fn-copy",
        f"{BASE}-fn-report",
    }
    assert item["worker_function_mapping_uuids"]
    assert {
        ("sqs_queue", f"{BASE}-fn-copy"),
        ("sqs_queue", f"{BASE}-fn-copy-dlq"),
        ("lambda", f"{BASE}-fn-copy"),
        ("sqs_queue", f"{BASE}-fn-report"),
        ("sqs_queue", f"{BASE}-fn-report-dlq"),
        ("lambda", f"{BASE}-fn-report"),
    } <= build.registered()
    assert len(item["worker_function_mapping_uuids"].split(",")) == 2
    assert {
        ("event_source_mapping", uuid) for uuid in item["worker_function_mapping_uuids"].split(",")
    } <= build.registered()


def _activate_box(build, monkeypatch) -> dict:
    """Build a Box connector in webhook mode, then run webhook activation on it."""
    flow = build.env.flow
    declaration = declaration_of(_poll_box_template(), strict=True)
    monkeypatch.setattr(sys.modules["handler"], "declaration_for", lambda _item: declaration)
    monkeypatch.setattr(flow, "integration_secret_arn", lambda *_a: INTEGRATION_ARN)
    config = {**BOX_CONFIG, "ingestMode": "webhook", "reconcileIntervalMinutes": 5}
    _build_box(build, config)
    # The plan's settings are those the version declares; the record keeps the type.
    build.env.table.update_item(
        Key={"PK": PK, "SK": "INFO"},
        UpdateExpression="SET webhook = :w",
        ExpressionAttributeValues={":w": _activating()},
    )
    result = flow.run_activate(_event(), None)
    assert result["status"] == "active", result
    return build.env.table.get_item(Key={"PK": PK, "SK": "INFO"})["Item"]


def test_box_in_webhook_mode_keeps_the_copy_trigger_and_adds_the_hooks_trigger(
    build, monkeypatch
) -> None:
    record = _activate_box(build, monkeypatch)

    mappings = build.mappings()
    # The one the review found deleted: the copy function's own queue trigger.
    assert (f"{BASE}-fn-copy", f"{BASE}-fn-copy") in mappings
    assert (f"{BASE}-hooks.fifo", f"{BASE}-poll") in mappings
    queues = build.queues()
    assert {
        f"{BASE}-fn-copy",
        f"{BASE}-fn-copy-dlq",
        f"{BASE}-hooks.fifo",
        f"{BASE}-hooks-dlq.fifo",
    } <= set(queues)
    assert build.redrive_target(f"{BASE}-hooks.fifo") == f"{BASE}-hooks-dlq.fifo"
    assert build.redrive_target(f"{BASE}-fn-copy") == f"{BASE}-fn-copy-dlq"
    assert build.schedules() == {f"{BASE}-tick"}
    assert record["webhook"]["state"] == "active"
    assert record["hooks_event_source_mapping_uuid"]
    # Box keeps its keys on the integration: the platform made no key secret.
    assert "webhook_key_secret_arn" not in record
    assert ENDPOINT_URL  # the endpoint is the webhooks service's (a stand-in here)


# --- A build that is killed part-way ------------------------------------------------


class Killed(BaseException):
    """The worker is gone: nothing catches it, so nothing rolls back."""


class _KilledAtSchedule:
    """The Scheduler client, with the tick schedule's creation being the last thing done."""

    def __init__(self, real) -> None:
        self._real = real

    def __getattr__(self, name):
        if name == "create_schedule":

            def kill(**_kw):
                raise Killed

            return kill
        return getattr(self._real, name)


def _kill_box_build(build) -> None:
    real = build.provisioner.scheduler
    build.provisioner._scheduler = _KilledAtSchedule(real)
    with pytest.raises(Killed):
        _build_box(build)
    build.provisioner._scheduler = real


KILLED_LEAVES = {
    ("lambda", f"{BASE}-poll"),
    ("lambda", f"{BASE}-fn-copy"),
    ("sqs_queue", f"{BASE}-fn-copy"),
    ("sqs_queue", f"{BASE}-fn-copy-dlq"),
    ("lambda", f"{BASE}-fn-report"),
    ("sqs_queue", f"{BASE}-fn-report"),
    ("sqs_queue", f"{BASE}-fn-report-dlq"),
    ("iam_role", f"{BASE}-role"),
}


def test_a_killed_build_leaves_every_resource_it_made_recorded(build) -> None:
    _kill_box_build(build)

    # The build made these and never reached its last step.
    assert build.functions() == {f"{BASE}-poll", f"{BASE}-fn-copy", f"{BASE}-fn-report"}
    assert not build.schedules()
    rows = build.registered()
    assert rows >= KILLED_LEAVES
    assert {t for t, _ in rows} >= {"event_source_mapping", "log_group"}
    # The record names none of it: only the registry rows can find it.
    record = build.env.table.get_item(Key={"PK": PK, "SK": "INFO"})["Item"]
    assert "lambda_function_name" not in record


def test_a_retry_of_a_killed_build_clears_what_it_left_and_builds_once(build) -> None:
    _kill_box_build(build)
    first_mappings = build.mappings()
    assert first_mappings

    item = _build_box(build)

    assert build.functions() == {f"{BASE}-poll", f"{BASE}-fn-copy", f"{BASE}-fn-report"}
    assert (f"{BASE}-fn-copy", f"{BASE}-fn-copy") in build.mappings()
    assert (f"{BASE}-fn-report", f"{BASE}-fn-report") in build.mappings()
    # One mapping for each extra function: the killed run's are gone, not added to.
    assert len(build.mappings()) == 2
    assert build.schedules() == {f"{BASE}-tick"}
    assert item["tick_schedule_name"] == f"{BASE}-tick"
    assert build.registered() >= KILLED_LEAVES


def test_a_delete_of_a_killed_build_removes_what_it_left(build) -> None:
    _kill_box_build(build)

    retained = build.pf.clear_unfinished_build(
        build.provisioner, tenant_id=TENANT, connector_id=CID
    )

    assert retained == []
    assert not build.functions()
    assert not build.queues()
    assert not build.mappings()
    assert not build.roles()
    assert not build.registered()


def test_a_rollback_in_process_leaves_nothing_and_nothing_recorded(build) -> None:
    class Fails:
        def __init__(self, real) -> None:
            self._real = real

        def __getattr__(self, name):
            if name == "create_schedule":

                def fail(**_kw):
                    raise RuntimeError("the schedule could not be made")

                return fail
            return getattr(self._real, name)

    build.provisioner._scheduler = Fails(build.provisioner.scheduler)
    with pytest.raises(build.pf.ProvisioningFailedError):
        _build_box(build)

    assert not build.functions()
    assert not build.queues()
    assert not build.mappings()
    assert not build.roles()
    assert not build.registered()


def test_what_a_rollback_cannot_delete_stays_recorded(build, monkeypatch) -> None:
    class Fails:
        def __init__(self, real) -> None:
            self._real = real

        def __getattr__(self, name):
            if name == "create_schedule":

                def fail(**_kw):
                    raise RuntimeError("the schedule could not be made")

                return fail
            return getattr(self._real, name)

    build.provisioner._scheduler = Fails(build.provisioner.scheduler)
    monkeypatch.setattr(build.provisioner, "_delete_connector_role", lambda _id: False)
    with pytest.raises(build.pf.ProvisioningFailedError):
        _build_box(build)

    assert build.registered() == {("iam_role", f"{BASE}-role")}
