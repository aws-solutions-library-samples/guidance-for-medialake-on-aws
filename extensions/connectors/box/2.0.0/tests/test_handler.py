"""The worker's dispatch table: every declared action has a handler, and nothing else runs."""

from __future__ import annotations

import handler
import pytest
from errors import WorkerError


def test_every_action_has_a_handler_method():
    for action in handler.ACTIONS:
        assert callable(getattr(handler.Worker, f"_do_{action}")), action


def test_an_unknown_action_is_refused(make_worker):
    with pytest.raises(WorkerError) as err:
        make_worker().dispatch({"action": "drop_table"})
    assert err.value.status == 400 and err.value.code == "UNKNOWN_ACTION"


def test_the_picker_actions_reach_the_catalog(make_worker, box):
    box.add_folder("10", "Marketing")
    worker = make_worker()
    listed = worker.dispatch({"action": "list_available_sources"})
    assert [i["sourceRef"] for i in listed["items"]] == ["0", "10"]
    assert worker.dispatch({"action": "check_watchable", "sourceRef": "10"})["watchable"] is True


def test_the_answer_wraps_a_refusal_as_an_error(make_worker):
    answer = handler._answer(make_worker(), {"action": "nope"})
    assert answer["ok"] is False and answer["error"]["code"] == "UNKNOWN_ACTION"
    assert handler._answer(make_worker(), "x")["ok"] is False


def test_a_failed_action_logs_its_action_and_the_refusals_code_never_the_message():
    from botocore.exceptions import ClientError
    from handler import _failure_facts

    denied = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "arn:aws:dynamodb:secret-ish"}},
        "BatchWriteItem",
    )
    facts = _failure_facts({"action": "cleanup"}, denied)
    assert facts == {
        "action": "cleanup",
        "error_type": "ClientError",
        "error_code": "AccessDeniedException",
        "operation": "BatchWriteItem",
    }
    assert "secret-ish" not in str(facts)
    assert _failure_facts("not-a-dict", ValueError("x")) == {
        "action": "",
        "error_type": "ValueError",
    }
