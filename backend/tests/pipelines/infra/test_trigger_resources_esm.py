"""Tests that ``create_trigger_resources`` captures the ESM UUID.

Part of closing the pipeline-trigger teardown gap: the SQS→Lambda event
source mapping created at runtime returns a UUID that must be captured onto
``TriggerResources.esm_uuid`` so later teardown can deregister it.
"""

from __future__ import annotations

from domain.models import TriggerConfig
from infra.provisioner import PipelineProvisioner, TriggerResources


def test_trigger_resources_defaults_esm_uuid_empty() -> None:
    """A freshly-constructed TriggerResources has an empty esm_uuid."""
    assert TriggerResources().esm_uuid == ""


def test_create_trigger_resources_captures_esm_uuid(monkeypatch) -> None:
    """The ESM UUID returned by _create_event_source_mapping is captured.

    All boto-touching internal helpers are stubbed so this exercises only the
    wiring inside ``create_trigger_resources``.
    """
    provisioner = PipelineProvisioner(
        region="us-east-1",
        account_id="123456789012",
        resource_prefix="mlake",
        environment="test",
        # Pass dummy clients so __init__ never calls boto3.client().
        sfn_client=object(),
        lambda_client=object(),
        iam_client=object(),
        sqs_client=object(),
        events_client=object(),
        s3_client=object(),
    )

    # Stub SQS queue creation: returns (queue_url, queue_arn).
    def fake_create_sqs_queue(name, redrive_policy=None, discovery_tags=None):
        return (f"https://sqs/{name}", f"arn:aws:sqs:us-east-1:123456789012:{name}")

    monkeypatch.setattr(provisioner, "_create_sqs_queue", fake_create_sqs_queue)

    # Stub trigger Lambda creation: returns the function ARN.
    monkeypatch.setattr(
        provisioner,
        "_create_trigger_lambda",
        lambda **kwargs: "arn:aws:lambda:us-east-1:123456789012:function:trigger-fn",
    )

    # Stub the ESM creation to return a known UUID.
    monkeypatch.setattr(
        provisioner,
        "_create_event_source_mapping",
        lambda **kwargs: "esm-uuid-123",
    )

    # Stub EventBridge rule creation and the queue resource policy.
    monkeypatch.setattr(
        provisioner,
        "_create_eventbridge_rule",
        lambda **kwargs: "arn:aws:events:us-east-1:123456789012:rule/r",
    )
    monkeypatch.setattr(
        provisioner,
        "_allow_eventbridge_to_queue",
        lambda *args, **kwargs: None,
    )

    triggers = [TriggerConfig(trigger_type="eventbridge", event_pattern={"source": ["x"]})]

    result = provisioner.create_trigger_resources(
        pipeline_id="pipe-1",
        triggers=triggers,
        event_bus_name="bus",
        sfn_arn="arn:aws:states:us-east-1:123456789012:stateMachine:sm",
        trigger_lambda_code_bucket="bucket",
        trigger_lambda_code_key="key.zip",
        trigger_lambda_role_arn="arn:aws:iam::123456789012:role/trigger",
    )

    assert result.esm_uuid == "esm-uuid-123"
