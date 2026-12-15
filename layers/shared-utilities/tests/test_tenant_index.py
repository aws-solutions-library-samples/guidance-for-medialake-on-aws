"""``tenant_index``: the capacity guard and the shared reconcile, rebuild and replay helpers.

Covers the guard (it counts every assigned shard, never an UNASSIGNED one, reads the
per-node limit with ``include_defaults``, refuses past 0.9 x L, and on the stated shapes
admits the stated tenant counts), reconcile steps 2 and 5-7, row states, backfill,
rebuilds and replay, and erasure. The client is a recording fake.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from shared_utilities import content_indexes as ci
from shared_utilities import tenant_index as ti
from shared_utilities.content_indexes import AliasRole
from shared_utilities.content_mapping import Family
from shared_utilities.tenant_index import (
    Capacity,
    EnsureOutcome,
    IndexState,
    MappingReadBackError,
    NamespaceOutcome,
    PathState,
    TenantIndexError,
)

T = "tnt_3f9c2a71b0d84e6a"
GIB = 1024**3

sys.path.insert(0, str(Path(__file__).parent))
from _mapping_helpers import derive  # noqa: E402  (a sibling test helper, not a package)


class Seq:
    """Answers in turn, then the last one again; an exception answer is raised."""

    def __init__(self, *answers: Any) -> None:
        self._answers = list(answers)

    def next(self) -> Any:
        return self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]


class _Calls:
    def __init__(self, client: FakeClient, prefix: str) -> None:
        self._client = client
        self._prefix = prefix

    def __getattr__(self, name: str) -> Any:
        def call(**kwargs: Any) -> Any:
            key = f"{self._prefix}{name}"
            self._client.calls.append((key, kwargs))
            result = self._client.responses.get(key, {})
            if isinstance(result, Seq):
                result = result.next()
            if isinstance(result, BaseException):
                raise result
            return result(**kwargs) if callable(result) else result

        return call


class FakeClient(_Calls):
    """Records calls; an answer may be a value, a callable, an exception or a :class:`Seq`."""

    def __init__(self, **responses: Any) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.responses = {key.replace("__", "."): value for key, value in responses.items()}
        super().__init__(self, "")
        for namespace in ("indices", "cat", "cluster", "nodes", "tasks"):
            setattr(self, namespace, _Calls(self, f"{namespace}."))

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def only(self, key: str) -> dict[str, Any]:
        matching = [kwargs for name, kwargs in self.calls if name == key]
        assert len(matching) == 1, self.calls
        return matching[0]


class TransportError(Exception):
    """The shape of an opensearch-py ``TransportError``: status, error type, info."""

    def __init__(self, status_code: int, error: str, info: Any = None) -> None:
        super().__init__(status_code, error, info)
        self.status_code = status_code
        self.error = error
        self.info = info


# ---------------------------------------------------------------------------
# States
# ---------------------------------------------------------------------------


def test_row_and_path_states_are_design_21_5() -> None:
    assert {state.value for state in IndexState} == {
        "provisioning",
        "pending-schemas",
        "active",
        "refused-capacity",
        "tombstoned",
    }
    assert {state.value for state in PathState} == {"pending", "backfilling", "ready", "retired"}


# ---------------------------------------------------------------------------
# The capacity guard
# ---------------------------------------------------------------------------


def _settings(
    *, default: Any = "1000", persistent: Any = None, transient: Any = None
) -> dict[str, Any]:
    key = "cluster.max_shards_per_node"
    return {
        "persistent": {} if persistent is None else {key: persistent},
        "transient": {} if transient is None else {key: transient},
        "defaults": {} if default is None else {key: default},
    }


def _nodes(*heaps_gib: float, managers: int = 0) -> dict[str, Any]:
    nodes = {
        f"data-{i}": {
            "roles": ["data", "ingest"],
            "jvm": {"mem": {"heap_max_in_bytes": int(h * GIB)}},
        }
        for i, h in enumerate(heaps_gib)
    }
    for i in range(managers):
        nodes[f"manager-{i}"] = {
            "roles": ["cluster_manager"],
            "jvm": {"mem": {"heap_max_in_bytes": 8 * GIB}},
        }
    return {"nodes": nodes}


class _CapacityClient:
    """Records which OpenSearch calls :func:`read_capacity` makes, and with what."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.cluster = _CapacityNamespace(self, "cluster")
        self.nodes = _CapacityNamespace(self, "nodes")
        self.cat = _CapacityNamespace(self, "cat")

    def _record(self, name: str, kwargs: dict[str, Any]) -> Any:
        self.calls.append((name, kwargs))
        if name == "cluster.get_settings":
            return _settings()
        if name == "nodes.stats":
            return _nodes(8)
        if name == "cluster.health":
            return _health(3)
        return []


class _CapacityNamespace:
    def __init__(self, client: _CapacityClient, prefix: str) -> None:
        self._client = client
        self._prefix = prefix

    def __getattr__(self, item: str) -> Any:
        def call(**kwargs: Any) -> Any:
            return self._client._record(f"{self._prefix}.{item}", kwargs)

        return call


def _health(active: int, unassigned: int = 0, **other: int) -> dict[str, int]:
    """A ``GET _cluster/health`` body, with every shard count the guard reads."""
    body = {
        "active_shards": active,
        "unassigned_shards": unassigned,
        "relocating_shards": 0,
        "initializing_shards": 0,
    }
    for state, n in other.items():
        body[f"{state}_shards"] = n
    return body


def test_the_per_node_limit_reads_transient_then_persistent_then_defaults() -> None:
    nodes, health = _nodes(8), _health(0)
    assert ti.capacity_from_readings(_settings(), nodes, health).max_shards_per_node == 1000
    persistent = _settings(persistent="500")
    assert ti.capacity_from_readings(persistent, nodes, health).max_shards_per_node == 500
    both = _settings(persistent="500", transient="300")
    assert ti.capacity_from_readings(both, nodes, health).max_shards_per_node == 300


def test_a_missing_per_node_limit_fails_closed() -> None:
    with pytest.raises(TenantIndexError):
        ti.capacity_from_readings(_settings(default=None), _nodes(8), _health(0))


def test_a_data_node_without_heap_fails_closed() -> None:
    nodes = {"nodes": {"d": {"roles": ["data"], "jvm": {"mem": {}}}}}
    with pytest.raises(TenantIndexError):
        ti.capacity_from_readings(_settings(), nodes, _health(0))


def test_unassigned_shards_never_count_and_every_assigned_state_does() -> None:
    health = _health(10, unassigned=7, relocating=2, initializing=1)
    capacity = ti.capacity_from_readings(_settings(), _nodes(8), health)
    assert capacity.assigned_shards == 13


@pytest.mark.parametrize("missing", ti._ASSIGNED_SHARD_KEYS)
def test_a_missing_shard_count_fails_closed(missing: str) -> None:
    """A truncated health body must refuse, not silently count the slot as free.

    Reading a missing count as 0 would under-report the cluster's load and let the guard
    place an index the cluster cannot hold.
    """
    health = _health(10, relocating=2, initializing=1)
    del health[missing]
    with pytest.raises(TenantIndexError):
        ti.capacity_from_readings(_settings(), _nodes(8), health)


def test_the_capacity_guard_names_no_index_so_it_needs_no_index_permission() -> None:
    """Every read of the guard is cluster-level.

    ``_cat/shards`` names no index, so the security plugin evaluates
    ``indices:monitor/stats`` against ``*``: using it would have forced the reconcile
    role to hold a monitor grant on every index in the domain. This pins the three calls
    so a future edit cannot quietly reintroduce an index-level read here.
    """
    client = _CapacityClient()
    ti.read_capacity(client)
    assert client.calls == [
        ("cluster.get_settings", {"include_defaults": True, "flat_settings": True}),
        ("nodes.stats", {"metric": "jvm"}),
        ("cluster.health", {}),
    ]


def test_only_data_nodes_count_toward_the_limit() -> None:
    capacity = ti.capacity_from_readings(_settings(), _nodes(8, 8, 8, managers=3), _health(0))
    assert (capacity.data_nodes, capacity.heap_bytes) == (3, 24 * GIB)
    assert capacity.shard_limit == 2400  # min(1000 x 3, 100 x 24 GiB)


def test_the_limit_is_the_smaller_of_the_node_and_heap_rules() -> None:
    assert Capacity(1000, 1, 2 * GIB, 0).shard_limit == 200
    assert Capacity(10, 2, 64 * GIB, 0).shard_limit == 20


def test_replicas_are_placed_only_with_two_or_more_data_nodes() -> None:
    assert Capacity(1000, 1, GIB, 0).new_index_shards == 1
    assert Capacity(1000, 2, GIB, 0).new_index_shards == 2
    assert Capacity(1000, 3, GIB, 0).new_index_shards == 2


def test_the_guard_refuses_only_past_the_margin() -> None:
    # L = 200, so 0.9 x L = 180 shards: an index that lands on 180 fits, one past it does not.
    assert Capacity(1000, 1, 2 * GIB, 179).allows_new_index is True
    assert Capacity(1000, 1, 2 * GIB, 180).allows_new_index is False
    # Two data nodes: the new index brings a replica, so 2 shards. L = 400, margin 360.
    assert Capacity(1000, 2, 4 * GIB, 358).allows_new_index is True
    assert Capacity(1000, 2, 4 * GIB, 359).allows_new_index is False


def _tenants_admitted(capacity: Capacity) -> int:
    """Create tenant indexes (3 each) until the guard refuses; whole tenants admitted."""
    indexes = 0
    while capacity.allows_new_index:
        indexes += 1
        capacity = Capacity(
            capacity.max_shards_per_node,
            capacity.data_nodes,
            capacity.heap_bytes,
            capacity.assigned_shards + capacity.new_index_shards,
        )
    return indexes // 3


@pytest.mark.parametrize(
    ("data_nodes", "heap_gib", "fixed_primaries", "tenants"),
    [
        (1, 2, 13, 55),  # 1 x t3.medium.search: about 55 tenants after the margin
        (1, 8, 13, 235),  # 1 x r7g.large.search: about 235
        (3, 8, 13, 355),  # 3 x r6g.large.search with a replica: about 355
    ],
)
def test_the_guard_admits_the_design_22_2_tenant_counts(
    data_nodes: int, heap_gib: int, fixed_primaries: int, tenants: int
) -> None:
    replicas = 1 if data_nodes > 1 else 0
    # The fixed load F is already among the assigned shards; the guard never subtracts it.
    fixed = fixed_primaries * (1 + replicas)
    capacity = Capacity(1000, data_nodes, data_nodes * heap_gib * GIB, fixed)
    assert _tenants_admitted(capacity) == tenants


def test_a_one_node_small_profile_admits_the_standard_family_set() -> None:
    """A fresh install on 1 x t3.medium (about 2 GiB heap, no replicas) is not refused.

    The standard set is one index per family. 100 shards are already assigned (the
    platform's own indexes and a few tenants), a typical load for a small install.
    """
    capacity = Capacity(1000, 1, 2 * GIB, 100)
    for _family in Family:
        assert capacity.allows_new_index is True
        capacity = Capacity(
            capacity.max_shards_per_node,
            capacity.data_nodes,
            capacity.heap_bytes,
            capacity.assigned_shards + capacity.new_index_shards,
        )
    assert capacity.assigned_shards == 100 + len(Family)


def test_read_capacity_reads_settings_with_defaults_node_stats_and_shard_states() -> None:
    client = FakeClient(
        cluster__get_settings=_settings(),
        nodes__stats=_nodes(2),
        cluster__health=_health(13, unassigned=4),
    )
    capacity = ti.read_capacity(client)
    assert capacity == Capacity(1000, 1, 2 * GIB, 13)
    assert client.only("cluster.get_settings") == {"include_defaults": True, "flat_settings": True}
    assert client.only("nodes.stats") == {"metric": "jvm"}
    assert client.only("cluster.health") == {}


# ---------------------------------------------------------------------------
# Create the index
# ---------------------------------------------------------------------------

_BODY = {"settings": {"index": {"auto_expand_replicas": "0-1"}}, "mappings": {"dynamic": False}}


def _cluster(assigned: int) -> dict[str, Any]:
    return {
        "cluster__get_settings": _settings(),
        "nodes__stats": _nodes(2),
        "cluster__health": _health(assigned),
    }


def test_an_existing_write_alias_creates_nothing_and_reads_no_capacity() -> None:
    client = FakeClient(indices__exists_alias=True)
    assert ti.ensure_index(client, Family.ASSETS, T, _BODY).outcome is EnsureOutcome.EXISTS
    assert client.names() == ["indices.exists_alias"]


def test_a_missing_index_is_created_in_one_call_with_every_alias() -> None:
    client = FakeClient(indices__exists_alias=False, **_cluster(13))
    result = ti.ensure_index(client, Family.ASSETS, T, _BODY)
    assert result.outcome is EnsureOutcome.CREATED
    create = client.only("indices.create")
    assert create["index"] == f"assets_{T}_r001"
    assert create["body"]["aliases"] == ci.aliases(Family.ASSETS, T)
    assert create["body"]["settings"] == _BODY["settings"]


def test_the_guard_refuses_at_the_margin_and_nothing_is_created() -> None:
    client = FakeClient(indices__exists_alias=False, **_cluster(180))
    result = ti.ensure_index(client, Family.VECTORS, T, _BODY)
    assert result.outcome is EnsureOutcome.REFUSED_CAPACITY
    assert result.outcome.value == IndexState.REFUSED_CAPACITY.value
    assert result.capacity is not None and result.capacity.assigned_shards == 180
    assert "indices.create" not in client.names()


def test_a_replay_after_capacity_is_added_creates_the_index() -> None:
    refused = FakeClient(indices__exists_alias=False, **_cluster(180))
    assert (
        ti.ensure_index(refused, Family.ENTITIES, T, _BODY).outcome
        is EnsureOutcome.REFUSED_CAPACITY
    )
    upsized = FakeClient(
        indices__exists_alias=False,
        cluster__get_settings=_settings(),
        nodes__stats=_nodes(8),
        cluster__health=_health(180),
    )
    assert ti.ensure_index(upsized, Family.ENTITIES, T, _BODY).outcome is EnsureOutcome.CREATED


def test_another_run_winning_the_create_counts_as_exists() -> None:
    raced = TransportError(400, "resource_already_exists_exception")
    client = FakeClient(indices__exists_alias=False, indices__create=raced, **_cluster(0))
    assert ti.ensure_index(client, Family.ASSETS, T, _BODY).outcome is EnsureOutcome.EXISTS


def test_any_other_create_failure_propagates() -> None:
    failure = TransportError(403, "security_exception")
    client = FakeClient(indices__exists_alias=False, indices__create=failure, **_cluster(0))
    with pytest.raises(TransportError):
        ti.ensure_index(client, Family.ASSETS, T, _BODY)


# ---------------------------------------------------------------------------
# Apply additions
# ---------------------------------------------------------------------------

RIGHTS = derive("custom.rights", "asset", {"licensor": "string", "usage": "enum"})
VIDEO = derive("technical.video", "asset", {"codec": "string", "ext.qc": "enum"})
PERSON = derive("entity.person", "entity", {"born": "date"})


def _mapped(*derivations: Any) -> dict[str, Any]:
    """A ``GET _mapping`` answer holding the baseline plus ``derivations``."""
    properties: dict[str, Any] = {"tenant_id": {"type": "keyword"}, "metadata": {"properties": {}}}
    for derivation in derivations:
        groups = derivation.mapping["properties"]["metadata"]["properties"]
        for group, block in groups.items():
            target = properties["metadata"]["properties"].setdefault(group, {"properties": {}})
            target["properties"].update(block["properties"])
    return {f"assets_{T}_r001": {"mappings": {"properties": properties}}}


class Tokens:
    def __init__(self) -> None:
        self.held = 0
        self.taken = 0

    @contextmanager
    def hold(self) -> Any:
        self.held += 1
        self.taken += 1
        try:
            yield
        finally:
            self.held -= 1


def test_unmapped_paths_reads_the_get_mapping_answer() -> None:
    mappings = _mapped(RIGHTS)[f"assets_{T}_r001"]["mappings"]
    assert ti.unmapped_paths(mappings, RIGHTS) == ()
    assert ti.unmapped_paths(mappings, VIDEO) == ("codec", "ext.qc")


def test_each_namespace_is_put_holding_a_token_and_read_back() -> None:
    tokens = Tokens()
    client = FakeClient(
        indices__get_mapping=Seq(_mapped(), _mapped(RIGHTS), _mapped(RIGHTS, VIDEO))
    )

    def put_mapping(**kwargs: Any) -> dict[str, Any]:
        assert tokens.held == 1
        return {"acknowledged": True}

    client.responses["indices.put_mapping"] = put_mapping
    outcomes = ti.apply_additions(client, Family.ASSETS, T, [RIGHTS, VIDEO], hold_token=tokens.hold)
    assert outcomes == [
        NamespaceOutcome("custom.rights", added=("licensor", "usage")),
        NamespaceOutcome("technical.video", added=("codec", "ext.qc")),
    ]
    assert tokens.taken == 2
    assert client.names() == [
        "indices.get_mapping",
        "indices.put_mapping",
        "indices.get_mapping",
        "indices.put_mapping",
        "indices.get_mapping",
    ]
    puts = [kwargs for name, kwargs in client.calls if name == "indices.put_mapping"]
    assert puts[0] == {"index": f"assets_{T}_write", "body": dict(RIGHTS.mapping)}


def test_a_fully_mapped_namespace_makes_no_write() -> None:
    tokens = Tokens()
    client = FakeClient(indices__get_mapping=_mapped(RIGHTS, VIDEO))
    assert (
        ti.apply_additions(client, Family.ASSETS, T, [RIGHTS, VIDEO], hold_token=tokens.hold) == []
    )
    assert client.names() == ["indices.get_mapping"]
    assert tokens.taken == 0


def test_a_namespace_refused_at_total_fields_stays_pending_and_the_rest_proceed() -> None:
    tokens = Tokens()
    refused = TransportError(
        400, "illegal_argument_exception", "Limit of total fields [3000] has been exceeded"
    )
    client = FakeClient(
        indices__get_mapping=Seq(_mapped(), _mapped(VIDEO)),
        indices__put_mapping=Seq(refused, {"acknowledged": True}),
    )
    outcomes = ti.apply_additions(client, Family.ASSETS, T, [RIGHTS, VIDEO], hold_token=tokens.hold)
    assert outcomes[0].namespace == "custom.rights"
    assert outcomes[0].added == ()
    assert outcomes[0].pending == ("licensor", "usage")
    assert "Limit of total fields" in (outcomes[0].refused or "")
    assert outcomes[1] == NamespaceOutcome("technical.video", added=("codec", "ext.qc"))


def test_a_put_the_read_back_does_not_show_fails_the_run() -> None:
    client = FakeClient(indices__get_mapping=_mapped())
    with pytest.raises(MappingReadBackError):
        ti.apply_additions(client, Family.ASSETS, T, [RIGHTS], hold_token=Tokens().hold)


def test_any_other_put_failure_propagates() -> None:
    conflict = TransportError(400, "illegal_argument_exception", "mapper cannot be changed")
    client = FakeClient(indices__get_mapping=_mapped(), indices__put_mapping=conflict)
    with pytest.raises(TransportError):
        ti.apply_additions(client, Family.ASSETS, T, [RIGHTS], hold_token=Tokens().hold)


def test_a_derivation_of_another_family_is_refused() -> None:
    client = FakeClient(indices__get_mapping=_mapped())
    with pytest.raises(TenantIndexError):
        ti.apply_additions(client, Family.ASSETS, T, [PERSON], hold_token=Tokens().hold)


# ---------------------------------------------------------------------------
# Steps 6 and 7: backfill
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("family", "kind", "index", "scope"),
    [
        (Family.ASSETS, "asset", f"assets_{T}_write", "metadata_namespaces"),
        (Family.ASSETS, "segment", f"segments_{T}_write", "namespace"),
        (Family.ENTITIES, "entity", f"entities_{T}_write", "entity_type_id"),
    ],
)
def test_backfill_is_a_throttled_scoped_update_by_query_on_the_kinds_write_alias(
    family: Family, kind: str, index: str, scope: str
) -> None:
    client = FakeClient(update_by_query={"task": "node:42"})
    introduced = datetime(2026, 11, 12, 10, 0, tzinfo=UTC)
    task = ti.backfill(client, family, T, kind, namespace="custom.rights", introduced_at=introduced)
    assert task == "node:42"
    call = client.only("update_by_query")
    assert call["index"] == index
    assert (call["wait_for_completion"], call["slices"], call["conflicts"]) == (
        False,
        "auto",
        "proceed",
    )
    assert call["requests_per_second"] == ti.BACKFILL_REQUESTS_PER_SECOND == 500
    clauses = call["body"]["query"]["bool"]
    assert {"term": {"tenant_id": T}} in clauses["filter"]
    assert {"term": {"document_kind": kind}} in clauses["filter"]
    assert clauses["must"] == [
        {
            "bool": {
                "filter": [
                    {"term": {scope: "custom.rights"}},
                    {"range": {"indexed_at": {"gte": "2026-11-12T09:55:00Z"}}},
                ]
            }
        }
    ]


def test_the_backfill_window_is_five_minutes_and_accepts_the_ledgers_string() -> None:
    assert timedelta(minutes=5) == ti.BACKFILL_WINDOW
    client = FakeClient(update_by_query={"task": "n:1"})
    ti.backfill(
        client,
        Family.ASSETS,
        T,
        "asset",
        namespace="custom.rights",
        introduced_at="2026-11-12T12:00:00+02:00",
    )
    body = client.only("update_by_query")["body"]
    window = body["query"]["bool"]["must"][0]["bool"]["filter"][1]
    assert window == {"range": {"indexed_at": {"gte": "2026-11-12T09:55:00Z"}}}


@pytest.mark.parametrize(
    ("family", "kind"),
    [
        (Family.ENTITIES, "relationship"),
        (Family.ENTITIES, "entity_embedding"),
        (Family.VECTORS, "emb_0001_r001"),
    ],
)
def test_kinds_without_a_backfill_scope_are_refused(family: Family, kind: str) -> None:
    with pytest.raises(TenantIndexError):
        ti.backfill(FakeClient(), family, T, kind, namespace="x.y", introduced_at=datetime.now(UTC))


def test_a_naive_introduced_at_is_refused() -> None:
    with pytest.raises(TenantIndexError):
        ti.backfill(
            FakeClient(),
            Family.ASSETS,
            T,
            "asset",
            namespace="x.y",
            introduced_at=datetime(2026, 1, 1),
        )


# ---------------------------------------------------------------------------
# Rebuild to r{n+1}
# ---------------------------------------------------------------------------


def test_a_rebuild_creates_the_next_revision_bare_and_moves_the_write_alias() -> None:
    client = FakeClient()
    ti.begin_rebuild(client, Family.ASSETS, T, _BODY, from_revision=1, to_revision=2)
    assert client.only("indices.create") == {"index": f"assets_{T}_r002", "body": _BODY}
    actions = client.only("indices.update_aliases")["body"]["actions"]
    assert actions[0] == {
        "remove": {
            "index": f"assets_{T}_r*",
            "aliases": [f"assets_{T}_write", f"segments_{T}_write"],
        }
    }
    assert {action["add"]["alias"] for action in actions[1:]} == {
        f"assets_{T}_write",
        f"segments_{T}_write",
    }
    assert {action["add"]["index"] for action in actions[1:]} == {f"assets_{T}_r002"}


def test_a_resumed_rebuild_keeps_the_partly_filled_revision() -> None:
    exists = TransportError(400, "resource_already_exists_exception")
    client = FakeClient(indices__create=exists)
    ti.begin_rebuild(client, Family.ENTITIES, T, _BODY, from_revision=1, to_revision=2)
    assert "indices.delete" not in client.names()
    assert "indices.update_aliases" in client.names()


def test_reindex_runs_one_kind_at_a_time_with_its_term() -> None:
    client = FakeClient(reindex={"task": "n:9"})
    tasks = ti.reindex_kinds(client, Family.ASSETS, T, from_revision=3, to_revision=4)
    assert tasks == ["n:9", "n:9"]
    bodies = [kwargs["body"] for name, kwargs in client.calls if name == "reindex"]
    kinds = [b["source"]["query"]["bool"]["filter"][1]["term"]["document_kind"] for b in bodies]
    assert kinds == ["asset", "segment"]
    for body in bodies:
        assert body["source"]["index"] == f"assets_{T}_r003"
        assert body["dest"] == {"index": f"assets_{T}_r004", "op_type": "create"}
        assert body["conflicts"] == "proceed"


def test_a_vectors_rebuild_names_its_fields() -> None:
    with pytest.raises(TenantIndexError):
        ti.reindex_kinds(FakeClient(), Family.VECTORS, T, from_revision=1, to_revision=2)
    client = FakeClient(reindex={"task": "n:1"})
    ti.reindex_kinds(
        client, Family.VECTORS, T, from_revision=1, to_revision=2, kinds=["emb_0001_r001"]
    )
    body = client.only("reindex")["body"]
    assert {"term": {"vector_field": "emb_0001_r001"}} in body["source"]["query"]["bool"]["filter"]


def test_the_swap_moves_all_four_assets_aliases_in_one_call() -> None:
    client = FakeClient()
    ti.finish_rebuild(client, Family.ASSETS, T, from_revision=1, to_revision=2)
    actions = client.only("indices.update_aliases")["body"]["actions"]
    assert set(actions[0]["remove"]["aliases"]) == set(ci.aliases(Family.ASSETS, T))
    assert {action["add"]["alias"] for action in actions[1:]} == set(ci.aliases(Family.ASSETS, T))


def test_an_abandoned_rebuild_moves_the_write_alias_back_and_deletes_the_new_revision() -> None:
    client = FakeClient()
    ti.abandon_rebuild(client, Family.ENTITIES, T, from_revision=1, to_revision=2)
    actions = client.only("indices.update_aliases")["body"]["actions"]
    assert actions[1:] == [{"add": {"index": f"entities_{T}_r001", "alias": f"entities_{T}_write"}}]
    assert client.only("indices.delete") == {"index": f"entities_{T}_r002"}


def test_a_vectors_rebuild_is_never_abandoned() -> None:
    with pytest.raises(TenantIndexError):
        ti.abandon_rebuild(FakeClient(), Family.VECTORS, T, from_revision=1, to_revision=2)


@pytest.mark.parametrize(("start", "end"), [(1, 3), (2, 2), (2, 1)])
def test_a_rebuild_goes_to_the_next_revision_only(start: int, end: int) -> None:
    with pytest.raises(TenantIndexError):
        ti.begin_rebuild(
            FakeClient(), Family.ASSETS, T, _BODY, from_revision=start, to_revision=end
        )
    with pytest.raises(TenantIndexError):
        ti.finish_rebuild(FakeClient(), Family.ASSETS, T, from_revision=start, to_revision=end)


# ---------------------------------------------------------------------------
# Erasure
# ---------------------------------------------------------------------------


def test_erasure_deletes_the_aliases_then_every_revision() -> None:
    rows = [{"index": f"vectors_{T}_r001"}, {"index": f"vectors_{T}_r002"}]
    client = FakeClient(cat__indices=rows)
    assert ti.erase_indexes(client, Family.VECTORS, T) == [
        f"vectors_{T}_r001",
        f"vectors_{T}_r002",
    ]
    assert client.names() == [
        "indices.delete_alias",
        "cat.indices",
        "indices.delete",
        "indices.delete",
    ]


def test_a_repeated_erasure_counts_not_found_as_done() -> None:
    gone = TransportError(404, "index_not_found_exception")
    client = FakeClient(
        indices__delete_alias=TransportError(404, "aliases_not_found_exception"),
        cat__indices=[{"index": f"assets_{T}_r001"}],
        indices__delete=gone,
    )
    assert ti.erase_indexes(client, Family.ASSETS, T) == [f"assets_{T}_r001"]


def test_an_erasure_failure_that_is_not_not_found_propagates() -> None:
    client = FakeClient(indices__delete_alias=TransportError(403, "security_exception"))
    with pytest.raises(TransportError):
        ti.erase_indexes(client, Family.ASSETS, T)


def test_the_default_tenant_is_never_erased() -> None:
    client = FakeClient()
    with pytest.raises(TenantIndexError):
        ti.erase_indexes(client, Family.ASSETS, "default")
    assert client.calls == []


# ---------------------------------------------------------------------------
# Tenant replay
# ---------------------------------------------------------------------------


def test_a_replay_sends_every_record_at_the_rate() -> None:
    now = [100.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(round(seconds, 6))
        now[0] += seconds

    sent: list[int] = []
    count = ti.replay(range(4), sent.append, per_second=2, clock=lambda: now[0], sleep=sleep)
    assert (count, sent) == (4, [0, 1, 2, 3])
    assert sleeps == [0.5, 0.5, 0.5]


def test_a_failed_send_stops_the_replay() -> None:
    def send(record: int) -> None:
        if record == 1:
            raise RuntimeError("queue unavailable")

    with pytest.raises(RuntimeError):
        ti.replay(range(3), send, per_second=1_000, sleep=lambda _: None)


def test_a_replay_rate_must_be_positive() -> None:
    with pytest.raises(TenantIndexError):
        ti.replay([], lambda _: None, per_second=0)


def test_alias_roles_used_by_the_rebuild_are_the_content_index_roles() -> None:
    assert ci.alias_names(Family.ENTITIES, T, AliasRole.READ) == [f"entities_{T}_read"]
