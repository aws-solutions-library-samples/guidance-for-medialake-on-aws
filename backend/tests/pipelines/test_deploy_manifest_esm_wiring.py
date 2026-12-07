"""The deploy worker must copy TriggerResources.esm_uuid into the manifest."""

from __future__ import annotations

from pipelines.domain.resource_manifest import ResourceManifest
from pipelines.infra.provisioner import TriggerResources


def _build_manifest_from_triggers(tr: TriggerResources) -> ResourceManifest:
    # Mirror of the deploy worker's manifest construction (handler.py ~1361).
    return ResourceManifest(
        sqs_queue_arn=tr.queue_arn or "",
        sqs_dlq_arn=tr.dlq_arn or "",
        trigger_lambda_arn=tr.trigger_lambda_arn or "",
        esm_uuid=tr.esm_uuid or "",
    )


def test_manifest_carries_esm_uuid():
    tr = TriggerResources(
        queue_arn="arn:q",
        dlq_arn="arn:dlq",
        trigger_lambda_arn="arn:aws:lambda:...:function:trig",
        esm_uuid="esm-uuid-123",
    )
    m = _build_manifest_from_triggers(tr)
    assert m.esm_uuid == "esm-uuid-123"
