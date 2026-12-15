"""Agents run-archiver worker — a terminal run's three idempotent cold steps.

The worker archives a terminal run when its hot row expires: write the tombstone, MERGE
the run into the Iceberg cold table, delete ``agent-runs/{tenant}/{run}/`` from the run
store. All three are idempotent, so a redelivered SQS batch repeats them
harmlessly. A tenant with an ``ERASED#`` marker is skipped so a run that arrives
after erasure is dropped, not re-created.

What matters here: the three steps run in order (tombstone before delete, so a
crash mid-way never deletes content that was not archived), repeating them is a
no-op, and an erased tenant is skipped before anything is written.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_WORKER = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers" / "run_archiver"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"agents_run_archiver_{name}", _WORKER / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def logic():
    module = _load("logic")
    try:
        yield module
    finally:
        sys.modules.pop("agents_run_archiver_logic", None)


def _run_remove(*, tenant_id="t-1", run_id="run-1", status="completed"):
    """A TTL REMOVE of a terminal run row (SK=META), as the dispatcher forwards it."""
    return {
        "eventName": "REMOVE",
        "userIdentity": {"principalId": "dynamodb.amazonaws.com"},
        "dynamodb": {
            "SequenceNumber": "seq-1",
            "Keys": {
                "PK": {"S": f"TENANT#{tenant_id}#RUN#{run_id}"},
                "SK": {"S": "META"},
            },
            "OldImage": {
                "record_type": {"S": "fabric_run"},
                "tenant_id": {"S": tenant_id},
                "run_id": {"S": run_id},
                "status": {"S": status},
                "ended_at": {"S": "2026-10-25T00:00:00Z"},
                "agent_id": {"S": "a-1"},
            },
        },
    }


class FakeRunRepo:
    def __init__(self):
        self.tombstones: list[tuple] = []

    def put_tombstone_for(self, tenant_id: str, run_id: str, **kw) -> None:
        self.tombstones.append((tenant_id, run_id))


class FakeStore:
    def __init__(self):
        self.deleted_prefixes: list[str] = []

    def delete_prefix(self, tenant_id: str, run_id: str) -> int:
        self.deleted_prefixes.append(f"agent-runs/{tenant_id}/{run_id}/")
        return 1


class TestExtract:
    def test_a_run_remove_yields_its_archive_record(self, logic) -> None:
        record = logic.run_record_from_stream(_run_remove())
        assert record["tenant_id"] == "t-1"
        assert record["run_id"] == "run-1"
        assert record["status"] == "completed"

    def test_a_non_run_remove_is_skipped(self, logic) -> None:
        cost = _run_remove()
        cost["dynamodb"]["Keys"]["SK"] = {"S": "COSTFACT#f-1"}
        cost["dynamodb"]["OldImage"]["record_type"] = {"S": "fabric_cost_fact"}
        assert logic.run_record_from_stream(cost) is None

    def test_a_tombstone_remove_is_not_re_archived(self, logic) -> None:
        tomb = _run_remove()
        tomb["dynamodb"]["Keys"]["SK"] = {"S": "TOMBSTONE"}
        assert logic.run_record_from_stream(tomb) is None


class TestArchiveSteps:
    """A run's TTL expiry writes its tombstone and deletes its run-store prefix.

    No Iceberg MERGE: the run already reached the
    invocation cold export as it ran, so that export is the one cold copy.
    """

    def test_tombstone_then_delete_idempotent(self, logic) -> None:
        runs = FakeRunRepo()
        store = FakeStore()
        record = logic.run_record_from_stream(_run_remove())

        first = logic.archive_run(record, erased=lambda t: False, runs=runs, run_store=store)
        assert first.archived is True
        assert runs.tombstones == [("t-1", "run-1")]
        assert store.deleted_prefixes == ["agent-runs/t-1/run-1/"]

        second = logic.archive_run(record, erased=lambda t: False, runs=runs, run_store=store)
        assert second.archived is True

    def test_skips_erased_tenant(self, logic) -> None:
        """A run for an erased tenant is dropped before anything is written."""
        runs = FakeRunRepo()
        store = FakeStore()
        record = logic.run_record_from_stream(_run_remove())

        outcome = logic.archive_run(record, erased=lambda t: t == "t-1", runs=runs, run_store=store)
        assert outcome.archived is False
        assert outcome.skipped_erased is True
        assert runs.tombstones == []
        assert store.deleted_prefixes == []

    def test_the_archiver_writes_no_cold_table(self, logic) -> None:
        import inspect

        source = inspect.getsource(logic)
        assert "merge(" not in source and "ColdStore" not in source


class TestHandler:
    @pytest.fixture
    def handler_module(self):
        logic_module = _load("logic")
        saved = sys.modules.get("logic")
        sys.modules["logic"] = logic_module
        try:
            module = _load("handler")
            yield module
        finally:
            sys.modules.pop("agents_run_archiver_handler", None)
            sys.modules.pop("agents_run_archiver_logic", None)
            if saved is not None:
                sys.modules["logic"] = saved
            else:
                sys.modules.pop("logic", None)

    def test_handler_archives_and_reports_clean(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        import json

        archived: list = []
        monkeypatch.setattr(
            handler_module, "_archive_one", lambda record: archived.append(record["run_id"])
        )
        event = {
            "Records": [
                {"messageId": "m-1", "body": json.dumps(_run_remove())},
            ]
        }
        result = handler_module.handler(event, lambda_context)
        assert result == {"batchItemFailures": []}
        assert archived == ["run-1"]

    def test_a_failed_archive_is_reported_for_redelivery(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        import json

        def _boom(record):
            raise RuntimeError("tombstone write failed")

        monkeypatch.setattr(handler_module, "_archive_one", _boom)
        event = {"Records": [{"messageId": "m-1", "body": json.dumps(_run_remove())}]}
        result = handler_module.handler(event, lambda_context)
        assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
