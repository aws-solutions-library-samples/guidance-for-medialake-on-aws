"""Tests for the archive-before-delete cold lifecycle.

The four-step ordering itself is tested in
``layers/shared-utilities/tests/test_archival.py``. What is tested here is the
part the pipelines domain still owns: the natural key, the cold-row projection,
which rows are indexed, and that a cold-tier failure leaves the warm document
alone.
"""

from __future__ import annotations

import pytest

from pipelines.workers.execution_archiver.handler import (
    COLD_COLUMN_TYPES,
    COLD_KEY_COLUMNS,
    cold_row,
    is_step_row,
    natural_key,
    process_stream_record,
)
from shared_utilities.archival import ArchivalError
from shared_utilities.cold_store import ColdRecordWriter


class _FakeCold:
    """Structural stand-in for the shared ``ColdStore`` — ``merge(row)``."""

    def __init__(self, fail: bool = False) -> None:
        self.merged: list[dict] = []
        self.fail = fail

    def merge(self, record) -> None:
        if self.fail:
            raise RuntimeError("cold store down")
        self.merged.append(record)


class _FakeOS:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def delete(self, index, id, ignore=None) -> None:  # noqa: A002
        self.deleted.append(id)


def _remove_record(sk: str, image: dict) -> dict:
    old_image = {k: {"S": str(v)} for k, v in image.items()}
    return {
        "eventName": "REMOVE",
        "dynamodb": {
            "Keys": {"SK": {"S": sk}},
            "OldImage": old_image,
            "SequenceNumber": "1",
        },
    }


def test_fake_cold_satisfies_the_shared_contract() -> None:
    # The double is only meaningful if it is the same shape as the real adapter.
    #
    # ColdRecordWriter, not the fuller ColdStore: this archiver runs on TTL expiry
    # through shared_utilities.archival, which calls merge and nothing else. Asserting
    # against the batch protocol would force this fake to grow a merge_batch it never
    # calls — a conformance guarantee over methods the code does not use.
    assert isinstance(_FakeCold(), ColdRecordWriter)


class TestNaturalKey:
    def test_a_parent_execution_row_key(self) -> None:
        key = natural_key({"tenant_id": "t1", "execution_id": "e1"})
        assert key == {"tenant_id": "t1", "execution_id": "e1", "row_key": "EXEC#"}

    def test_step_key_carries_step_and_attempt(self) -> None:
        key = natural_key(
            {
                "tenant_id": "t1",
                "execution_id": "e1",
                "type": "STEP_EXECUTION",
                "step_name": "s1",
                "attempt": 2,
            }
        )
        assert key == {"tenant_id": "t1", "execution_id": "e1", "row_key": "STEP#s1#2"}

    def test_key_columns_match_the_declared_predicate(self) -> None:
        assert set(natural_key({"tenant_id": "t1", "execution_id": "e1"})) == set(COLD_KEY_COLUMNS)

    def test_no_key_value_is_ever_empty(self) -> None:
        """REGRESSION. The original key was ``(tenant_id, execution_id, step_name,
        epoch)`` with the last two empty on a parent row. That could never be
        written: Athena's ``ExecutionParameters`` rejects a zero-length value, so
        every parent-execution archive failed at runtime. No unit test saw it
        because they all substituted a fake cold store.
        """
        for item in (
            {"tenant_id": "t1", "execution_id": "e1"},
            {"tenant_id": "t1", "execution_id": "e1", "type": "STEP_EXECUTION", "step_name": "s"},
        ):
            for column, value in natural_key(item).items():
                assert value != "", f"{column} is empty and cannot be bound"

    def test_a_step_cannot_collide_with_its_parent(self) -> None:
        parent = natural_key({"tenant_id": "t1", "execution_id": "e1"})
        step = natural_key(
            {"tenant_id": "t1", "execution_id": "e1", "type": "STEP_EXECUTION", "step_name": "s1"}
        )
        assert parent != step

    def test_a_step_named_like_the_parent_sentinel_still_does_not_collide(self) -> None:
        """The parent discriminator carries a '#', which a bare step name cannot
        reproduce through the STEP# prefix."""
        step = natural_key(
            {
                "tenant_id": "t1",
                "execution_id": "e1",
                "type": "STEP_EXECUTION",
                "step_name": "EXEC#",
            }
        )
        assert step["row_key"] != "EXEC#"

    def test_the_real_adapter_accepts_a_parent_execution_row(self) -> None:
        """Constructs the ACTUAL shared adapter with this domain's declarations and
        pushes a parent-execution row through it. This is the check that closes
        the gap between the handler's unit tests and a deploy."""
        from shared_utilities.cold_store import AthenaIcebergColdStore

        captured: list[tuple] = []

        class _Athena:
            def start_query_execution(self, *, QueryString, WorkGroup):  # noqa: N803
                # No ExecutionParameters: values are rendered as validated
                # inline literals now (an Athena `?` is EVALUATED, not bound),
                # so a store still passing the argument would TypeError here.
                captured.append((QueryString,))
                return {"QueryExecutionId": "q-1"}

            def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
                return {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}}

        store = AthenaIcebergColdStore(
            database="ml_test_pipelines_exec",
            table="executions",
            workgroup="wg",
            column_types=COLD_COLUMN_TYPES,
            key_columns=COLD_KEY_COLUMNS,
            athena_client=_Athena(),
            poll_interval_s=0,
        )
        store.merge(cold_row({"tenant_id": "t1", "execution_id": "e1", "status": "COMPLETED"}))
        store.merge(
            cold_row(
                {
                    "tenant_id": "t1",
                    "execution_id": "e1",
                    "type": "STEP_EXECUTION",
                    "step_name": "s1",
                    "attempt": 0,
                }
            )
        )
        assert len(captured) == 2


class TestColdRow:
    def test_projects_declared_columns_only(self) -> None:
        row = cold_row(
            {
                "tenant_id": "t1",
                "execution_id": "e1",
                "status": "COMPLETED",
                "duration_ms": 1234,
                "not_a_cold_column": "dropped",
            }
        )
        assert row["status"] == "COMPLETED"
        assert row["duration_ms"] == 1234
        assert "not_a_cold_column" not in row

    def test_absent_optional_columns_are_omitted_not_nulled(self) -> None:
        # The adapter writes only the columns present, so an added field cannot
        # break the write before the Iceberg table has the column.
        row = cold_row({"tenant_id": "t1", "execution_id": "e1"})
        assert "pipeline_name" not in row
        assert row == {"tenant_id": "t1", "execution_id": "e1", "row_key": "EXEC#"}


class TestArchiveBeforeDelete:
    def test_the_warm_target_is_the_playback_state_alias(self) -> None:
        """REGRESSION. It used to delete from ``ml-pipeline-executions``, an index
        the Playback refactor removed wholesale along with its FGAC pattern — so the
        delete failed with "no permissions for [indices:data/write/delete]", a
        permission error for an index that no longer exists.

        The warm tier is the state alias the dispatcher writes, keyed by execution
        id, so archiver and dispatcher agree on what the warm copy is.
        """
        from pipelines.infra.playback_mappings import STATE_WRITE_ALIAS
        from pipelines.workers.execution_archiver.handler import INDEX_NAME

        assert INDEX_NAME == STATE_WRITE_ALIAS

    def test_execution_archived_then_os_deleted(self) -> None:
        cold, os_client = _FakeCold(), _FakeOS()
        pointers: list[dict] = []
        rec = _remove_record("EXEC#e1", {"tenant_id": "t1", "execution_id": "e1"})

        archived = process_stream_record(
            rec,
            cold_store=cold,
            os_client=os_client,
            write_cold_pointer=lambda r, k: pointers.append(k),
        )
        assert archived is True
        assert cold.merged == [
            {"tenant_id": "t1", "execution_id": "e1", "row_key": "EXEC#"}
        ]  # (1) archived, shaped to the cold columns
        assert pointers == [
            {"tenant_id": "t1", "execution_id": "e1", "row_key": "EXEC#"}
        ]  # (3) cold-pointer
        assert os_client.deleted == ["e1"]  # (4) OS doc deleted last

    def test_archive_failure_leaves_os_doc(self) -> None:
        cold, os_client = _FakeCold(fail=True), _FakeOS()
        rec = _remove_record("EXEC#e1", {"tenant_id": "t1", "execution_id": "e1"})

        with pytest.raises(ArchivalError):
            process_stream_record(
                rec, cold_store=cold, os_client=os_client, write_cold_pointer=lambda r, k: None
            )
        # OS doc must NOT be deleted when archival fails (lossless guarantee).
        assert os_client.deleted == []

    def test_pointer_failure_also_leaves_os_doc(self) -> None:
        # Deleting the warm doc after a failed pointer write would leave the cold
        # row unreachable by direct reference — the record would exist but be
        # invisible to the application.
        cold, os_client = _FakeCold(), _FakeOS()
        rec = _remove_record("EXEC#e1", {"tenant_id": "t1", "execution_id": "e1"})

        def _explode(record, key) -> None:
            raise RuntimeError("pointer table throttled")

        with pytest.raises(ArchivalError):
            process_stream_record(
                rec, cold_store=cold, os_client=os_client, write_cold_pointer=_explode
            )
        assert len(cold.merged) == 1  # cold row landed; retry re-MERGEs harmlessly
        assert os_client.deleted == []

    def test_step_row_archived_without_os_delete_or_pointer(self) -> None:
        cold, os_client = _FakeCold(), _FakeOS()
        pointers: list[dict] = []
        rec = _remove_record(
            "EXEC#e1#STEP#s1#ATTEMPT#0",
            {
                "tenant_id": "t1",
                "execution_id": "e1",
                "type": "STEP_EXECUTION",
                "step_name": "s1",
                "attempt": 0,
            },
        )
        process_stream_record(
            rec,
            cold_store=cold,
            os_client=os_client,
            write_cold_pointer=lambda r, k: pointers.append(k),
        )
        assert cold.merged == [
            {
                "tenant_id": "t1",
                "execution_id": "e1",
                "row_key": "STEP#s1#0",
                "type": "STEP_EXECUTION",
                "step_name": "s1",
                "epoch": "0",
            }
        ]  # step archived under its own key, so it cannot collide with the parent
        assert pointers == []  # no cold-pointer for step rows
        assert os_client.deleted == []  # step rows are not indexed → no OS delete

    def test_redelivered_remove_merges_the_same_key(self) -> None:
        # At-least-once delivery: the second pass must produce an identical key so
        # the MERGE updates in place rather than appending a duplicate cold row.
        cold, os_client = _FakeCold(), _FakeOS()
        rec = _remove_record("EXEC#e1", {"tenant_id": "t1", "execution_id": "e1"})
        for _ in range(2):
            process_stream_record(
                rec, cold_store=cold, os_client=os_client, write_cold_pointer=lambda r, k: None
            )
        assert cold.merged[0] == cold.merged[1]

    def test_remove_without_old_image_is_not_archived(self) -> None:
        # Nothing to archive and nothing to delete: without OLD_IMAGE the record
        # is already gone, so deleting the warm doc would destroy the last copy.
        cold, os_client = _FakeCold(), _FakeOS()
        rec = {
            "eventName": "REMOVE",
            "dynamodb": {"Keys": {"SK": {"S": "EXEC#e1"}}, "SequenceNumber": "1"},
        }
        assert (
            process_stream_record(
                rec, cold_store=cold, os_client=os_client, write_cold_pointer=lambda r, k: None
            )
            is False
        )
        assert cold.merged == []
        assert os_client.deleted == []

    def test_non_remove_ignored(self) -> None:
        cold, os_client = _FakeCold(), _FakeOS()
        rec = {"eventName": "INSERT", "dynamodb": {"Keys": {"SK": {"S": "EXEC#e1"}}}}
        assert (
            process_stream_record(
                rec, cold_store=cold, os_client=os_client, write_cold_pointer=lambda r, k: None
            )
            is False
        )
        assert cold.merged == []


class TestOneRuleDecidesWhatAStepRowIs:
    """``natural_key`` and ``cold_row`` used to decide this independently, with
    two spellings of the rule, and they disagreed for a record carrying an
    explicit ``step_name: None`` — ``str(item.get("step_name", ""))`` returns the
    TRUTHY string ``"None"`` for that, because ``get``'s default only applies to a
    MISSING key. The key became ``STEP#None#0`` while ``cold_row`` treated the
    same record as a parent, so the execution's real ``EXEC#`` row was never
    written and the execution had no row in the cold tier at all."""

    PARENT_WITH_EXPLICIT_NULL = {
        "tenant_id": "t1",
        "execution_id": "e1",
        "type": "EXECUTION",
        "step_name": None,
    }

    def test_an_explicit_null_step_name_is_still_a_parent_row(self) -> None:
        assert natural_key(self.PARENT_WITH_EXPLICIT_NULL)["row_key"] == "EXEC#"

    def test_it_does_not_become_a_fabricated_step(self) -> None:
        assert natural_key(self.PARENT_WITH_EXPLICIT_NULL)["row_key"] != "STEP#None#0"

    def test_the_columns_agree_with_the_key(self) -> None:
        # The disagreement was the defect, so this is the assertion that matters:
        # whatever decides the key must decide the columns. An absent-or-empty
        # step_name is what the adapter omits from the MERGE; a NAMED one on a
        # parent row is the corruption.
        row = cold_row(self.PARENT_WITH_EXPLICIT_NULL)
        assert row["row_key"] == "EXEC#"
        assert not row.get("step_name")

    def test_a_real_step_still_carries_its_queryable_columns(self) -> None:
        row = cold_row(
            {
                "tenant_id": "t1",
                "execution_id": "e1",
                "type": "STEP_EXECUTION",
                "step_name": "s1",
                "attempt": 2,
            }
        )
        assert row["row_key"] == "STEP#s1#2"
        assert row["step_name"] == "s1"
        assert row["epoch"] == "2"

    def test_a_step_identified_only_by_its_name_is_still_a_step(self) -> None:
        # No `type`, but a step name — both sides must read that the same way.
        record = {"tenant_id": "t1", "execution_id": "e1", "step_name": "s9"}
        assert is_step_row(record) is True
        assert natural_key(record)["row_key"] == "STEP#s9#0"
        assert cold_row(record)["step_name"] == "s9"

    def test_the_predicate_and_the_key_cannot_disagree(self) -> None:
        for record in (
            {"tenant_id": "t1", "execution_id": "e1"},
            self.PARENT_WITH_EXPLICIT_NULL,
            {"tenant_id": "t1", "execution_id": "e1", "step_name": ""},
            {"tenant_id": "t1", "execution_id": "e1", "step_name": "s1"},
            {"tenant_id": "t1", "execution_id": "e1", "type": "STEP_EXECUTION"},
        ):
            keyed_as_step = natural_key(record)["row_key"] != "EXEC#"
            assert is_step_row(record) is keyed_as_step, record
