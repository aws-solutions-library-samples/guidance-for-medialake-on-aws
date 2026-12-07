"""fan-out-events (1.2.0): rendering, checking every item first, publishing honestly."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from handler import build_details, fan_out_group_id, publish, read_items, render
from handler import handler as handler_fn
from node_middleware import NodeContext, NodeInput, NodePermanentError, NodeTransientError
from shared_utilities.fan_out_events import FANOUT_DETAIL_TYPE, FANOUT_SOURCE


class Events:
    """put_events fake: fails the entries whose index is in ``fail`` for ``rounds`` calls."""

    def __init__(self, fail: set[int] | None = None, rounds: int = 1) -> None:
        self.fail = fail or set()
        self.rounds = rounds
        self.calls: list[list[dict[str, Any]]] = []

    def put_events(self, Entries):  # noqa: N803 — boto3's spelling
        self.calls.append(Entries)
        out = []
        for entry in Entries:
            index = json.loads(entry["Detail"])["fan_out_index"]
            failing = index in self.fail and self.rounds > 0
            out.append({"ErrorCode": "InternalFailure"} if failing else {"EventId": f"e{index}"})
        if any(
            index in self.fail
            for index in (json.loads(e["Detail"])["fan_out_index"] for e in Entries)
        ):
            self.rounds -= 1
        return {"Entries": out}


def _ctx(**config) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="fan-out-events",
        version="1.0.0",
        execution_id="exec-1",
        instance_id="n_fan",
        node_run_id="run-1",
        config={"topic": "speaker-clips", **config},
        logger=logging.getLogger("fan-out-test"),
    )


ITEMS = [{"asset_id": f"a-{i}", "speaker": f"S{i}", "start": i * 10} for i in range(23)]


@pytest.fixture
def events(monkeypatch):
    import handler as module

    fake = Events()
    monkeypatch.setattr(module, "_events_client", lambda: fake)
    monkeypatch.setattr(module, "_sleep", lambda s: None)
    monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-bus")
    return fake


def _run(ctx, data):
    return handler_fn.__wrapped__(ctx, NodeInput(data=data))


def test_one_event_per_item_in_batches_of_ten(events) -> None:
    out = _run(_ctx(itemsSourcePath="speakers"), {"speakers": ITEMS})
    assert [len(c) for c in events.calls] == [10, 10, 3]
    entry = events.calls[0][0]
    assert (entry["Source"], entry["DetailType"], entry["EventBusName"]) == (
        FANOUT_SOURCE,
        FANOUT_DETAIL_TYPE,
        "ml-dev-bus",
    )
    detail = json.loads(entry["Detail"])
    group = out.data["fan_out_group_id"]
    assert detail == {
        "item": ITEMS[0],
        "tenant_id": "t-1",
        "asset_id": "a-0",
        "topic": "speaker-clips",
        "fan_out_group_id": group,
        "fan_out_item_id": f"{group}:0",
        "fan_out_index": 0,
        "fan_out_total": 23,
        "execution_id": "exec-1",
        "created_by_run_id": "run-1",
        "pipeline_id": "p-1",
        "event_id": f"{group}:0",
        "correlation_id": "corr-1",
    }
    assert out.data["emitted"] == 23 and out.data["items_total"] == 23
    assert out.data["executions_path"] == f"/workflows/executions?fanOutGroupId={group}"


def test_template_and_entity_subject(events) -> None:
    _run(
        _ctx(
            subjectKind="entity",
            subjectId="{{item.person.id}}",
            detailTemplate={
                "name": "{{item.person.name}}",
                "label": "clip {{item.n}}",
                "n": "{{item.n}}",
            },
        ),
        [{"person": {"id": "ent-1", "name": "Ada"}, "n": 3}],
    )
    detail = json.loads(events.calls[0][0]["Detail"])
    assert detail["entity_id"] == "ent-1" and "asset_id" not in detail
    assert detail["item"] == {"name": "Ada", "label": "clip 3", "n": 3}


def test_a_template_cannot_set_start_directives(events) -> None:
    _run(
        _ctx(detailTemplate={"execution_name": "x", "state_machine_arn_override": "arn", "ok": 1}),
        [{"asset_id": "a"}],
    )
    detail = json.loads(events.calls[0][0]["Detail"])
    assert detail["item"] == {"ok": 1}
    assert "execution_name" not in detail and "state_machine_arn_override" not in detail


@pytest.mark.parametrize(
    ("config", "data", "match"),
    [
        ({}, [{"asset_id": "a"}, {"speaker": "no subject"}], "item 1 has no value"),
        ({"subjectId": "{{item.missing}}"}, [{"asset_id": "a"}], "item 0 has no value"),
        ({"subjectId": ""}, [{"asset_id": ""}], "names no asset"),
        ({"itemsSourcePath": "nope"}, {"speakers": []}, "no collection at 'nope'"),
        ({"itemsSourcePath": "speakers"}, {"speakers": {"a": 1}}, "not a list"),
        ({"maxItems": 2}, [{"asset_id": "a"}] * 3, "more than maxItems"),
        ({"topic": "Bad Topic"}, [{"asset_id": "a"}], "topic must be"),
        (
            {"detailTemplate": {"blob": "{{item.blob}}"}},
            [{"asset_id": "a", "blob": "x" * 70000}],
            "over 65536",
        ),
    ],
)
def test_nothing_is_published_when_any_item_is_bad(events, config, data, match) -> None:
    with pytest.raises(NodePermanentError, match=match):
        _run(_ctx(**config), data)
    assert events.calls == []


def test_an_empty_list_publishes_nothing_and_says_so(events) -> None:
    out = _run(_ctx(), [])
    assert out.data["items_total"] == 0 and out.data["emitted"] == 0
    assert events.calls == []


def test_failed_entries_are_retried(events) -> None:
    events.fail, events.rounds = {4, 7}, 1
    out = _run(_ctx(), ITEMS[:10])
    assert out.data["emitted"] == 10
    assert [len(c) for c in events.calls] == [10, 2]


def test_a_partial_publish_fails_with_the_counts(events) -> None:
    events.fail, events.rounds = {4}, 99
    with pytest.raises(
        NodeTransientError, match=r"published 9 of 10 items; 1 failed \(indexes \[4\]\)"
    ):
        _run(_ctx(), ITEMS[:10])


def test_group_id_is_stable_across_step_retries() -> None:
    a = _ctx()
    b = _ctx()
    b.retry_attempt = 2
    b.node_run_id = "run-2"
    assert fan_out_group_id(a) == fan_out_group_id(b)
    c = _ctx()
    c.redrive_epoch = 1
    assert fan_out_group_id(c) != fan_out_group_id(a)


def test_render_keeps_types_and_whole_item() -> None:
    item = {"a": {"b": [1, 2]}, "s": "x"}
    assert render("{{item}}", item) == item
    assert render("{{item.a.b[-1]}}", item) == 2
    assert render("{{ item.a }}", item) == {"b": [1, 2]}
    assert render("k-{{item.a.b}}", item) == "k-[1, 2]"
    with pytest.raises(KeyError):
        render("{{item.zzz}}", item)


def test_read_items_root_list() -> None:
    assert read_items([1, 2], "") == [1, 2]


def test_publish_counts_a_raising_batch_as_failed() -> None:
    class Boom:
        def put_events(self, Entries):  # noqa: N803
            raise RuntimeError("down")

    import handler as module

    module._sleep = lambda s: None
    details = build_details(_ctx(), {"topic": "t"}, [{"asset_id": "a"}])
    assert publish(Boom(), "bus", details) == (0, [0])


class _S3:
    PREFIX = "s3://bucket/executions/t-1/p-1/exec-1/"

    def __init__(self, objects):
        self.objects = objects

    def get_run_json(self, uri, *, max_bytes):
        if not uri.startswith(self.PREFIX):
            raise ValueError("outside this run")
        return self.objects[uri]


def test_items_from_an_s3_uri(events) -> None:
    ctx = _ctx(itemsUri=_S3.PREFIX + "nodes/n_http/artifacts/items.json")
    ctx.s3 = _S3(
        {_S3.PREFIX + "nodes/n_http/artifacts/items.json": {"items": ITEMS[:3], "count": 3}}
    )
    out = _run(ctx, {})
    assert out.data["items_total"] == 3 and len(events.calls[0]) == 3


def test_an_items_uri_outside_the_run_is_refused(events) -> None:
    ctx = _ctx(itemsUri="s3://bucket/executions/other/x.json")
    ctx.s3 = _S3({})
    with pytest.raises(NodePermanentError, match="outside this run"):
        _run(ctx, {})
    assert events.calls == []


def test_max_items_still_applies_to_an_s3_list(events) -> None:
    uri = _S3.PREFIX + "big.json"
    ctx = _ctx(itemsUri=uri, maxItems=2)
    ctx.s3 = _S3({uri: ITEMS[:3]})
    with pytest.raises(NodePermanentError, match="more than maxItems"):
        _run(ctx, {})


V2_ARN = "arn:aws:events:us-east-1:1:event-busv2/ml-dev-events/abcdefghijklmnopqrstuvwxy"


class _EventsV2:
    def __init__(self, codes=None):
        self.calls: list[dict] = []
        self.codes = codes or {}

    def put_events(self, EventBusArn, Entries):  # noqa: N803
        self.calls.append({"arn": EventBusArn, "entries": Entries})
        return {
            "Entries": [
                {"ErrorCode": self.codes.get(i)} if i in self.codes else {"EventId": f"e{i}"}
                for i in range(len(Entries))
            ]
        }


def test_on_eventsv2_items_go_to_the_v2_bus_grouped_and_deduplicated(monkeypatch) -> None:
    import handler as module

    fake = _EventsV2()
    monkeypatch.setattr(module, "_events_v2_client", lambda: fake)
    monkeypatch.setattr(module, "_events_client", lambda: pytest.fail("classic client used"))
    monkeypatch.setattr(module, "_sleep", lambda s: None)
    monkeypatch.setenv("EVENT_BUS_ARN", V2_ARN)
    monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
    out = _run(_ctx(), ITEMS)
    assert out.data["emitted"] == len(ITEMS)
    (call,) = fake.calls  # one call: V2 takes 100 entries
    assert call["arn"] == V2_ARN
    meta = [e["SystemMetadata"] for e in call["entries"]]
    assert len({m["EventGroupId"] for m in meta}) == 1  # one fan-out, one group
    assert len({m["DeduplicationId"] for m in meta}) == len(ITEMS)  # one per item
    assert all("EventBusName" not in e for e in call["entries"])


def test_on_eventsv2_deduplicated_is_success_and_rejection_is_retried(monkeypatch) -> None:
    import handler as module

    monkeypatch.setattr(module, "_sleep", lambda s: None)
    details = build_details(_ctx(), {"topic": "t"}, [{"asset_id": "a"}, {"asset_id": "b"}])
    assert module.publish_v2(_EventsV2({0: "DEDUPLICATED"}), V2_ARN, details) == (2, [])
    # A rejected entry is retried alone, and counts once it is accepted.
    flaky = _EventsV2({1: "ThrottlingException"})
    assert module.publish_v2(flaky, V2_ARN, details) == (2, [])
    assert [len(c["entries"]) for c in flaky.calls] == [2, 1]
