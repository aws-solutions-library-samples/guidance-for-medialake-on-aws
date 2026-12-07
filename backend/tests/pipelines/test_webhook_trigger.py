"""webhook-trigger on the pipelines side: pattern, deploy dispatch, trigger-worker start.

The webhooks domain publishes ``WebhookReceived`` with a ready ``trigger-output/2``
envelope and a pre-minted ``execution_name``; these tests pin that the pipeline's rule
matches exactly its own node's endpoint and that the worker starts the run under the
name the caller was given in the 202.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

_src = str(Path(__file__).resolve().parents[2] / "src" / "pipelines")
if _src not in sys.path:
    sys.path.insert(0, _src)

from pipelines.domain.trigger_provisioner import (  # noqa: E402
    TRIGGER_NODE_TYPES,
    build_webhook_trigger_pattern,
)
from pipelines.domain.validation import validate_event_pattern  # noqa: E402
from pipelines.workers.deploy_pipeline.handler import (  # noqa: E402
    _node_to_trigger_config,
    _trigger_can_supply_subject,
    _validate_trigger_patterns,
)
from pipelines.workers.trigger.handler import _process_record  # noqa: E402
from shared_utilities.trigger_envelope import OriginKind, build_envelope  # noqa: E402

TENANT = "t-123"
PIPELINE = "pipe-abc"
INSTANCE = "n_webhook"
MANIFEST = (
    Path(__file__).resolve().parents[3]
    / "extensions"
    / "nodes"
    / "webhook-trigger"
    / "1.0.0"
    / "node-manifest.json"
)


def _node(configuration: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        node_type="webhook-trigger",
        configuration=configuration or {},
        alias="hook",
        instance_id=INSTANCE,
    )


class TestPattern:
    def test_matches_only_this_nodes_endpoint_target(self):
        pattern = build_webhook_trigger_pattern(TENANT, PIPELINE, INSTANCE, {})
        assert pattern == {
            "source": ["media-lake.webhooks"],
            "detail-type": ["WebhookReceived"],
            "detail": {
                "tenant_id": [TENANT],
                "kind": ["trigger"],
                "pipeline_id": [PIPELINE],
                "trigger_instance_id": [INSTANCE],
            },
        }
        assert validate_event_pattern(pattern).is_valid

    def test_filter_is_nested_under_mapped_fields(self):
        pattern = build_webhook_trigger_pattern(
            TENANT,
            PIPELINE,
            INSTANCE,
            {"detail_filter": {"tenant_id": ["other"], "issueType": ["Bug"]}},
        )
        # The filter cannot reach tenant_id or the target keys.
        assert pattern["detail"]["tenant_id"] == [TENANT]
        assert pattern["detail"]["fields"] == {"tenant_id": ["other"], "issueType": ["Bug"]}

    def test_non_object_filter_refused(self):
        with pytest.raises(ValueError):
            build_webhook_trigger_pattern(TENANT, PIPELINE, INSTANCE, {"detail_filter": ["x"]})

    def test_instance_id_required(self):
        with pytest.raises(ValueError):
            build_webhook_trigger_pattern(TENANT, PIPELINE, "", {})


class TestDeploy:
    def test_is_a_trigger_node_type(self):
        assert "webhook-trigger" in TRIGGER_NODE_TYPES

    def test_manifest_matches_registration(self):
        manifest = json.loads(MANIFEST.read_text())
        assert manifest["node_id"] == "webhook-trigger"
        assert manifest["category"] == "trigger"
        assert "build" not in manifest  # no artifact: EventBridge-only trigger

    def test_node_compiles_to_webhook_rule(self):
        tc = _node_to_trigger_config(_node(), pipeline_id=PIPELINE, tenant_id=TENANT)
        assert tc.event_pattern["source"] == ["media-lake.webhooks"]
        assert tc.event_pattern["detail"]["trigger_instance_id"] == [INSTANCE]

    def test_valid_filter_passes_deploy_validation(self):
        node = _node({"detail_filter": {"issueType": ["Bug"]}})
        assert _validate_trigger_patterns([node], pipeline_id=PIPELINE, tenant_id=TENANT) is None

    def test_bad_filter_fails_in_validate_not_putrule(self):
        err = _validate_trigger_patterns(
            [_node({"detail_filter": "Bug"})], pipeline_id=PIPELINE, tenant_id=TENANT
        )
        assert err is not None
        assert err.stage == "validate"
        assert "hook" in err.message

    def test_can_supply_a_subject(self):
        assert _trigger_can_supply_subject([_node()])


def _webhook_event(execution_name: str) -> dict:
    envelope = build_envelope(
        origin=OriginKind.WEBHOOK,
        params={"issueKey": "MED-42"},
        triggered_by="whk_abc",
    )
    envelope["origin"].update({"endpointId": "whk_abc", "deliveryId": "dlv_1"})
    return {
        "source": "media-lake.webhooks",
        "detail-type": "WebhookReceived",
        "detail": {
            "tenant_id": "tenant-xyz",
            "kind": "trigger",
            "endpoint_id": "whk_abc",
            "delivery_id": "dlv_1",
            "pipeline_id": "pipe-abc",
            "trigger_instance_id": INSTANCE,
            "execution_name": execution_name,
            "fields": {"issueKey": "MED-42"},
            "envelope": envelope,
        },
    }


class TestTriggerWorkerStart:
    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", "arn:sfn:test")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    @patch("pipelines.workers.trigger.handler.TENANT_ID", "")
    @patch("pipelines.workers.trigger.handler.DATA_BUCKET", "pipeline-data")
    @patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_00001"])
    @patch("pipelines.workers.trigger.handler.TRIGGER_INSTANCE_ID", INSTANCE)
    @patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", 40)
    def test_starts_under_pre_minted_name_with_params_only_envelope(self, get_sfn, get_s3):
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": []}
        sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
        get_sfn.return_value = sfn
        s3 = MagicMock()
        get_s3.return_value = s3

        _process_record({"body": json.dumps(_webhook_event("pipe-abc-0123456789abcdef"))})

        sfn.start_execution.assert_called_once()
        call = sfn.start_execution.call_args[1]
        # The id returned to the caller in the 202 is the id of the run.
        assert call["name"] == "pipe-abc-0123456789abcdef"
        context = json.loads(call["input"])["context"]
        assert context["tenant_id"] == "tenant-xyz"
        assert context["input_subjects"] == []

        trigger_output = next(
            json.loads(c[1]["Body"])["data"]
            for c in s3.put_object.call_args_list
            if c[1]["Key"].endswith(f"nodes/{INSTANCE}/output.json")
        )
        assert trigger_output["params"] == {"issueKey": "MED-42"}
        assert trigger_output["origin"]["kind"] == "webhook"
        assert trigger_output["origin"]["endpointId"] == "whk_abc"
        assert trigger_output["origin"]["deliveryId"] == "dlv_1"


class TestTriggerRejected:
    @patch("pipelines.workers.trigger.handler._get_events_client")
    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    def test_refused_envelope_is_announced_with_the_pre_minted_name(self, get_events, monkeypatch):
        monkeypatch.setenv("EVENT_BUS_NAME", "bus")
        events = MagicMock()
        get_events.return_value = events
        event = _webhook_event("pipe-abc-feedfacefeedface")
        event["detail"]["envelope"] = {"schema": "trigger-output/1"}

        _process_record({"body": json.dumps(event)})

        (call,) = events.put_events.call_args_list
        entry = call[1]["Entries"][0]
        assert entry["DetailType"] == "TriggerRejected"
        detail = json.loads(entry["Detail"])
        assert detail == {
            "tenant_id": "tenant-xyz",
            "pipeline_id": "pipe-abc",
            "execution_name": "pipe-abc-feedfacefeedface",
            "reason": "envelope_invalid",
            "trigger_source": "media-lake.webhooks/WebhookReceived",
            # Name and owner let the notification bridge tell the owner of a refused
            # automated start (empty here: the env vars are unset in the test).
            "pipeline_name": "",
            "owner_id": "",
            "endpoint_id": "whk_abc",
            "delivery_id": "dlv_1",
        }

    @patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
    def test_on_eventsv2_the_same_detail_goes_to_the_v2_bus(self, monkeypatch):
        import shared_utilities.events as shared_events

        arn = "arn:aws:events:us-east-1:123456789012:event-busv2/bus/abcdefghijklmnopqrstuvwxy"
        monkeypatch.setenv("EVENT_BUS_NAME", "bus")
        monkeypatch.setenv("EVENT_BUS_ARN", arn)
        v2 = MagicMock()
        v2.put_events.return_value = {"Entries": [{"SuccessCode": "PUBLISHED"}]}
        monkeypatch.setattr(shared_events, "_events_v2_client", v2)
        event = _webhook_event("pipe-abc-feedfacefeedface")
        event["detail"]["envelope"] = {"schema": "trigger-output/1"}

        _process_record({"body": json.dumps(event)})

        kwargs = v2.put_events.call_args.kwargs
        assert kwargs["EventBusArn"] == arn
        (entry,) = kwargs["Entries"]
        assert entry["DetailType"] == "TriggerRejected"
        detail = json.loads(entry["Detail"])
        # Published as-is: the contract carries no platform envelope.
        assert "event_id" not in detail and detail["reason"] == "envelope_invalid"
        assert entry["SystemMetadata"]["EventGroupId"] == (
            "tenant-xyz:execution_name:pipe-abc-feedfacefeedface"
        )

    @patch("pipelines.workers.trigger.handler._get_events_client")
    def test_no_bus_no_publish(self, get_events, monkeypatch):
        monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
        event = _webhook_event("x")
        event["detail"]["envelope"] = {}
        _process_record({"body": json.dumps(event)})
        get_events.assert_not_called()


def test_trigger_role_may_publish_only_to_the_bus():
    from pipelines.infra.provisioner import PipelineProvisioner

    provisioner = PipelineProvisioner.__new__(PipelineProvisioner)
    provisioner._region, provisioner._account_id = "us-east-1", "123456789012"
    provisioner._resource_prefix, provisioner._environment = "ml2", "dev"
    provisioner._build_s3_data_statements = lambda _t: []
    policy = provisioner._build_trigger_role_policy(
        tenant_id="t",
        executions_table="e",
        pipelines_table="p",
        trigger_state_table="s",
        event_bus_name="ml2-dev-bus",
    )
    (stmt,) = [s for s in policy["Statement"] if s["Sid"] == "PublishTriggerOutcomes"]
    assert stmt["Action"] == ["events:PutEvents"]
    assert stmt["Resource"] == "arn:aws:events:us-east-1:123456789012:event-bus/ml2-dev-bus"


@patch("pipelines.workers.trigger.handler._get_events_client")
@patch("pipelines.workers.trigger.handler.PIPELINE_ID", "pipe-abc")
def test_trigger_rejected_conforms_to_its_contract(get_events, monkeypatch):
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    events_dir = Path(__file__).resolve().parents[3] / "contracts" / "events"
    registry = Registry().with_resources(
        (doc["$id"], Resource(contents=doc, specification=DRAFT202012))
        for doc in (json.loads(p.read_text()) for p in events_dir.glob("*.schema.json"))
    )
    validator = Draft202012Validator(
        json.loads((events_dir / "trigger-rejected.schema.json").read_text()), registry=registry
    )
    monkeypatch.setenv("EVENT_BUS_NAME", "bus")
    events = MagicMock()
    get_events.return_value = events
    event = _webhook_event("pipe-abc-feedfacefeedface")
    event["detail"]["envelope"] = {}
    _process_record({"body": json.dumps(event)})
    entry = events.put_events.call_args[1]["Entries"][0]
    validator.validate(
        {
            "source": entry["Source"],
            "detail-type": entry["DetailType"],
            "detail": json.loads(entry["Detail"]),
        }
    )
