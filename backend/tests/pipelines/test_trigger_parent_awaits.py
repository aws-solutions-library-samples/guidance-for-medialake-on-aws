"""The trigger worker carries invoke-pipeline's ``parent_awaits: false`` into the child."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from shared_utilities.trigger_envelope import OriginKind, build_envelope

_H = "pipelines.workers.trigger.handler"


def _child_context(**detail) -> dict:
    from pipelines.workers.trigger.handler import _process_record

    sfn = MagicMock()
    sfn.list_executions.return_value = {"executions": []}
    sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
    event = {
        "source": "media-lake.pipelines",
        "detail-type": "PipelineTriggerRequested",
        "detail": {
            "execution_name": "child-abc",
            "parent_execution_id": "e-parent",
            "parent_node_run_id": "nr-1",
            "parent_pipeline_id": "p-parent",
            "envelope": build_envelope(origin=OriginKind.SPAWNED, subject_asset_ids=["a-1"]),
            **detail,
        },
    }
    with (
        patch(f"{_H}._get_s3_client", return_value=MagicMock()),
        patch(f"{_H}._get_sfn_client", return_value=sfn),
        patch(f"{_H}.STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123:stateMachine:test"),
        patch(f"{_H}.PIPELINE_ID", "pipe-abc"),
        patch(f"{_H}.TENANT_ID", "tenant-xyz"),
        patch(f"{_H}.DATA_BUCKET", "runtime-data"),
        patch(f"{_H}.ENTRY_INSTANCE_IDS", ["n_00001"]),
        patch(f"{_H}.MAX_CONCURRENT_EXECUTIONS", 40),
    ):
        _process_record({"body": json.dumps(event), "messageId": "m-1"})
    return json.loads(sfn.start_execution.call_args.kwargs["input"])["context"]


def test_a_child_nobody_waits_for_says_so() -> None:
    context = _child_context(parent_awaits=False)
    assert context["parent_execution_id"] == "e-parent"
    assert context["parent_awaits"] is False


@pytest.mark.parametrize("detail", [{}, {"parent_awaits": True}])
def test_a_waited_for_child_carries_no_flag(detail) -> None:
    assert "parent_awaits" not in _child_context(**detail)


def test_a_child_with_no_named_root_is_directly_under_its_parent() -> None:
    assert _child_context()["root_execution_id"] == "e-parent"


def test_a_root_named_in_the_message_is_not_trusted() -> None:
    # The root comes from the parent's own row (test_node_context_start_paths.py); here the
    # conftest stub reads the parent as its own root, whatever the message says.
    assert _child_context(root_execution_id="e-root")["root_execution_id"] == "e-parent"
