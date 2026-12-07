"""Provisioning for S3 GetPart first-part intake (``partIngest``, connector >= 3.8.0).

A part-ingest connector's role can read in-progress uploads on its own bucket, and its
S3 route also matches S3's multipart-upload part-created and aborted events. That route
is always a classic default-bus rule: the shared EventsV2 ``aws.s3`` event source
carries only ``S3_CONNECTOR_DETAIL_TYPES``. Nothing else is provisioned for it. A
connector without the flag is provisioned exactly as before.
"""

import json
import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "test-connector")

import pytest
from api.provisioner import ConnectorProvisioner  # noqa: E402
from domain.route_refilter import (  # noqa: E402
    PART_INGEST_DETAIL_TYPES,
    ROUTE_PATTERN_VERSION,
    plan_route_reconcile,
)

CONNECTOR_ID = "abc12345-6789-0000-0000-000000000000"
TENANT_ID = "tenant-1"
BUCKET = "getpart-bucket"
WORKER_ARN = "arn:aws:lambda:ca-central-1:123456789012:function:ml-dev-connector-abc12345-ingest"
PART_EVENTS = set(PART_INGEST_DETAIL_TYPES)


@pytest.fixture
def clients():
    sqs = MagicMock()
    sqs.create_queue.return_value = {"QueueUrl": "https://sqs.example/q"}
    sqs.get_queue_attributes.return_value = {"Attributes": {"QueueArn": "arn:aws:sqs:x:1:q"}}
    events = MagicMock()
    events.put_rule.return_value = {"RuleArn": "arn:aws:events:ca-central-1:1:rule/r"}
    s3 = MagicMock()
    s3.get_bucket_notification_configuration.return_value = {}
    lam = MagicMock()
    lam.create_event_source_mapping.return_value = {"UUID": "esm-1"}
    lam.create_function.return_value = {"FunctionArn": WORKER_ARN}
    lam.get_function.return_value = {"Configuration": {"State": "Active"}}
    iam = MagicMock()
    iam.create_role.return_value = {"Role": {"Arn": "arn:aws:iam::1:role/ml-dev-connector-r"}}
    iam.exceptions.EntityAlreadyExistsException = type("EntityAlreadyExists", (Exception,), {})
    return {"sqs": sqs, "events": events, "s3": s3, "lambda": lam, "iam": iam}


@pytest.fixture
def provisioner(clients, monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    # Same region as the provisioner, so the Worker's code is referenced from the
    # artifact bucket rather than downloaded (the cross-region path).
    monkeypatch.setenv("AWS_REGION", "ca-central-1")
    with patch("api.provisioner.time.sleep"):
        yield ConnectorProvisioner(
            region="ca-central-1",
            account_id="123456789012",
            sqs_client=clients["sqs"],
            events_client=clients["events"],
            s3_client=clients["s3"],
            scheduler_client=MagicMock(),
            lambda_client=clients["lambda"],
            iam_client=clients["iam"],
        )


def _provision(provisioner, **overrides):
    kwargs = {
        "connector_id": CONNECTOR_ID,
        "tenant_id": TENANT_ID,
        "bucket_name": BUCKET,
        "bucket_region": "ca-central-1",
        "event_bus_name": "bus",
        "prefix": "incoming/",
        "version_s3_bucket": "artifact-bucket",
        "version_s3_key": "connectors/s3/3.8.0/h/handler.zip",
        "deployed_version": "s3#3.8.0",
    }
    kwargs.update(overrides)
    return provisioner.provision_connector(**kwargs)


def _statements(clients) -> dict[str, dict]:
    doc = clients["iam"].put_role_policy.call_args.kwargs["PolicyDocument"]
    return {s["Sid"]: s for s in json.loads(doc)["Statement"]}


def _s3_rule_pattern(clients) -> dict:
    return json.loads(clients["events"].put_rule.call_args_list[0].kwargs["EventPattern"])


class TestWithoutPartIngest:
    def test_nothing_extra_is_provisioned(self, provisioner, clients):
        _provision(provisioner)
        assert "S3PartIngestObjects" not in _statements(clients)
        assert not PART_EVENTS & set(_s3_rule_pattern(clients)["detail-type"])


class TestWithPartIngest:
    def test_role_can_read_in_progress_uploads_on_its_bucket_only(self, provisioner, clients):
        _provision(provisioner, part_ingest=True)
        objects = _statements(clients)["S3PartIngestObjects"]
        assert objects["Action"] == ["s3:GetIncompleteUpload"]
        assert objects["Resource"] == [f"arn:aws:s3:::{BUCKET}/*"]

    def test_s3_rule_also_routes_the_multipart_upload_events(self, provisioner, clients):
        _provision(provisioner, part_ingest=True)
        pattern = _s3_rule_pattern(clients)
        assert set(pattern["detail-type"]) >= PART_EVENTS
        assert "Object Created" in pattern["detail-type"]
        assert pattern["detail"]["bucket"]["name"] == [BUCKET]

    def test_only_the_worker_and_its_rule_are_created(self, provisioner, clients):
        _provision(provisioner, part_ingest=True)
        functions = [
            c.kwargs["FunctionName"] for c in clients["lambda"].create_function.call_args_list
        ]
        assert functions == ["ml-dev-connector-abc12345-ingest"]
        rules = [c.kwargs["Name"] for c in clients["events"].put_rule.call_args_list]
        assert rules == ["ml-dev-connector-abc12345-rule"]
        assert not any(
            "ScheduleExpression" in c.kwargs for c in clients["events"].put_rule.call_args_list
        )

    def test_bucket_gets_eventbridge_notifications(self, provisioner, clients):
        _provision(provisioner, part_ingest=True)
        clients["s3"].put_bucket_notification_configuration.assert_called_once_with(
            Bucket=BUCKET, NotificationConfiguration={"EventBridgeConfiguration": {}}
        )

    def test_refresh_keeps_the_part_ingest_grant(self, provisioner, clients):
        provisioner.refresh_connector_role_policy(
            CONNECTOR_ID,
            bucket_name=BUCKET,
            queue_arn="arn:aws:sqs:x:1:q",
            dlq_t1_arn="arn:aws:sqs:x:1:dlq",
            event_bus_name="bus",
            part_ingest=True,
        )
        assert "S3PartIngestObjects" in _statements(clients)

    def test_a_filter_update_keeps_the_multipart_upload_events(self, provisioner, clients):
        provisioner.update_connector_filter(
            "ml-dev-connector-abc12345-rule", BUCKET, "incoming/", part_ingest=True
        )
        pattern = json.loads(clients["events"].put_rule.call_args.kwargs["EventPattern"])
        assert set(pattern["detail-type"]) >= PART_EVENTS

    def test_gets_a_classic_rule_even_where_eventsv2_routes_are_configured(
        self, provisioner, clients
    ):
        routes = MagicMock()
        provisioner._routes = routes  # an EventsV2 deployment
        _provision(provisioner, part_ingest=True)
        routes.create.assert_not_called()
        assert set(_s3_rule_pattern(clients)["detail-type"]) >= PART_EVENTS

    def test_the_class_alias_is_the_domain_constant(self):
        assert ConnectorProvisioner.PART_INGEST_DETAIL_TYPES == PART_INGEST_DETAIL_TYPES


class TestRouteReconcile:
    """The liveness probe's re-filter must keep a part-ingest connector's part events."""

    @staticmethod
    def _connector(part_ingest: bool) -> dict:
        return {
            "connector_id": CONNECTOR_ID,
            "tenant_id": TENANT_ID,
            "bucket_name": BUCKET,
            "prefix": "incoming/",
            "event_bridge_rule_name": "ml-dev-connector-abc12345-rule",
            "route_pattern_version": ROUTE_PATTERN_VERSION - 1,
            "part_ingest": part_ingest,
        }

    def test_keeps_the_multipart_upload_events(self):
        (item,), _ = plan_route_reconcile(
            [self._connector(True)], main_account="123456789012", main_region="ca-central-1"
        )
        assert set(json.loads(item["pattern"])["detail-type"]) >= PART_EVENTS

    def test_adds_nothing_without_part_ingest(self):
        (item,), _ = plan_route_reconcile(
            [self._connector(False)], main_account="123456789012", main_region="ca-central-1"
        )
        assert not PART_EVENTS & set(json.loads(item["pattern"])["detail-type"])
