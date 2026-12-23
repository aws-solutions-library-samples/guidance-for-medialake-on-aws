"""Every run the trigger worker starts carries ``pipeline_name`` and ``triggered_by``.

Each node's Parameters read ``$.context.pipeline_name`` and ``$.context.triggered_by``,
and a JSONPath to a missing key fails the state with ``States.Runtime``, so every start
must carry both. ``triggered_by`` is the user id of the person who started the run and
``""`` when no person did: an event, a schedule, a webhook or a parent pipeline names a
machine in ``origin.triggeredBy``, never a user.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from shared_utilities.trigger_envelope import OriginKind, build_envelope

PIPELINE_ID = "pipe-abc"
PIPELINE_NAME = "Proxy and thumbnails"
TENANT_ID = "tenant-xyz"


def _pipelines_event(detail: dict) -> dict:
    return {
        "source": "media-lake.pipelines",
        "detail-type": "PipelineTriggerRequested",
        "detail": {"tenant_id": TENANT_ID, "pipeline_id": PIPELINE_ID, **detail},
    }


def _start(event: dict) -> dict:
    """Run one record through ``_process_record`` and return the StartExecution input."""
    import pipelines.workers.trigger.handler as h

    sfn = MagicMock()
    sfn.list_executions.return_value = {"executions": []}
    sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
    with (
        patch.object(h, "_get_sfn_client", return_value=sfn),
        patch.object(h, "_get_s3_client", return_value=MagicMock()),
        patch.object(h, "STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123:stateMachine:t"),
        patch.object(h, "PIPELINE_ID", PIPELINE_ID),
        patch.object(h, "PIPELINE_NAME", PIPELINE_NAME),
        patch.object(h, "TENANT_ID", TENANT_ID),
        patch.object(h, "DATA_BUCKET", "runtime-data"),
        patch.object(h, "ENTRY_INSTANCE_IDS", ["n_00001"]),
        patch.object(h, "MAX_CONCURRENT_EXECUTIONS", 40),
        # Admission and the run-group gate read DynamoDB; neither is under test.
        patch.object(h, "_admit_start", return_value=True),
        patch.object(h, "_get_run_group_subject_status", return_value="pending"),
        patch.object(h, "_transition_run_group_subject"),
        patch.object(h, "_publish_trigger_rejected"),
        # A run a person starts has its starter written to the executions table before it
        # starts (the authorizer's record); that write is covered in test_trigger_run_starter.
        patch.object(h, "_record_run_starter"),
    ):
        h._process_record({"body": json.dumps(event), "messageId": "m-1"})
    sfn.start_execution.assert_called_once()
    return json.loads(sfn.start_execution.call_args.kwargs["input"])["context"]


def _manual() -> dict:
    return _pipelines_event(
        {
            "execution_name": "manual-1",
            "triggered_by": "user-ann",
            "envelope": build_envelope(
                origin=OriginKind.MANUAL, subject_asset_ids=["a-1"], triggered_by="user-ann"
            ),
        }
    )


def _run_group() -> dict:
    # The run-group route stamps the creator on the envelope only.
    return _pipelines_event(
        {
            "execution_name": "rg-1",
            "envelope": build_envelope(
                origin=OriginKind.RUN_GROUP, subject_asset_ids=["a-1"], triggered_by="user-bo"
            ),
        }
    )


def _agent() -> dict:
    return _pipelines_event(
        {
            "initiator_user_id": "user-cy",
            "envelope": build_envelope(
                origin=OriginKind.AGENT, subject_asset_ids=["a-1"], triggered_by="user-cy"
            ),
        }
    )


def _batch() -> dict:
    return _pipelines_event(
        {
            "envelope": build_envelope(
                origin=OriginKind.BATCH, subject_asset_ids=["a-1"], triggered_by="user-di"
            ),
        }
    )


def _rerun() -> dict:
    """A Re-run of a connector-started run: the rerunner started it, not the connector."""
    from pipelines.infra import trigger_enqueue

    original = {
        "source": "media-lake.connectors",
        "detail-type": "ObjectIngested",
        "detail": {
            "tenant_id": TENANT_ID,
            "envelope": build_envelope(
                origin=OriginKind.CONNECTOR,
                subject_asset_ids=["a-1"],
                triggered_by="media-lake.connectors/ObjectIngested",
            ),
        },
    }
    execution = SimpleNamespace(trigger_input_uri="s3://b/k", input_subjects=None)
    with patch.object(trigger_enqueue, "load_original_trigger_envelope", return_value=original):
        event, unresolved = trigger_enqueue.build_rerun_trigger_event(
            tenant_id=TENANT_ID,
            pipeline_id=PIPELINE_ID,
            execution=execution,
            directives={"execution_name": "rerun-1", "triggered_by": "user-ed"},
        )
    assert unresolved is False
    return event


def _schedule() -> dict:
    from pipelines.infra.provisioner import scheduled_trigger_message

    message = scheduled_trigger_message(pipeline_id=PIPELINE_ID, tenant_id=TENANT_ID)
    return {**message, "id": "fire-1", "time": "2026-12-21T03:00:00Z"}


def _connector_event() -> dict:
    return {
        "source": "media-lake.connectors",
        "detail-type": "ObjectIngested",
        "detail": {
            "tenant_id": TENANT_ID,
            "envelope": build_envelope(origin=OriginKind.CONNECTOR, subject_asset_ids=["a-1"]),
        },
    }


def _service_event() -> dict:
    """A domain event: the worker synthesizes its envelope, naming the event as starter."""
    return {
        "source": "media-lake.assets",
        "detail-type": "RepresentationRegistered",
        "detail": {
            "tenant_id": TENANT_ID,
            "asset_id": "01a0740b905d_205c7db8dc79",
            "representation_id": "rep-1",
            "purposes": ["proxy/viewing"],
        },
    }


def _webhook() -> dict:
    return _pipelines_event(
        {
            "envelope": build_envelope(
                origin=OriginKind.WEBHOOK, subject_asset_ids=["a-1"], triggered_by="whe-1"
            ),
        }
    )


def _sub_pipeline() -> dict:
    """The trigger event invoke-pipeline enqueues for a child run."""
    return _pipelines_event(
        {
            "execution_name": "child-1",
            "correlation_id": "corr-parent",
            "parent_execution_id": "parent-exec-1",
            "parent_node_run_id": "nr-1",
            "parent_pipeline_id": "pipe-parent",
            "initiated_by": "parent",
            "input": {},
            "envelope": build_envelope(
                origin=OriginKind.SPAWNED, subject_asset_ids=["a-1"], triggered_by="nr-1"
            ),
        }
    )


@pytest.mark.parametrize(
    ("make_event", "starter"),
    [
        (_manual, "user-ann"),
        (_run_group, "user-bo"),
        (_agent, "user-cy"),
        (_batch, "user-di"),
        (_rerun, "user-ed"),
        (_schedule, ""),
        (_connector_event, ""),
        (_service_event, ""),
        (_webhook, ""),
        (_sub_pipeline, ""),
    ],
    ids=[
        "manual",
        "run-group",
        "agent",
        "batch",
        "rerun",
        "schedule",
        "connector-event",
        "service-event",
        "webhook",
        "sub-pipeline",
    ],
)
def test_every_start_carries_the_pipeline_name_and_the_run_starter(make_event, starter):
    context = _start(make_event())

    assert context["pipeline_name"] == PIPELINE_NAME
    assert context["triggered_by"] == starter


def test_a_sub_pipeline_run_keeps_its_parent_lineage_beside_both_keys():
    context = _start(_sub_pipeline())

    assert context["parent_pipeline_id"] == "pipe-parent"
    assert context["parent_execution_id"] == "parent-exec-1"
    assert context["pipeline_name"] == PIPELINE_NAME
    assert context["triggered_by"] == ""


def _child_of(starter: str) -> dict:
    event = _sub_pipeline()
    event["detail"]["parent_run_starter"] = starter
    return event


@pytest.mark.parametrize(
    ("starter", "expected"),
    [("user-ann", "user-ann"), ("", "")],
    ids=["parent-started-by-a-user", "parent-started-by-an-event"],
)
def test_a_child_run_carries_its_parents_run_starter(starter, expected):
    context = _start(_child_of(starter))
    assert context["triggered_by"] == expected
    assert context["parent_execution_id"] == "parent-exec-1"


def test_a_grandchild_carries_the_same_run_starter():
    child = _start(_child_of("user-ann"))
    grandchild = _start(_child_of(child["triggered_by"]))
    assert grandchild["triggered_by"] == "user-ann"
