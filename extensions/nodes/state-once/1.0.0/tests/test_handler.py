"""state-once: First once per group, Duplicate afterwards (pipeline).

The state store is an in-memory fake with the store's conditional semantics:
``put(expected_revision=0)`` succeeds only when the document is absent and raises
``StateRevisionConflict`` otherwise.
"""

from __future__ import annotations

import logging
import pathlib
import threading
from typing import Any

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import StateDocument, StateRevisionConflict
from node_middleware import NodeContext, NodeInput, NodeTransientError

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")


class FakeScope:
    def __init__(self, store: FakeStore, group: str) -> None:
        self._store, self._group = store, group

    def _key(self, name: str) -> tuple[str, str]:
        return self._group, name

    def get(self, name: str) -> StateDocument | None:
        row = self._store.rows.get(self._key(name))
        return None if row is None else StateDocument(name=name, value=row[0], revision=row[1])

    def put(self, name: str, value: dict[str, Any], *, expected_revision: int) -> StateDocument:
        with self._store.lock:
            row = self._store.rows.get(self._key(name))
            found = row[1] if row else 0
            if found != expected_revision:
                raise StateRevisionConflict("pipeline", name, expected_revision, found)
            self._store.rows[self._key(name)] = (dict(value), found + 1)
            return StateDocument(name=name, value=dict(value), revision=found + 1)


class FakeStore:
    def __init__(self, run_group: str = "src-1") -> None:
        self.rows: dict[tuple[str, str], tuple[dict[str, Any], int]] = {}
        self.lock = threading.Lock()
        self.run_group = run_group
        self.groups_used: list[str] = []

    def pipeline(self, group: str | None = None) -> FakeScope:
        used = group or self.run_group
        self.groups_used.append(used)
        return FakeScope(self, used)


def _ctx(store: FakeStore, execution_id: str = "e-1", **config: Any) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id=execution_id,
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="state-once",
        instance_id="n_once",
        version="1.0.0",
        config={"group": "", **config},
        logger=logging.getLogger("state-once-test"),
        state=store,
    )


def _run(ctx: NodeContext):
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert_output_matches_manifest(out.data, MANIFEST, handle=out.routing_key)
    return out


def test_first_then_duplicate_for_one_group():
    store = FakeStore()
    first = _run(_ctx(store, "e-1"))
    assert first.routing_key == "first"
    assert first.data["first_execution_id"] == "e-1" and first.data["revision"] == 1

    dup = _run(_ctx(store, "e-2"))
    assert dup.routing_key == "duplicate"
    assert dup.data["first_execution_id"] == "e-1"
    assert dup.data["first_at"] == first.data["first_at"]


def test_two_groups_are_independent():
    store = FakeStore()
    assert _run(_ctx(store, "e-1", group="src-a")).routing_key == "first"
    assert _run(_ctx(store, "e-2", group="src-b")).routing_key == "first"
    assert _run(_ctx(store, "e-3", group="src-a")).routing_key == "duplicate"
    assert store.groups_used == ["src-a", "src-b", "src-a"]


def test_empty_group_setting_uses_the_run_group():
    store = FakeStore(run_group="hour-7")
    _run(_ctx(store, group="   "))
    assert store.groups_used == ["hour-7"]


def test_concurrent_runs_of_one_group_yield_exactly_one_first():
    store = FakeStore()
    results: list[str] = []
    barrier = threading.Barrier(8)

    def run(i: int) -> None:
        barrier.wait()
        results.append(h.handler.__wrapped__(_ctx(store, f"e-{i}"), NodeInput(data={})).routing_key)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["duplicate"] * 7 + ["first"]


def test_marker_gone_between_conflict_and_read_is_retried():
    class Vanishing(FakeStore):
        def pipeline(self, group=None):
            scope = super().pipeline(group)
            scope.put = lambda *a, **k: (_ for _ in ()).throw(
                StateRevisionConflict("pipeline", "once", 0, 1)
            )
            return scope

    with pytest.raises(NodeTransientError):
        h.handler.__wrapped__(_ctx(Vanishing()), NodeInput(data={}))


def test_manifest_declares_the_once_slot_and_both_routes():
    assert MANIFEST["state"] == {"pipeline": [{"slot": "once", "access": "read_write"}]}
    outputs = {o["name"] for o in MANIFEST["connections"]["outputs"]}
    assert outputs == {"first", "duplicate", "failure"}
    assert h.SLOT == "once"
