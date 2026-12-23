"""Trigger worker: a review event from this pipeline's own review never starts it (Q28)."""

from __future__ import annotations

from unittest.mock import patch

import boto3
from moto import mock_aws

from pipelines.workers.trigger import handler as h

from .test_trigger_worker import (
    DATA_BUCKET,
    ENTRY_INSTANCE_IDS,
    MAX_CONCURRENT,
    PIPELINE_ID,
    REGION,
    SFN_NAME,
    TENANT_ID,
    _create_data_bucket,
    _create_state_machine,
    _make_sqs_record,
)

ASSET = "a-123"


def _review_event(origin_pipeline: str, source: str = "media-lake.reviews") -> dict:
    # Fixture shaped like the W1-R events: snake-case keys, subject on the asset.
    return {
        "source": source,
        "detail-type": "ReviewCreated",
        "detail": {
            "tenant_id": TENANT_ID,
            "review_id": "rev-1",
            "pipeline_id": origin_pipeline,
            "workflow_execution_id": "exec-1",
            "asset_id": ASSET,
            "ref": {"kind": "asset", "assetId": ASSET},
        },
    }


def _run(event: dict):
    sfn = boto3.client("stepfunctions", region_name=REGION)
    arn = _create_state_machine(sfn, SFN_NAME)
    _create_data_bucket()
    with (
        patch.object(h, "_get_sfn_client", return_value=sfn),
        patch.object(h, "_get_s3_client", return_value=boto3.client("s3", region_name=REGION)),
        patch.object(h, "STATE_MACHINE_ARN", arn),
        patch.object(h, "PIPELINE_ID", PIPELINE_ID),
        patch.object(h, "TENANT_ID", TENANT_ID),
        patch.object(h, "DATA_BUCKET", DATA_BUCKET),
        patch.object(h, "ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
        patch.object(h, "MAX_CONCURRENT_EXECUTIONS", MAX_CONCURRENT),
        patch.object(h, "_publish_trigger_rejected") as rejected,
        patch.object(h.metrics, "add_metric") as metric,
        patch.dict("os.environ", {"AWS_DEFAULT_REGION": REGION}),
    ):
        h._process_record(_make_sqs_record(event))
    return sfn.list_executions(stateMachineArn=arn)["executions"], rejected, metric


def _names(metric) -> list[str]:
    return [c.kwargs.get("name") for c in metric.call_args_list]


@mock_aws
def test_own_review_is_dropped_acked_and_counted():
    started, rejected, metric = _run(_review_event(PIPELINE_ID))
    assert started == []
    assert "TriggerSelfReviewDropped" in _names(metric)
    assert rejected.call_args.args[1] == "self_review"


@mock_aws
def test_another_pipelines_review_starts_a_run():
    started, rejected, metric = _run(_review_event("pipe-other"))
    assert len(started) == 1
    assert "TriggerSelfReviewDropped" not in _names(metric)


@mock_aws
def test_the_drop_is_scoped_to_the_reviews_source():
    # A non-review event that happens to carry this pipeline's id is not a self-review.
    started, _, metric = _run(_review_event(PIPELINE_ID, source="media-lake.assets"))
    assert "TriggerSelfReviewDropped" not in _names(metric)
    assert len(started) == 1
