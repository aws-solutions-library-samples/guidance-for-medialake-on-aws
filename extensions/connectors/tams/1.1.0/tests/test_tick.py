"""``tick``: one asynchronous ``reconcile`` per watched source."""

from __future__ import annotations

import json

import pytest
from handler import answer

from tests._store import PK, SOURCE, watch

OTHER = "44444444-4444-4444-8444-444444444444"
REMOVED = "55555555-5555-4555-8555-555555555555"
FUNCTION = "arn:aws:lambda:us-east-1:123456789012:function:ml-connector-c-1"


class RecordingLambda:
    def __init__(self, fail_for: set[str] = frozenset()) -> None:
        self.calls: list[dict] = []
        self.fail_for = fail_for

    def invoke(self, **kwargs):
        payload = json.loads(kwargs["Payload"])
        if payload.get("sourceRef") in self.fail_for:
            raise RuntimeError("throttled")
        self.calls.append({**kwargs, "Payload": payload})
        return {"StatusCode": 202}


def _seed(table) -> None:
    watch(table, SOURCE)
    watch(table, OTHER)
    watch(table, REMOVED, status="removed")
    # Neighbours in the partition that are not watched sources.
    table.put_item(Item={"PK": PK, "SK": "INFO", "status": "active"})
    table.put_item(Item={"PK": PK, "SK": f"SOURCESTATE#{SOURCE}", "asset_id": "asset-1"})
    table.put_item(Item={"PK": "TENANT#t-1#CONNECTOR#c-2", "SK": "SOURCE#x", "status": "watching"})


def test_tick_invokes_reconcile_asynchronously_for_every_watched_source(table, make_worker):
    _seed(table)
    lam = RecordingLambda()
    worker = make_worker(None, lambda_client=lam, function_name=FUNCTION)

    result = answer(worker, {"action": "tick"})

    assert result == {"ok": True, "result": {"watched": 2, "invoked": 2, "failed": []}}
    assert sorted(call["Payload"]["sourceRef"] for call in lam.calls) == sorted([SOURCE, OTHER])
    for call in lam.calls:
        assert call["FunctionName"] == FUNCTION
        assert call["InvocationType"] == "Event"
        assert call["Payload"] == {
            "action": "reconcile",
            "sourceRef": call["Payload"]["sourceRef"],
            "origin": "tick",
        }


@pytest.mark.parametrize("given", [300, 0, True, "300"])
def test_the_reconcile_reads_its_interval_from_the_settings_not_the_tick(table, make_worker, given):
    _seed(table)
    lam = RecordingLambda()
    worker = make_worker(None, lambda_client=lam, function_name=FUNCTION)

    assert answer(worker, {"action": "tick", "intervalSeconds": given})["ok"] is True
    assert all("intervalSeconds" not in call["Payload"] for call in lam.calls)


def test_tick_needs_no_settings_and_no_store(table, make_worker):
    _seed(table)
    lam = RecordingLambda()
    worker = make_worker(None, config=None, lambda_client=lam, function_name=FUNCTION)

    assert answer(worker, {"action": "tick"})["ok"] is True
    assert len(lam.calls) == 2


def test_one_failed_invoke_never_stops_the_others(table, make_worker):
    _seed(table)
    lam = RecordingLambda(fail_for={SOURCE})
    worker = make_worker(None, lambda_client=lam, function_name=FUNCTION)

    result = answer(worker, {"action": "tick"})

    assert result["result"] == {"watched": 2, "invoked": 1, "failed": [SOURCE]}
    assert [call["Payload"]["sourceRef"] for call in lam.calls] == [OTHER]


def test_tick_pages_through_a_large_partition(table, make_worker):
    refs = [f"{i:08x}-1111-4111-8111-111111111111" for i in range(120)]
    for ref in refs:
        # Padding makes the partition span several query pages (1 MB each).
        table.put_item(
            Item={
                "PK": PK,
                "SK": f"SOURCE#{ref}",
                "source_ref": ref,
                "status": "watching",
                "label": "x" * 20000,
            }
        )
    lam = RecordingLambda()

    result = answer(
        make_worker(None, lambda_client=lam, function_name=FUNCTION), {"action": "tick"}
    )

    assert result["result"]["invoked"] == 120
