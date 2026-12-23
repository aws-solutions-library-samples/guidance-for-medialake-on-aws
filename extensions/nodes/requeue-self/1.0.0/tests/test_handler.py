"""requeue-self 1.0.0: re-start this pipeline once per item, from scheduled runs only.

SQS is a fake that records every batch; the trigger queue name comes from the
environment the deploy worker injects.
"""

from __future__ import annotations

import json
import logging
import pathlib
from typing import Any

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput, NodePermanentError, NodeTransientError

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")
QUEUE = "ml-dev-pipe-live-hour-interviews-1a2b3c4d-trigger"


class FakeSqs:
    class exceptions:  # noqa: N801 — mirrors boto3's client.exceptions
        class QueueDoesNotExist(Exception):  # noqa: N818
            pass

    def __init__(self, *, fail: bool = False, missing: bool = False) -> None:
        self.batches: list[list[dict[str, Any]]] = []
        self.looked_up: list[str] = []
        self.fail, self.missing = fail, missing

    def get_queue_url(self, QueueName: str) -> dict[str, str]:  # noqa: N803
        self.looked_up.append(QueueName)
        if self.missing:
            raise self.exceptions.QueueDoesNotExist(QueueName)
        return {"QueueUrl": f"https://sqs/{QueueName}"}

    def send_message_batch(self, QueueUrl: str, Entries: list[dict]) -> dict:  # noqa: N803
        if self.fail:
            return {"Failed": [{"Id": Entries[0]["Id"], "Code": "InternalError"}]}
        self.batches.append([json.loads(e["MessageBody"]) for e in Entries])
        return {"Successful": Entries}


@pytest.fixture()
def sqs(monkeypatch):
    fake = FakeSqs()
    monkeypatch.setattr(h, "_sqs_client", fake)
    monkeypatch.setenv(h.QUEUE_ENV, QUEUE)
    return fake


def _ctx(*, retry_attempt: int = 0, **config: Any) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="pipe-live",
        execution_id="exec-sweep-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="requeue-self",
        instance_id="n_requeue",
        version="1.0.0",
        config={"requireOrigin": "schedule", "runOrigin": "schedule", "items": [], **config},
        logger=logging.getLogger("requeue-self-test"),
    )
    ctx.node_run_id = "nr-1"
    ctx.retry_attempt = retry_attempt
    return ctx


def _run(ctx: NodeContext):
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert_output_matches_manifest(out.data, MANIFEST, handle="result")
    return out


def _hours(n: int) -> list[dict[str, Any]]:
    return [{"assetId": f"hour-{i:02d}", "reason": "stale"} for i in range(n)]


def test_starts_this_pipeline_once_per_item_as_spawned(sqs):
    out = _run(_ctx(items=_hours(12)))
    assert out.data["started"] == 12
    assert sqs.looked_up == [QUEUE]
    sent = [m for batch in sqs.batches for m in batch]
    assert [len(b) for b in sqs.batches] == [10, 2]
    detail = sent[0]["detail"]
    assert sent[0]["detail-type"] == "PipelineTriggerRequested"
    assert detail["pipeline_id"] == "pipe-live"  # always ctx.pipeline_id
    assert detail["parent_awaits"] is False
    assert detail["parent_execution_id"] == "exec-sweep-1"
    # The trigger worker reads the root from the parent's own row; a sender names none.
    assert "root_execution_id" not in detail
    assert detail["envelope"]["origin"]["kind"] == "spawned"
    assert [s["assetId"] for s in detail["envelope"]["subjects"]] == ["hour-00"]
    assert detail["input"] == {"assetId": "hour-00", "reason": "stale"}
    names = [m["detail"]["execution_name"] for m in sent]
    assert names == out.data["execution_names"] and len(set(names)) == 12


def test_names_are_stable_per_attempt_and_change_on_retry(sqs):
    a = _run(_ctx(items=_hours(2))).data["execution_names"]
    b = _run(_ctx(items=_hours(2))).data["execution_names"]
    c = _run(_ctx(items=_hours(2), retry_attempt=1)).data["execution_names"]
    assert a == b
    assert set(a).isdisjoint(c)


def test_string_items_are_asset_ids(sqs):
    _run(_ctx(items=json.dumps(["hour-a", "hour-b"])))
    sent = sqs.batches[0]
    assert [m["detail"]["input"] for m in sent] == [{"assetId": "hour-a"}, {"assetId": "hour-b"}]


def test_empty_list_starts_nothing(sqs):
    out = _run(_ctx(items=[]))
    assert out.data == {"started": 0, "execution_names": []}
    assert sqs.batches == [] and sqs.looked_up == []


@pytest.mark.parametrize("origin", ["spawned", "service-event", "manual", ""])
def test_refuses_unless_the_run_is_scheduled(sqs, origin):
    with pytest.raises(NodePermanentError):
        h.handler.__wrapped__(_ctx(runOrigin=origin, items=_hours(1)), NodeInput(data={}))
    assert sqs.batches == []


def test_more_than_max_items_is_permanent(sqs):
    with pytest.raises(NodePermanentError):
        h.handler.__wrapped__(_ctx(items=_hours(3), max_items=2), NodeInput(data={}))
    with pytest.raises(NodePermanentError):
        h.handler.__wrapped__(_ctx(items=_hours(501), max_items=900), NodeInput(data={}))


def test_item_without_asset_id_is_permanent(sqs):
    with pytest.raises(NodePermanentError):
        h.handler.__wrapped__(_ctx(items=[{"reason": "stale"}]), NodeInput(data={}))


def test_failed_batch_entry_is_transient(monkeypatch):
    monkeypatch.setattr(h, "_sqs_client", FakeSqs(fail=True))
    monkeypatch.setenv(h.QUEUE_ENV, QUEUE)
    with pytest.raises(NodeTransientError):
        h.handler.__wrapped__(_ctx(items=_hours(1)), NodeInput(data={}))


def test_missing_queue_or_env_is_permanent(monkeypatch):
    monkeypatch.setattr(h, "_sqs_client", FakeSqs(missing=True))
    monkeypatch.setenv(h.QUEUE_ENV, QUEUE)
    with pytest.raises(NodePermanentError):
        h.handler.__wrapped__(_ctx(items=_hours(1)), NodeInput(data={}))
    monkeypatch.delenv(h.QUEUE_ENV)
    with pytest.raises(NodePermanentError):
        h.handler.__wrapped__(_ctx(items=_hours(1)), NodeInput(data={}))


def test_a_requeued_run_carries_the_run_starter(sqs):
    ctx = _ctx(items=_hours(1))
    ctx.triggered_by = "user-ann"
    _run(ctx)
    detail = sqs.batches[0][0]["detail"]
    assert detail["parent_run_starter"] == "user-ann"


def test_a_child_run_does_not_pass_a_root_on(sqs):
    # Even a run that has a root sends none: the trigger worker derives it.
    ctx = _ctx(items=_hours(1))
    ctx.root_execution_id = "root-1"
    _run(ctx)
    detail = [m for batch in sqs.batches for m in batch][0]["detail"]
    assert "root_execution_id" not in detail
    assert detail["parent_execution_id"] == "exec-sweep-1"
