"""Tests for the entity batch client (pipeline authors)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from medialake_node_core.entity_batch import (
    EntityBatchClient,
    EntityBatchFailed,
    EntityBatchIncomplete,
    EntityBatchRetryable,
    batch_id_for,
    plain_cause,
)
from medialake_node_core.errors import NodePermanentError, NodeTransientError

BASE = "https://entities.example/"
RUN = {"runId": "run-1", "contributions": [{"callId": "c1"}]}
_BATCH_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")


class Resp:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeService:
    """A scripted ``POST /v1/entities/batch``: ``script(request_index, op) -> result item``."""

    def __init__(self, script=None, *, status: int = 200) -> None:
        self.requests: list[dict[str, Any]] = []
        self.urls: list[str] = []
        self._script = script
        self._status = status
        self.created = 0

    def post(self, url: str, json: dict[str, Any]) -> Resp:
        self.urls.append(url)
        self.requests.append(json)
        if self._status != 200:
            return Resp({"error": {"code": "X", "message": "boom"}}, self._status)
        index = len(self.requests) - 1
        results = [self._item(index, op) for op in json["operations"]]
        return Resp({"data": {"batchId": json["batchId"], "results": results}})

    def _item(self, index: int, op: dict[str, Any]) -> dict[str, Any]:
        if self._script is not None:
            scripted = self._script(index, op)
            if scripted is not None:
                return {"ref": op["ref"], "type": op["type"], **scripted}
        result: dict[str, Any] = {}
        if op["type"] == "create":
            self.created += 1
            result = {"entityId": f"ent-{self.created}", "coreVersion": 1}
        elif op["type"] == "updateCore":
            result = {
                "entityId": op["payload"]["entityId"],
                "coreVersion": op["payload"]["expectedVersion"] + 1,
            }
        return {"ref": op["ref"], "type": op["type"], "status": "applied", "result": result}


def _client(service: FakeService, **kwargs: Any) -> EntityBatchClient:
    return EntityBatchClient(service, BASE, run=RUN, step="Materialize", **kwargs)


def _link(ref: str) -> dict[str, Any]:
    return {
        "ref": ref,
        "type": "addRelationship",
        "payload": {"entityId": "e-1", "relationshipType": "mentions", "targetEntityId": ref},
    }


def test_happy_path_posts_run_and_batch_id() -> None:
    service = FakeService()
    outcomes = _client(service).submit([_link("a"), _link("b")])
    assert [o.status for o in outcomes] == ["applied", "applied"]
    assert service.urls == ["https://entities.example/v1/entities/batch"]
    body = service.requests[0]
    assert body["run"] == RUN
    assert "step" not in body["run"]
    assert _BATCH_ID.match(body["batchId"])
    assert [op["idempotencyKey"] for op in body["operations"]] == [
        f"{body['batchId']}:a",
        f"{body['batchId']}:b",
    ]


def test_run_is_omitted_when_there_is_none() -> None:
    service = FakeService()
    EntityBatchClient(service, BASE, run=None).submit([_link("a")])
    assert "run" not in service.requests[0]


def test_chunks_at_100_with_deterministic_distinct_batch_ids() -> None:
    first, second = FakeService(), FakeService()
    ops = [_link(f"r{i}") for i in range(250)]
    _client(first).submit(ops)
    EntityBatchClient(second, BASE, run=RUN, step="Materialize").submit(
        [_link(f"r{i}") for i in range(250)]
    )
    assert [len(r["operations"]) for r in first.requests] == [100, 100, 50]
    ids = [r["batchId"] for r in first.requests]
    assert len(set(ids)) == 3
    assert ids == [r["batchId"] for r in second.requests]
    assert all(_BATCH_ID.match(i) for i in ids)


def test_batch_id_depends_on_run_step_phase_and_index() -> None:
    base = batch_id_for("run-1", "s", 0)
    assert base == batch_id_for("run-1", "s", 0)
    assert len({base, batch_id_for("run-2", "s", 0), batch_id_for("run-1", "t", 0)}) == 3
    assert batch_id_for("run-1", "s", 0, "root") != base
    assert batch_id_for("run-1", "s", 1) != base
    assert _BATCH_ID.match(batch_id_for("r" * 500, "s" * 500, 99, "p" * 500))


def test_resubmits_only_not_attempted_operations() -> None:
    def script(index: int, op: dict[str, Any]) -> dict[str, Any] | None:
        if index == 0 and op["ref"] in {"c", "d"}:
            return {"status": "notAttempted"}
        return None

    service = FakeService(script)
    outcomes = _client(service).submit([_link("a"), _link("b"), _link("c"), _link("d")])
    assert [o.status for o in outcomes] == ["applied"] * 4
    assert [[op["ref"] for op in r["operations"]] for r in service.requests] == [
        ["a", "b", "c", "d"],
        ["c", "d"],
    ]
    first, second = service.requests
    assert second["batchId"] != first["batchId"]
    # The key does not change with the resubmit, so a later re-run replays it.
    assert second["operations"][0]["idempotencyKey"] == f"{first['batchId']}:c"


def test_only_not_attempted_after_bounded_resubmits_fails_with_table() -> None:
    service = FakeService(lambda i, op: {"status": "notAttempted"} if op["ref"] == "b" else None)
    with pytest.raises(EntityBatchIncomplete) as caught:
        _client(service, max_attempts=3).submit([_link("a"), _link("b")])
    assert len(service.requests) == 3
    assert [len(r["operations"]) for r in service.requests] == [2, 1, 1]
    assert [row["status"] for row in caught.value.table] == ["applied", "notAttempted"]
    assert set(caught.value.table[1]) == {"ref", "operation", "entity", "status", "code", "cause"}
    assert "b | addRelationship" in str(caught.value)
    assert isinstance(caught.value, NodeTransientError)


def test_rejected_fails_with_plain_language_table_and_is_not_resubmitted() -> None:
    def script(index: int, op: dict[str, Any]) -> dict[str, Any] | None:
        if op["ref"] == "b":
            return {
                "status": "rejected",
                "error": {"code": "NOT_FOUND", "message": "no entity e-9"},
            }
        return None

    service = FakeService(script)
    with pytest.raises(EntityBatchFailed) as caught:
        _client(service).submit([_link("a"), _link("b")])
    assert len(service.requests) == 1
    row = caught.value.table[1]
    assert (row["ref"], row["operation"], row["status"], row["code"]) == (
        "b",
        "addRelationship",
        "rejected",
        "NOT_FOUND",
    )
    assert "does not exist" in row["cause"] and "no entity e-9" in row["cause"]
    assert isinstance(caught.value, NodePermanentError)


def test_rejected_wins_over_not_attempted() -> None:
    def script(index: int, op: dict[str, Any]) -> dict[str, Any] | None:
        if op["ref"] == "a":
            return {"status": "rejected", "error": {"code": "FORBIDDEN", "message": ""}}
        if op["ref"] == "b":
            return {"status": "notAttempted"}
        return None

    with pytest.raises(EntityBatchFailed):
        _client(FakeService(script), max_attempts=1).submit([_link("a"), _link("b")])


def test_replayed_counts_as_success() -> None:
    service = FakeService(lambda i, op: {"status": "replayed", "result": {}})
    outcomes = _client(service).submit([_link("a")])
    assert outcomes[0].status == "replayed" and outcomes[0].ok


def test_ref_across_chunks_is_replaced_with_the_created_id() -> None:
    ops = [{"ref": "root", "type": "create", "payload": {"entityTypeId": "t", "name": "n"}}]
    ops += [_link(f"pad{i}") for i in range(99)]
    ops.append(
        {
            "ref": "late",
            "type": "addRelationship",
            "payload": {
                "entityId": {"$ref": "root"},
                "relationshipType": "mentions",
                "targetEntityId": "x",
            },
        }
    )
    service = FakeService()
    outcomes = _client(service).submit(ops)
    assert outcomes[-1].entity == "ent-1"
    late = service.requests[1]["operations"][0]
    assert late["payload"]["entityId"] == "ent-1"


def test_ref_inside_one_request_is_left_for_the_service() -> None:
    ops = [
        {"ref": "root", "type": "create", "payload": {"entityTypeId": "t", "name": "n"}},
        {
            "ref": "l",
            "type": "addRelationship",
            "payload": {
                "entityId": {"$ref": "root"},
                "relationshipType": "m",
                "targetEntityId": "x",
            },
        },
    ]
    service = FakeService()
    _client(service).submit(ops)
    assert service.requests[0]["operations"][1]["payload"]["entityId"] == {"$ref": "root"}


def test_ref_to_a_rejected_create_is_dependency_failed_without_sending() -> None:
    first = FakeService(
        lambda i, op: (
            {"status": "rejected", "error": {"code": "VALIDATION_ERROR", "message": "bad"}}
            if op["type"] == "create"
            else None
        )
    )
    client = _client(first)
    with pytest.raises(EntityBatchFailed):
        client.submit([{"ref": "root", "type": "create", "payload": {"name": "n"}}], phase="root")
    with pytest.raises(EntityBatchFailed) as caught:
        client.submit(
            [
                {
                    "ref": "l",
                    "type": "addRelationship",
                    "payload": {"entityId": {"$ref": "root"}, "targetEntityId": "x"},
                }
            ],
            phase="edges",
        )
    assert len(first.requests) == 1  # nothing was sent for the dependant
    assert caught.value.table[0]["code"] == "DEPENDENCY_FAILED"
    assert caught.value.table[0]["entity"] == "$ref:root"


def test_expected_version_is_threaded_from_earlier_results() -> None:
    service = FakeService()
    client = _client(service)
    update = lambda ref, version: {  # noqa: E731
        "ref": ref,
        "type": "updateCore",
        "payload": {"entityId": "e-5", "expectedVersion": version, "name": ref},
    }
    client.submit([update("u1", 4)], phase="one")
    client.submit([update("u2", 4)], phase="two")  # stale value from the caller
    assert service.requests[0]["operations"][0]["payload"]["expectedVersion"] == 4
    assert service.requests[1]["operations"][0]["payload"]["expectedVersion"] == 5


def test_expected_version_for_a_ref_create_starts_at_one() -> None:
    ops = [
        {"ref": "root", "type": "create", "payload": {"name": "n"}},
        {
            "ref": "p",
            "type": "setPrimaryAsset",
            "payload": {"entityId": {"$ref": "root"}, "assetId": "a-1"},
        },
    ]
    service = FakeService()
    _client(service).submit(ops)
    assert service.requests[0]["operations"][1]["payload"]["expectedVersion"] == 1


def test_envelope_errors_map_to_node_error_classes() -> None:
    with pytest.raises(NodePermanentError) as permanent:
        _client(FakeService(status=400)).submit([_link("a")])
    assert "status 400" in str(permanent.value)
    with pytest.raises(NodeTransientError):
        _client(FakeService(status=503)).submit([_link("a")])


def test_bad_input_is_refused_before_any_request() -> None:
    service = FakeService()
    client = _client(service)
    with pytest.raises(ValueError, match="used twice"):
        client.submit([_link("a"), _link("a")])
    with pytest.raises(ValueError, match="unknown entity operation"):
        client.submit([{"ref": "z", "type": "merge", "payload": {}}])
    with pytest.raises(ValueError, match="non-empty"):
        client.submit([{"type": "create", "payload": {}}])
    assert service.requests == []


def test_short_response_is_transient() -> None:
    class Short(FakeService):
        def post(self, url: str, json: dict[str, Any]) -> Resp:
            return Resp({"data": {"results": []}})

    with pytest.raises(NodeTransientError):
        _client(Short()).submit([_link("a")])


def test_plain_cause_falls_back_for_unknown_codes() -> None:
    assert "rejected" in plain_cause("SOMETHING_NEW")
    assert plain_cause("VERSION_CONFLICT", "v3 vs v4").endswith("(v3 vs v4)")


def test_error_message_table_is_capped_but_the_exception_keeps_every_row() -> None:
    service = FakeService(
        lambda i, op: {"status": "rejected", "error": {"code": "FORBIDDEN", "message": ""}}
    )
    with pytest.raises(EntityBatchFailed) as caught:
        _client(service).submit([_link(f"r{i}") for i in range(80)])
    assert len(caught.value.table) == 80
    assert "... and 30 more" in str(caught.value)


def test_a_refused_submission_records_no_refs():
    """Validation runs over the whole list first, so a corrected resubmit is accepted."""
    service = FakeService()
    client = _client(service)
    bad = [
        {"ref": "a", "type": "create", "payload": {}},
        {"ref": "b", "type": "notAnOperation", "payload": {}},
    ]
    with pytest.raises(ValueError, match="unknown entity operation"):
        client.submit_collect(bad)
    assert service.requests == []
    # The same refs are accepted once the list is corrected.
    client.submit([{"ref": "a", "type": "create", "payload": {}}])
    assert len(service.requests) == 1


def test_the_version_required_rejection_has_a_plain_cause():
    assert "core version" in plain_cause("EXPECTED_VERSION_REQUIRED")


@pytest.mark.parametrize("code", ["INTERNAL_ERROR", "CONFLICT_RETRY"])
def test_service_failure_rejections_are_retryable(code: str) -> None:
    # A DynamoDB internal error or a transaction still in progress reaches the node as a
    # rejection the service did not apply; failing the run permanently lost 3 of 34 live
    # news runs to it. The step is retried, and the same keys replay what did apply.
    def script(index: int, op: dict[str, Any]) -> dict[str, Any] | None:
        if op["ref"] == "b":
            return {"status": "rejected", "error": {"code": code, "message": "boom"}}
        return None

    with pytest.raises(EntityBatchRetryable) as caught:
        _client(FakeService(script)).submit([_link("a"), _link("b")])
    assert isinstance(caught.value, NodeTransientError)
    assert not isinstance(caught.value, NodePermanentError)
    assert "b | addRelationship | e-1 | rejected | " + code in str(caught.value)
    assert [row["status"] for row in caught.value.table] == ["applied", "rejected"]


def test_an_input_rejection_beside_a_service_failure_stays_permanent() -> None:
    def script(index: int, op: dict[str, Any]) -> dict[str, Any] | None:
        codes = {"a": "INTERNAL_ERROR", "b": "VALIDATION_ERROR"}
        if op["ref"] in codes:
            return {"status": "rejected", "error": {"code": codes[op["ref"]], "message": ""}}
        return None

    with pytest.raises(EntityBatchFailed):
        _client(FakeService(script)).submit([_link("a"), _link("b")])


def test_a_retried_step_replays_what_applied_and_resends_the_rest() -> None:
    # The second client stands for the step retry: same run, same step, so the same keys.
    calls: list[str] = []

    def first(index: int, op: dict[str, Any]) -> dict[str, Any] | None:
        calls.append(op["idempotencyKey"])
        if op["ref"] == "b":
            return {"status": "rejected", "error": {"code": "INTERNAL_ERROR", "message": ""}}
        return None

    with pytest.raises(EntityBatchRetryable):
        _client(FakeService(first)).submit([_link("a"), _link("b")])
    retried: list[str] = []

    def second(index: int, op: dict[str, Any]) -> dict[str, Any] | None:
        retried.append(op["idempotencyKey"])
        return {"status": "replayed", "result": {}} if op["ref"] == "a" else None

    outcomes = _client(FakeService(second)).submit([_link("a"), _link("b")])
    assert retried == calls
    assert [o.status for o in outcomes] == ["replayed", "applied"]


def test_tolerated_outcomes_decide_nothing_but_stay_in_the_table() -> None:
    from medialake_node_core.entity_batch import OperationOutcome, raise_for_outcomes

    gone = OperationOutcome("r", "removeRelationship", "e-1", "rejected", "NOT_FOUND")
    flaky = OperationOutcome("l", "addRelationship", "e-1", "rejected", "INTERNAL_ERROR")
    ignore_gone = lambda o: o.code == "NOT_FOUND"  # noqa: E731
    raise_for_outcomes([gone], tolerated=ignore_gone)
    with pytest.raises(EntityBatchRetryable) as caught:
        raise_for_outcomes([gone, flaky], tolerated=ignore_gone)
    assert [row["code"] for row in caught.value.table] == ["NOT_FOUND", "INTERNAL_ERROR"]
    with pytest.raises(EntityBatchFailed):
        raise_for_outcomes([gone, flaky])
