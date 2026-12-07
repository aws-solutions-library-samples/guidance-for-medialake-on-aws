"""What the provenance copies on entity rows may and may not hold.

* Activity, ``CORE`` and ``CORE#V#`` never store raw prompt text; the prompt's
  identity (id, length) and any Prompt Service snapshot survive.
* A write made inside a batch also writes this entity's ``RUN#{batchId}`` copy,
  once, insert-only.
"""

from __future__ import annotations

import json

import pytest
from moto import mock_aws

from shared_utilities import entity_keys as keys
from shared_utilities import provenance as prov
from tests._support.entity_tables import create_entity_tables, partition

T = "tenant-a"
SECRET = "the secret words of a prompt"


def _stamp() -> dict:
    inline = prov.inline_prompt(SECRET)
    return {
        "origin": "pipeline",
        "actor": {"kind": "service", "id": "svc"},
        "contributions": [
            {
                "kind": "generation",
                "inlinePrompt": inline,
                "prompt": {"id": "prm-1", "version": 3, "name": "Describe"},
            }
        ],
    }


def _ctx(**kw):
    from domain.activity import ActivityContext

    return ActivityContext(stamp=_stamp(), **kw)


@pytest.fixture()
def tables(monkeypatch):
    from infra import entity_writes, repositories

    with mock_aws():
        monkeypatch.setattr(repositories, "_dynamodb_resource", None)
        monkeypatch.setattr(repositories, "_dynamodb_client", None)
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        yield create_entity_tables(monkeypatch)


@pytest.fixture()
def repo(tables):
    from infra.repositories import EntityRepository

    return EntityRepository()


def _create(repo, entity_id, ctx, **extra):
    return repo.create(
        {"tenant_id": T, "entity_id": entity_id, "entity_type_id": "person", "name": entity_id}
        | extra,
        ctx=ctx,
        if_absent=True,
    )


def _rows(tables, entity_id):
    return partition(tables.data, keys.entity_pk(T, entity_id))


class TestRedactStamp:
    def test_removes_text_everywhere_and_keeps_identity(self):
        from domain.activity import redact_stamp

        redacted = redact_stamp(_stamp())
        inline = redacted["contributions"][0]["inlinePrompt"]
        assert "text" not in inline
        assert inline["id"].startswith("sha256:") and inline["length"] == len(SECRET)
        assert redacted["contributions"][0]["prompt"] == {
            "id": "prm-1",
            "version": 3,
            "name": "Describe",
        }
        assert SECRET not in json.dumps(redacted)

    def test_does_not_mutate_its_input_and_is_idempotent(self):
        from domain.activity import redact_stamp

        original = _stamp()
        once = redact_stamp(original)
        assert original["contributions"][0]["inlinePrompt"]["text"] == SECRET
        assert redact_stamp(once) == once

    @pytest.mark.parametrize("stamp", [None, {}, {"contributions": []}, "x", 3])
    def test_tolerates_stamps_without_prompts(self, stamp):
        from domain.activity import redact_stamp

        assert redact_stamp(stamp) == stamp

    def test_finds_a_prompt_at_any_depth(self):
        from domain.activity import redact_stamp

        nested = {"a": [{"b": {"inlinePrompt": {"id": "sha256:x", "text": SECRET}}}]}
        assert SECRET not in json.dumps(redact_stamp(nested))


class TestNoRawPromptText:
    def test_create_stores_none_in_activity_core_or_snapshot(self, repo, tables):
        _create(repo, "e1", _ctx())
        rows = _rows(tables, "e1")
        kinds = {r["SK"].split("#")[0] + ("#V" if "#V#" in r["SK"] else "") for r in rows}
        assert {"CORE", "CORE#V", "ACT"} <= kinds
        for row in rows:
            assert SECRET not in json.dumps(row, default=str), row["SK"]
        core = next(r for r in rows if r["SK"] == "CORE")
        assert core["provenance"]["contributions"][0]["inlinePrompt"]["length"] == len(SECRET)
        assert core["provenance"]["contributions"][0]["prompt"]["id"] == "prm-1"

    def test_a_later_core_update_and_its_snapshot_stay_clean(self, repo, tables):
        _create(repo, "e1", _ctx())
        repo.update(T, "e1", {"name": "renamed", "provenance": _stamp()}, ctx=_ctx())
        rows = _rows(tables, "e1")
        assert len([r for r in rows if r["SK"].startswith("CORE#V#")]) == 2
        for row in rows:
            assert SECRET not in json.dumps(row, default=str), row["SK"]

    def test_a_legacy_core_holding_text_is_cleaned_by_the_next_snapshot(self, repo, tables):
        _create(repo, "e1", _ctx())
        tables.data.update_item(
            Key={"PK": keys.entity_pk(T, "e1"), "SK": "CORE"},
            UpdateExpression="SET provenance = :p",
            ExpressionAttributeValues={":p": _stamp()},
        )
        repo.update(T, "e1", {"name": "renamed"}, ctx=_ctx())
        snapshot = next(r for r in _rows(tables, "e1") if r["SK"] == "CORE#V#000000000002")
        assert SECRET not in json.dumps(snapshot, default=str)

    def test_the_activity_view_of_the_row_has_no_text(self, repo, tables):
        _create(repo, "e1", _ctx())
        act = next(r for r in _rows(tables, "e1") if r["SK"].startswith("ACT#"))
        assert "text" not in act["provenance"]["contributions"][0]["inlinePrompt"]


class TestRunCopies:
    def _batch_ctx(self, batch_id="batch-1", sequence=0, run_id=None):
        return _ctx(batch_id=batch_id, batch_sequence=sequence, run_id=run_id)

    def test_a_batch_write_adds_one_run_row_per_touched_entity(self, repo, tables):
        _create(repo, "e1", _ctx())
        _create(repo, "e2", _ctx())
        repo.create_relationship(
            T,
            relationship_id="r1",
            relationship_type="knows",
            source_id="e1",
            source_type="person",
            target_id="e2",
            target_type="person",
            metadata={},
            ctx=self._batch_ctx(run_id="run-9"),
        )
        for entity_id in ("e1", "e2"):
            (run,) = [r for r in _rows(tables, entity_id) if r["SK"].startswith("RUN#")]
            assert run["SK"] == keys.run_sk("batch-1")
            assert run["batch_id"] == "batch-1" and run["run_id"] == "run-9"
            assert run["provenance"]["actor"]["id"] == "svc"
            assert SECRET not in json.dumps(run, default=str)

    def test_a_second_operation_in_the_batch_does_not_overwrite_or_fail(self, repo, tables):
        first = self._batch_ctx(sequence=0)
        _create(repo, "e1", first)
        second = self._batch_ctx(sequence=1)
        repo.update(T, "e1", {"name": "again"}, ctx=second)
        (run,) = [r for r in _rows(tables, "e1") if r["SK"].startswith("RUN#")]
        assert run["first_operation_id"] == first.operation_id
        assert run["recorded_at"] == first.occurred_at

    def test_two_batches_get_two_rows(self, repo, tables):
        _create(repo, "e1", self._batch_ctx("batch-a"))
        repo.update(T, "e1", {"name": "x"}, ctx=self._batch_ctx("batch-b"))
        sks = sorted(r["SK"] for r in _rows(tables, "e1") if r["SK"].startswith("RUN#"))
        assert sks == [keys.run_sk("batch-a"), keys.run_sk("batch-b")]

    def test_a_write_outside_a_batch_has_no_run_row(self, repo, tables):
        _create(repo, "e1", _ctx())
        repo.update(T, "e1", {"name": "x"}, ctx=_ctx())
        assert not [r for r in _rows(tables, "e1") if r["SK"].startswith("RUN#")]

    def test_a_refused_write_leaves_no_run_row(self, repo, tables):
        from domain.write_errors import EntityWriteError

        _create(repo, "e1", _ctx(), status="deleted")
        with pytest.raises(EntityWriteError):
            repo.update(T, "e1", {"name": "x"}, ctx=self._batch_ctx())
        assert not [r for r in _rows(tables, "e1") if r["SK"].startswith("RUN#")]

    def test_one_write_with_two_activities_for_an_entity_adds_the_row_once(self, tables):
        from infra.entity_writes import EntityWrite

        _create_core = EntityWrite(T, self._batch_ctx())
        _create_core.create_core({"entity_id": "e1", "tenant_id": T, "status": "active"})
        _create_core.activity("e1", "entity.created", core_version=1)
        _create_core.activity("e1", "entity.updated", ctx=self._batch_ctx("batch-1", 1))
        _create_core.commit()
        assert len([r for r in _rows(tables, "e1") if r["SK"].startswith("RUN#")]) == 1
