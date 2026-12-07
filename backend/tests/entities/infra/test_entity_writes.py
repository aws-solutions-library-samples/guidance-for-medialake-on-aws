"""EntityWrite: one transaction per entity operation."""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from shared_utilities import entity_keys as ek
from tests._support.entity_tables import create_entity_tables, partition

T = "tenant-a"


@pytest.fixture()
def tables(monkeypatch):
    from infra import entity_writes

    with mock_aws():
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        monkeypatch.setattr(entity_writes, "_sleep", lambda _s: None)
        yield create_entity_tables(monkeypatch)


def _ctx():
    from domain.activity import ActivityContext

    return ActivityContext(stamp={"origin": "user", "actor": {"kind": "user", "id": "u1"}})


def _write():
    from infra.entity_writes import EntityWrite

    return EntityWrite(T, _ctx())


def _create(entity_id: str, **extra):
    w = _write()
    w.create_core(
        {"entity_id": entity_id, "tenant_id": T, "status": "active", "name": entity_id, **extra}
    )
    w.activity(entity_id, "entity.created", core_version=1)
    return w.commit()


def _core(tables, entity_id):
    return tables.data.get_item(Key={"PK": ek.entity_pk(T, entity_id), "SK": "CORE"}).get("Item")


def _sks(tables, entity_id):
    return [r["SK"] for r in partition(tables.data, ek.entity_pk(T, entity_id))]


class TestCreate:
    def test_core_snapshot_and_activity_land_together(self, tables):
        (row,) = _create("e1")
        sks = _sks(tables, "e1")
        assert "CORE" in sks and "CORE#V#000000000001" in sks
        assert any(sk.startswith("ACT#") and sk.endswith(f"#{row['activity_id']}") for sk in sks)
        assert _core(tables, "e1")["core_version"] == 1
        assert row["actor"] == {"type": "user", "id": "u1"}
        assert row["activity_id"] == f"{row['operation_id']}#e1"

    def test_activity_row_is_pending_index_delivery(self, tables):
        _create("e1")
        act = next(
            r for r in partition(tables.data, ek.entity_pk(T, "e1")) if r["SK"].startswith("ACT#")
        )
        assert act["RELAY_INDEX_PK"].startswith("RELAY#index#")

    def test_existing_entity_raises_a_labelled_condition(self, tables):
        from domain.write_errors import ConditionFailed

        _create("e1")
        with pytest.raises(ConditionFailed) as info:
            _create("e1")
        assert info.value.label == "exists:e1"
        assert len([s for s in _sks(tables, "e1") if s.startswith("ACT#")]) == 1

    def test_core_size_limit(self, tables):
        from domain.write_errors import EntityWriteError

        with pytest.raises(EntityWriteError) as info:
            _create("e1", blob="x" * 40_000)
        assert info.value.code == "ENTITY_TOO_LARGE"
        assert info.value.status_code == 413


class TestUpdate:
    def test_new_version_snapshot_and_changed_fields(self, tables):
        _create("e1")
        before = _core(tables, "e1")
        w = _write()
        version, after = w.update_core("e1", before, set_fields={"name": "New"})
        w.activity(
            "e1", "entity.updated", from_version=1, to_version=version, fields_changed=["name"]
        )
        w.commit()
        assert version == 2 and after["name"] == "New"
        assert _core(tables, "e1")["core_version"] == 2
        snapshot = tables.data.get_item(
            Key={"PK": ek.entity_pk(T, "e1"), "SK": "CORE#V#000000000002"}
        )["Item"]
        assert snapshot["name"] == "New" and "ENUM_PK" not in snapshot

    def test_stale_expected_version_is_a_version_conflict(self, tables):
        from domain.write_errors import EntityWriteError

        _create("e1")
        before = _core(tables, "e1")
        w = _write()
        w.update_core("e1", before, set_fields={"name": "A"})
        w.commit()
        stale = _write()
        stale.update_core("e1", before, set_fields={"name": "B"})
        with pytest.raises(EntityWriteError) as info:
            stale.commit()
        assert info.value.code == "VERSION_CONFLICT"
        assert info.value.details["currentVersion"] == 2
        assert _core(tables, "e1")["name"] == "A"

    def test_plumbing_cannot_be_overwritten(self, tables):
        _create("e1")
        w = _write()
        w.update_core(
            "e1", _core(tables, "e1"), set_fields={"PK": "x", "ENUM_PK": "y", "core_version": 99}
        )
        w.commit()
        core = _core(tables, "e1")
        assert core["core_version"] == 2 and core["ENUM_PK"].startswith(f"TENANT#{T}#SHARD#")


class TestLifecycle:
    @pytest.mark.parametrize(
        "state,code",
        [
            ({"status": "deleted"}, "ENTITY_TRASHED"),
            ({"status": "purging"}, "ENTITY_PURGING"),
            ({"lifecycle_state": "merged", "merged_into": "e2"}, "ENTITY_MERGED"),
        ],
    )
    def test_a_condition_check_names_the_reason(self, tables, state, code):
        from domain.write_errors import EntityWriteError

        _create("e1", **state)
        w = _write()
        w.check("e1")
        w.put({"PK": ek.entity_pk(T, "e1"), "SK": "META#ns#ALIAS", "x": 1})
        with pytest.raises(EntityWriteError) as info:
            w.commit()
        assert info.value.code == code
        assert "META#ns#ALIAS" not in _sks(tables, "e1")

    def test_missing_entity_is_not_found(self, tables):
        from domain.write_errors import EntityWriteError

        w = _write()
        w.check("ghost")
        w.activity("ghost", "metadata.written")
        with pytest.raises(EntityWriteError) as info:
            w.commit()
        assert info.value.code == "NOT_FOUND" and info.value.status_code == 404

    def test_removable_accepts_trash_but_live_does_not(self, tables):
        from infra.entity_writes import REMOVABLE

        _create("e1", status="deleted")
        w = _write()
        w.check("e1", REMOVABLE)
        w.activity("e1", "relationship.removed")
        assert len(w.commit()) == 1

    def test_the_stronger_mode_wins(self, tables):
        from domain.write_errors import EntityWriteError
        from infra.entity_writes import LIVE, REMOVABLE

        _create("e1", status="deleted")
        w = _write()
        w.check("e1", LIVE)
        w.check("e1", REMOVABLE)
        w.activity("e1", "relationship.removed")
        with pytest.raises(EntityWriteError):
            w.commit()


class TestTransactionShape:
    def test_the_same_item_twice_is_refused_before_aws(self, tables):
        w = _write()
        w.put({"PK": "p", "SK": "s"})
        with pytest.raises(ValueError):
            w.put({"PK": "p", "SK": "s"})

    def test_item_limit_is_enforced_before_aws(self, tables):
        from domain.write_errors import EntityWriteError

        w = _write()
        for i in range(101):
            w.put({"PK": "p", "SK": f"s{i}"})
        with pytest.raises(EntityWriteError) as info:
            w.commit()
        assert info.value.code == "TRANSACTION_TOO_LARGE"

    def test_control_table_items_join_the_transaction(self, tables):
        from infra.entity_writes import CONTROL

        _create("e1")
        w = _write()
        w.check("e1")
        w.put({"PK": ek.tenant_pk(T), "SK": "EVPTR#x#y", "entity_id": "e1"}, table=CONTROL)
        w.activity("e1", "evidence.attached")
        w.commit()
        assert partition(tables.control, ek.tenant_pk(T))


class TestRetry:
    def _conflict(self):
        return ClientError(
            {
                "Error": {"Code": "TransactionCanceledException", "Message": "x"},
                "CancellationReasons": [{"Code": "TransactionConflict"}],
            },
            "TransactWriteItems",
        )

    def test_lost_races_are_retried_then_reported(self, tables, monkeypatch):
        from domain.write_errors import EntityWriteError
        from infra import entity_writes

        calls = []

        class Fake:
            def transact_write_items(self, **_):
                calls.append(1)
                raise TestRetry._conflict(self)

        monkeypatch.setattr(entity_writes, "_client", lambda: Fake())
        w = _write()
        w.check("e1")
        with pytest.raises(EntityWriteError) as info:
            w.commit()
        assert info.value.code == "CONFLICT_RETRY" and info.value.retryable
        assert len(calls) == 5

    def test_a_race_that_clears_succeeds(self, tables, monkeypatch):
        from infra import entity_writes

        real = entity_writes._client()
        attempts = []

        class Flaky:
            def transact_write_items(self, **kw):
                attempts.append(1)
                if len(attempts) < 3:
                    raise TestRetry._conflict(self)
                return real.transact_write_items(**kw)

        monkeypatch.setattr(entity_writes, "_client", lambda: Flaky())
        w = _write()
        w.create_core({"entity_id": "e1", "tenant_id": T, "status": "active"})
        w.commit()
        assert len(attempts) == 3


class TestActivityDomain:
    def test_occurred_at_is_fixed_width_and_strictly_increasing(self):
        from domain.activity import occurred_at

        stamps = [occurred_at() for _ in range(50)]
        assert stamps == sorted(stamps) and len(set(stamps)) == 50
        assert all(len(s) == len("2026-01-01T00:00:00.000000Z") for s in stamps)

    def test_large_details_are_replaced_by_their_hash(self):
        from domain.activity import ActivityContext, build_activity_row

        row = build_activity_row(
            ActivityContext(stamp={}),
            tenant_id=T,
            entity_id="e1",
            kind="metadata.written",
            details={"v": "x" * 70_000},
        )
        assert row["details"]["truncated"] is True and len(row["details"]["sha256"]) == 64

    def test_unknown_kind_is_refused(self):
        from domain.activity import ActivityContext, build_activity_row

        with pytest.raises(ValueError):
            build_activity_row(ActivityContext(stamp={}), tenant_id=T, entity_id="e1", kind="nope")

    @pytest.mark.parametrize(
        "stamp,expected",
        [
            ({"origin": "user", "actor": {"kind": "user", "id": "u"}}, {"type": "user", "id": "u"}),
            (
                {"origin": "user", "actor": {"kind": "api_key", "id": "k"}},
                {"type": "api_key", "id": "k"},
            ),
            (
                {"origin": "system", "actor": {"kind": "service", "id": "s"}},
                {"type": "service", "id": "s"},
            ),
            (
                {"origin": "pipeline", "actor": {"kind": "pipeline", "id": "p"}},
                {"type": "pipeline", "id": "p"},
            ),
            (None, {"type": "system", "id": "unknown"}),
        ],
    )
    def test_actor_comes_from_the_stamp(self, stamp, expected):
        from domain.activity import actor_from_stamp

        assert actor_from_stamp(stamp) == expected

    def test_changed_fields_ignore_bookkeeping(self):
        from domain.activity import changed_fields

        assert changed_fields(
            {"name": "a", "updated_at": 1}, {"name": "b", "updated_at": 2, "x": 1}
        ) == ["name", "x"]
