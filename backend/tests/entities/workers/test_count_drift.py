"""Daily sampled count-drift check."""

from __future__ import annotations

import logging
import random

import pytest
from moto import mock_aws

from shared_utilities import entity_keys as ek
from tests._support.entity_tables import create_entity_tables

T = "tenant-a"


@pytest.fixture()
def tables(monkeypatch):
    from infra import entity_writes

    with mock_aws():
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        yield create_entity_tables(monkeypatch)


def _entity(tables, entity_id: str) -> None:
    tables.data.put_item(
        Item={
            "PK": ek.entity_pk(T, entity_id),
            "SK": ek.CORE,
            "tenant_id": T,
            "entity_id": entity_id,
            "status": "active",
            **ek.enum_keys(T, entity_id),
        }
    )


def _link(tables, entity_id, rel_id, direction, *, source_type="person", target_type="place"):
    tables.data.put_item(
        Item={
            "PK": ek.entity_pk(T, entity_id),
            "SK": ek.rel_sk(rel_id),
            "direction": direction,
            "source_type": source_type,
            "target_type": target_type,
        }
    )


def _totals(mapping):
    def fn(_tenant, ids):
        return {i: mapping.get(i, (0, 0)) for i in ids}

    return fn


def _no_sleep(_seconds):
    pass


def _run(tables, mapping, **kwargs):
    from workers.count_drift import handler

    return handler.run(
        [T],
        totals=_totals(mapping),
        rng=random.Random(1),
        recheck_delay=0,
        sleep=_no_sleep,
        **kwargs,
    )


def test_counts_that_match_report_no_drift(tables):
    _entity(tables, "e1")
    _link(tables, "e1", "r1", "outgoing")
    _link(tables, "e1", "r2", "incoming")
    _link(tables, "e1", "r3", "outgoing", target_type="asset")
    _entity(tables, "e2")

    summary = _run(tables, {"e1": (2, 1), "e2": (0, 0)})

    assert summary == {"tenants": 1, "checked": 2, "drift": 0}


def test_a_missing_projection_is_drift(tables):
    _entity(tables, "e1")
    _link(tables, "e1", "r1", "outgoing")

    summary = _run(tables, {"e1": (0, 0)})

    assert summary["drift"] == 1


def test_asset_links_count_toward_assets_not_relationships(tables):
    _entity(tables, "e1")
    _link(tables, "e1", "r1", "incoming", source_type="asset", target_type="person")

    assert _run(tables, {"e1": (0, 1)})["drift"] == 0
    assert _run(tables, {"e1": (1, 0)})["drift"] == 1


def test_a_self_link_counts_at_both_ends_like_the_index(tables):
    _entity(tables, "e1")
    _link(tables, "e1", "r1", "self", source_type="person", target_type="person")

    assert _run(tables, {"e1": (2, 0)})["drift"] == 0
    assert _run(tables, {"e1": (1, 0)})["drift"] == 1


def test_a_mismatch_that_settles_before_the_recheck_is_not_drift(tables):
    _entity(tables, "e1")
    _link(tables, "e1", "r1", "outgoing")
    calls = []

    def totals(_tenant, ids):
        calls.append(list(ids))
        return {i: ((0, 0) if len(calls) == 1 else (1, 0)) for i in ids}

    from workers.count_drift import handler

    summary = handler.run(
        [T], totals=totals, rng=random.Random(1), recheck_delay=0, sleep=_no_sleep
    )

    assert summary["drift"] == 0
    assert len(calls) == 2  # first pass, then the re-check of the mismatched ids only


def test_the_recheck_waits_only_when_something_mismatched(tables):
    _entity(tables, "e1")
    waits = []
    from workers.count_drift import handler

    handler.run(
        [T],
        totals=_totals({"e1": (0, 0)}),
        rng=random.Random(1),
        recheck_delay=7,
        sleep=waits.append,
    )
    assert waits == []

    _link(tables, "e1", "r1", "outgoing")
    handler.run(
        [T],
        totals=_totals({"e1": (0, 0)}),
        rng=random.Random(1),
        recheck_delay=7,
        sleep=waits.append,
    )
    assert waits == [7]


def test_the_sample_is_bounded_per_tenant(tables):
    for n in range(30):
        _entity(tables, f"e{n:02d}")

    summary = _run(tables, {}, sample_size=5)

    assert summary["checked"] == 5


def test_an_empty_tenant_and_a_zero_sample_check_nothing(tables):
    assert _run(tables, {})["checked"] == 0
    _entity(tables, "e1")
    assert _run(tables, {}, sample_size=0)["checked"] == 0


def test_other_tenants_entities_are_never_sampled(tables):
    tables.data.put_item(
        Item={
            "PK": ek.entity_pk("tenant-b", "x"),
            "SK": ek.CORE,
            **ek.enum_keys("tenant-b", "x"),
        }
    )
    assert _run(tables, {})["checked"] == 0


def test_an_unreachable_index_fails_the_run(tables):
    _entity(tables, "e1")
    from workers.count_drift import handler

    def boom(_tenant, _ids):
        raise RuntimeError("search unavailable")

    with pytest.raises(RuntimeError):
        handler.run([T], totals=boom, rng=random.Random(1), recheck_delay=0, sleep=_no_sleep)


def test_drift_is_published_as_a_metric(tables, monkeypatch):
    _entity(tables, "e1")
    _link(tables, "e1", "r1", "outgoing")
    from workers.count_drift import handler

    added = []
    monkeypatch.setattr(
        handler.metrics, "add_metric", lambda **kw: added.append((kw["name"], kw["value"]))
    )

    handler.run([T], totals=_totals({}), rng=random.Random(1), recheck_delay=0, sleep=_no_sleep)

    assert ("CountDrift", 1) in added
    assert ("CountDriftChecked", 1) in added


def test_logs_carry_ids_and_counts_only(tables, caplog):
    tables.data.put_item(
        Item={
            "PK": ek.entity_pk(T, "e1"),
            "SK": ek.CORE,
            "name": "Jane Secret Name",
            "aliases": ["Hidden Alias"],
            **ek.enum_keys(T, "e1"),
        }
    )
    _link(tables, "e1", "r1", "outgoing")
    with caplog.at_level(logging.DEBUG):
        _run(tables, {})

    text = " ".join(str(r.__dict__) for r in caplog.records)
    assert "Jane Secret Name" not in text and "Hidden Alias" not in text
