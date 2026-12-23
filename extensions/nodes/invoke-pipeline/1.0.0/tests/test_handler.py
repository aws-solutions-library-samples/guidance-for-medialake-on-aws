"""invoke-pipeline 1.2.0: one child, one per item without waiting, one per item waiting for all."""

from __future__ import annotations

import json
import logging
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from medialake_node_core.errors import NodePermanentError, NodeTransientError
from node_middleware import NodeContext, NodeInput


class FakeSqs:
    def __init__(self, fail_batch: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self.fail_batch = fail_batch

    def get_queue_url(self, QueueName: str) -> dict[str, str]:  # noqa: N803
        return {"QueueUrl": f"https://sqs/{QueueName}"}

    def send_message(self, QueueUrl: str, MessageBody: str) -> None:  # noqa: N803
        self.sent.append(json.loads(MessageBody))

    def send_message_batch(self, QueueUrl: str, Entries: list[dict]) -> dict:  # noqa: N803
        if self.fail_batch:
            return {"Failed": [{"Id": Entries[0]["Id"]}]}
        self.sent.extend(json.loads(e["MessageBody"]) for e in Entries)
        return {"Successful": Entries}


class Calls:
    def __init__(self) -> None:
        self.order: list[str] = []
        self.jobs: list[dict[str, Any]] = []
        self.groups: list[dict[str, Any]] = []


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    sqs = FakeSqs()
    calls = Calls()
    monkeypatch.setattr(h, "_sqs_client", sqs)
    orig_send, orig_batch = sqs.send_message, sqs.send_message_batch

    def send(**kw):
        calls.order.append("send")
        return orig_send(**kw)

    def batch(**kw):
        calls.order.append("send")
        return orig_batch(**kw)

    sqs.send_message, sqs.send_message_batch = send, batch

    def submit(ctx, *, job_type, external_ref, timeout_s, metadata=None, **_):
        calls.order.append("register")
        calls.jobs.append({"job_id": external_ref, "metadata": metadata, "timeout": timeout_s})

    def group(ctx, **kwargs):
        calls.order.append("group")
        calls.groups.append(kwargs)
        return True

    monkeypatch.setattr(h, "submit_async_job", submit)
    monkeypatch.setattr(h, "register_async_job_group", group)
    return sqs, calls


def _ctx(chunk_index: int | None = None, **config: Any) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-parent",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="invoke-pipeline",
        instance_id="n_inv",
        version="1.2.0",
        node_run_id="nr-1",
        config={"target_pipeline_id": "p-child", "targetPipelineName": "Child", **config},
        logger=logging.getLogger("invoke-pipeline-test"),
    )
    ctx.chunk_index = chunk_index
    ctx.s3 = MagicMock()
    return ctx


def _run(ctx: NodeContext, data: dict | None = None):
    return h.handler.__wrapped__(ctx, NodeInput(data=data or {}))


ITEMS = [{"assetId": "a-1", "title": "one"}, {"assetId": "a-2", "title": "two"}, "plain"]


def test_single_registers_before_it_starts_the_child(env) -> None:
    sqs, calls = env
    out = _run(_ctx(input_mapping={"title": "meta.title"}), {"meta": {"title": "T"}})
    assert calls.order == ["register", "send"]
    (event,) = sqs.sent
    assert event["detail"]["execution_name"] == out.data["child_execution_id"]
    assert event["detail"]["input"] == {"title": "T"}
    assert "parent_awaits" not in event["detail"]
    assert out.data["collection_mode"] == "single"


def test_names_are_stable_per_attempt_and_differ_per_item_and_retry(env) -> None:
    a = h.child_execution_name(_ctx())
    assert a == h.child_execution_name(_ctx())  # a duplicate invocation dedupes
    retry = _ctx()
    retry.retry_attempt = 1
    assert h.child_execution_name(retry) != a
    assert h.child_execution_name(_ctx(), 0) != h.child_execution_name(_ctx(), 1)
    assert h.child_execution_name(_ctx(chunk_index=3)) != a  # a map item
    assert len(a) <= 80  # Step Functions execution name limit


def test_start_each_starts_one_child_per_item_and_waits_for_none(env) -> None:
    sqs, calls = env
    out = _run(_ctx(collection_mode="start_each", items=ITEMS, item_input_key="row"))
    assert calls.order == ["send"] and not calls.jobs and not calls.groups
    assert len(sqs.sent) == 3 and out.data["count"] == 3 and out.data["status"] == "started"
    first = sqs.sent[0]["detail"]
    assert first["parent_awaits"] is False
    assert first["input"]["row"] == ITEMS[0] and first["input"]["assetId"] == "a-1"
    assert "a-1" in json.dumps(first["envelope"])
    names = [e["detail"]["execution_name"] for e in sqs.sent]
    assert names == [c["child_execution_id"] for c in out.data["children"]]
    assert len(set(names)) == 3


def test_wait_all_registers_the_group_and_every_member_before_any_start(env) -> None:
    sqs, calls = env
    out = _run(
        _ctx(
            collection_mode="wait_all",
            items=ITEMS,
            failure_policy="wait_for_all",
            timeout_seconds=600,
        )
    )
    assert calls.order == ["group", "register", "register", "register", "send"]
    (group,) = calls.groups
    assert group["size"] == 3 and group["failure_policy"] == "wait_for_all"
    assert group["timeout_s"] == 600
    indexes = [j["metadata"]["group_index"] for j in calls.jobs]
    assert indexes == [0, 1, 2]
    assert {j["metadata"]["group_id"] for j in calls.jobs} == {group["group_id"]}
    assert [j["job_id"] for j in calls.jobs] == [e["detail"]["execution_name"] for e in sqs.sent]
    assert all("parent_awaits" not in e["detail"] for e in sqs.sent)
    assert out.data["status"] == "submitted"


def test_items_from_an_s3_list(env) -> None:
    sqs, _ = env
    ctx = _ctx(collection_mode="start_each", itemsUri="s3://b/executions/t-1/p/e-1/x.json")
    ctx.s3.get_run_json.return_value = {"items": [1, 2], "count": 2}
    _run(ctx)
    assert [e["detail"]["input"]["item"] for e in sqs.sent] == [1, 2]


def test_more_than_ten_children_go_in_batches(env) -> None:
    sqs, _ = env
    _run(_ctx(collection_mode="start_each", items=list(range(23))))
    assert len(sqs.sent) == 23


def test_a_failed_enqueue_is_retryable(env, monkeypatch) -> None:
    monkeypatch.setattr(h, "_sqs_client", FakeSqs(fail_batch=True))
    with pytest.raises(NodeTransientError):
        _run(_ctx(collection_mode="start_each", items=[1]))


@pytest.mark.parametrize(
    ("config", "match"),
    [
        ({"collection_mode": "weird"}, "collection_mode"),
        ({"collection_mode": "start_each", "items": []}, "empty"),
        ({"collection_mode": "start_each", "items": "{{nodes.x.output.items}}"}, "did not resolve"),
        (
            {"collection_mode": "start_each", "items": [1, 2, 3], "max_items": 2},
            "more than max_items",
        ),
        ({"collection_mode": "wait_all", "items": [1], "failure_policy": "x"}, "failure_policy"),
    ],
)
def test_bad_collection_configuration(env, config, match) -> None:
    with pytest.raises(NodePermanentError, match=match):
        _run(_ctx(**config))


def test_inside_map_items_each_item_gets_its_own_single_child(env) -> None:
    sqs, _ = env
    out = _run(
        _ctx(chunk_index=4, input_mapping={"item": "items.0"}),
        {"items": [{"assetId": "a-9"}], "chunk_index": 4},
    )
    assert sqs.sent[0]["detail"]["input"] == {"item": {"assetId": "a-9"}}
    assert out.data["child_execution_id"] == h.child_execution_name(_ctx(chunk_index=4))
    with pytest.raises(NodePermanentError, match="inside map-items"):
        _run(_ctx(chunk_index=4, collection_mode="start_each", items=[1]))


def test_the_child_message_names_its_parent_and_no_root(env) -> None:
    # The trigger worker reads the root from the parent's own row; a sender names none.
    sqs, _ = env
    ctx = _ctx()
    ctx.root_execution_id = "e-root"
    _run(ctx)
    detail = sqs.sent[0]["detail"]
    assert detail["parent_execution_id"] == "e-1"
    assert "root_execution_id" not in detail


@pytest.mark.parametrize("starter", ["user-ann", ""])
def test_the_child_carries_the_parents_run_starter(env, starter) -> None:
    sqs, _ = env
    ctx = _ctx()
    ctx.triggered_by = starter
    _run(ctx)
    (event,) = sqs.sent
    assert event["detail"]["parent_run_starter"] == starter
    assert event["detail"]["parent_execution_id"] == "e-1"  # the parent link is unchanged
