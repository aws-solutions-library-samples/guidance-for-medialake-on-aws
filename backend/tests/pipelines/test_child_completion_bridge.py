"""A spawned child's terminal state resumes its parent only when the parent waits.

invoke-pipeline "One per item, don't wait" starts children nobody waits for; the
trigger worker marks their context ``parent_awaits: false`` and the execution event
processor must not bridge their completion (the router would only buffer it).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from .test_execution_event_processor import _make_sqs_record

_H = "pipelines.workers.execution_event_processor.handler"


def _bridged(context_extra: dict) -> list:
    from pipelines.workers.execution_event_processor.handler import _process_record

    with (
        patch(f"{_H}.publish_event") as publish,
        patch(f"{_H}._get_pipeline_repository") as pipe_repo,
        patch(f"{_H}._get_execution_repository") as exec_repo,
    ):
        exec_repo.return_value = MagicMock()
        pipe_repo.return_value = MagicMock(get=MagicMock(return_value=None))
        _process_record(
            _make_sqs_record(
                sfn_status="SUCCEEDED",
                stop_date=1700000005000,
                context_extra={"parent_execution_id": "e-parent", **context_extra},
            )
        )
    return [
        c.args[0]
        for c in publish.call_args_list
        if getattr(c.args[0], "detail_type", "") == "NodeExternalJobCompleted"
    ]


@pytest.mark.parametrize("extra", [{}, {"parent_awaits": True}])
def test_a_waited_for_child_resumes_its_parent(extra) -> None:
    (event,) = _bridged(extra)
    assert event.job_id == "exec-001" and event.status == "completed"


def test_a_child_nobody_waits_for_is_not_bridged() -> None:
    assert _bridged({"parent_awaits": False}) == []
