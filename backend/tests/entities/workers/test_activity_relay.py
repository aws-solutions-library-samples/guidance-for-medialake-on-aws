"""Activity relay: outbox delivery to events and the Activity index."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from moto import mock_aws

from shared_utilities import entity_keys as ek
from tests._support.entity_tables import create_entity_tables, partition

T = "tenant-a"


@dataclass
class _Evt:
    entity_id: str
    source: str = field(default="media-lake.entities")
    detail_type: str = field(default="EntityUpdated")


@pytest.fixture()
def tables(monkeypatch):
    from infra import entity_writes

    with mock_aws():
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        yield create_entity_tables(monkeypatch)


def _ctx(occurred_at: str | None = None):
    from domain.activity import ActivityContext

    kwargs = {"occurred_at": occurred_at} if occurred_at else {}
    return ActivityContext(
        stamp={"origin": "user", "actor": {"kind": "user", "id": "u1"}}, **kwargs
    )


def _commit(entity_id: str, *, events=None, occurred_at: str | None = None):
    from infra.entity_writes import EntityWrite

    w = EntityWrite(T, _ctx(occurred_at))
    w.create_core({"entity_id": entity_id, "tenant_id": T, "status": "active"})
    w.activity(entity_id, "entity.created", core_version=1, events=events)
    return w.commit()[0]


def _acts(tables, entity_id):
    return [
        r for r in partition(tables.data, ek.entity_pk(T, entity_id)) if r["SK"].startswith("ACT#")
    ]


class _Recorder:
    def __init__(self, tables, *, publish_ok=True, index_ok=True):
        from workers.activity_relay.logic import Sinks

        self.published: list[dict] = []
        self.indexed: list[dict] = []
        self.publish_ok = publish_ok
        self.index_ok = index_ok
        self.sinks = Sinks(publish=self._publish, index=self._index, table=tables.data)

    def _publish(self, entries):
        self.published.extend(entries)
        return [self.publish_ok] * len(entries)

    def _index(self, rows):
        self.indexed.extend(rows)
        return [self.index_ok] * len(rows)


class TestOutbox:
    def test_primary_rows_carry_their_events_and_pend_both_sinks(self, tables):
        row = _commit("e1", events=[_Evt("e1"), _Evt("e1")])
        (stored,) = _acts(tables, "e1")
        assert [json.loads(e["detail"])["event_id"] for e in stored["events"]] == [
            row["operation_id"],
            f"{row['operation_id']}.e1",
        ]
        assert stored["RELAY_EVENT_PK"].startswith("RELAY#event#")
        assert stored["RELAY_INDEX_PK"].startswith("RELAY#index#")

    def test_rows_without_events_pend_only_the_index(self, tables):
        _commit("e1")
        (stored,) = _acts(tables, "e1")
        assert "RELAY_EVENT_PK" not in stored and "events" not in stored

    def test_a_mirror_row_cannot_carry_events(self, tables):
        from infra.entity_writes import EntityWrite

        w = EntityWrite(T, _ctx())
        with pytest.raises(ValueError):
            w.activity("e1", "relationship.added", role="mirror", events=[_Evt("e1")])

    def test_an_oversized_event_is_refused_before_commit(self, tables):
        from domain.write_errors import EntityWriteError

        @dataclass
        class Big:
            blob: str
            source: str = "s"
            detail_type: str = "d"

        with pytest.raises(EntityWriteError) as info:
            _commit("e1", events=[Big("x" * 200_000)])
        assert info.value.code == "ENTITY_TOO_LARGE"
        assert not partition(tables.data, ek.entity_pk(T, "e1"))


class TestDeliver:
    def test_success_clears_both_sinks(self, tables):
        from workers.activity_relay.logic import deliver

        _commit("e1", events=[_Evt("e1")])
        rec = _Recorder(tables)
        assert deliver(_acts(tables, "e1"), rec.sinks) == []
        assert len(rec.published) == 1 and len(rec.indexed) == 1
        (stored,) = _acts(tables, "e1")
        assert not any(k.startswith("RELAY_") for k in stored)

    def test_a_failed_sink_stays_pending_without_blocking_the_other(self, tables):
        from workers.activity_relay.logic import deliver

        _commit("e1", events=[_Evt("e1")])
        rec = _Recorder(tables, index_ok=False)
        assert len(deliver(_acts(tables, "e1"), rec.sinks)) == 1
        (stored,) = _acts(tables, "e1")
        assert "RELAY_EVENT_PK" not in stored  # published, cleared
        assert "RELAY_INDEX_PK" in stored  # still pending
        # A redelivery repeats only the failed sink.
        rec2 = _Recorder(tables)
        deliver(_acts(tables, "e1"), rec2.sinks)
        assert rec2.published == [] and len(rec2.indexed) == 1

    def test_an_index_outage_does_not_stop_events(self, tables):
        from workers.activity_relay.logic import Sinks, deliver

        _commit("e1", events=[_Evt("e1")])
        published = []

        def down(_rows):
            raise RuntimeError("opensearch down")

        sinks = Sinks(
            publish=lambda e: published.extend(e) or [True] * len(e), index=down, table=tables.data
        )
        assert len(deliver(_acts(tables, "e1"), sinks)) == 1
        assert len(published) == 1

    def test_a_row_is_failed_if_any_of_its_events_failed(self, tables):
        from workers.activity_relay.logic import Sinks, deliver

        _commit("e1", events=[_Evt("e1"), _Evt("e1")])
        sinks = Sinks(
            publish=lambda e: [True, False], index=lambda r: [True] * len(r), table=tables.data
        )
        assert len(deliver(_acts(tables, "e1"), sinks)) == 1
        assert "RELAY_EVENT_PK" in _acts(tables, "e1")[0]


class TestSweeper:
    def test_old_pending_rows_are_delivered_and_recent_ones_left_to_the_stream(self, tables):
        from workers.activity_relay import sweeper

        now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
        old = (now - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        fresh = (now - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        _commit("old", events=[_Evt("old")], occurred_at=old)
        _commit("fresh", events=[_Evt("fresh")], occurred_at=fresh)
        rec = _Recorder(tables)
        summary = sweeper.sweep(now=now, sinks=rec.sinks)
        # Delivering a row serves every sink it is pending, so the index pass finds
        # nothing left of the old row.
        assert summary["event"]["delivered"] == 1 and summary["index"]["pending"] == 0
        assert [r["entity_id"] for r in rec.indexed] == ["old"]
        assert "RELAY_INDEX_PK" in _acts(tables, "fresh")[0]
        assert not any(k.startswith("RELAY_") for k in _acts(tables, "old")[0])


class TestStreamHandler:
    def test_inserts_are_delivered_and_failures_reported_by_sequence(self, tables, monkeypatch):
        from boto3.dynamodb.types import TypeSerializer
        from workers.activity_relay import handler as relay_handler
        from workers.activity_relay import sinks as sinks_module

        _commit("e1", events=[_Evt("e1")])
        _commit("e2")
        rows = _acts(tables, "e1") + _acts(tables, "e2")
        ser = TypeSerializer().serialize
        records = [
            {
                "eventName": "INSERT",
                "dynamodb": {
                    "SequenceNumber": f"seq-{i}",
                    "NewImage": {k: ser(v) for k, v in r.items()},
                },
            }
            for i, r in enumerate(rows)
        ]
        records.append({"eventName": "MODIFY", "dynamodb": {"SequenceNumber": "seq-x"}})

        def index(rs):
            return [r["entity_id"] != "e2" for r in rs]

        from workers.activity_relay.logic import Sinks

        monkeypatch.setattr(
            sinks_module,
            "default_sinks",
            lambda: Sinks(publish=lambda e: [True] * len(e), index=index, table=tables.data),
        )
        from unittest.mock import MagicMock

        result = relay_handler.handler({"Records": records}, MagicMock())
        assert result == {"batchItemFailures": [{"itemIdentifier": "seq-1"}]}


def _stream_records(tables, entity_ids):
    from boto3.dynamodb.types import TypeSerializer

    ser = TypeSerializer().serialize
    rows = [r for e in entity_ids for r in _acts(tables, e)]
    return [
        {
            "eventName": "INSERT",
            "dynamodb": {
                "SequenceNumber": f"seq-{i}",
                "NewImage": {k: ser(v) for k, v in r.items()},
            },
        }
        for i, r in enumerate(rows)
    ]


class TestRelayFailureMetrics:
    """``ActivityRelayFailed`` stays the total; the split names the sink that failed."""

    def _run(self, tables, monkeypatch, *, publish_ok, index_ok, entity_ids=("e1",)):
        from unittest.mock import MagicMock

        from workers.activity_relay import handler as relay_handler
        from workers.activity_relay import sinks as sinks_module
        from workers.activity_relay.logic import Sinks

        for entity_id in entity_ids:
            _commit(entity_id, events=[_Evt(entity_id)])
        monkeypatch.setattr(
            sinks_module,
            "default_sinks",
            lambda: Sinks(
                publish=lambda e: [publish_ok] * len(e),
                index=lambda rs: [index_ok] * len(rs),
                table=tables.data,
            ),
        )
        fake = MagicMock()
        monkeypatch.setattr(relay_handler, "metrics", fake)
        relay_handler.handler({"Records": _stream_records(tables, entity_ids)}, MagicMock())
        return {c.kwargs["name"]: c.kwargs["value"] for c in fake.add_metric.call_args_list}

    def test_a_publish_failure_counts_in_the_total_and_the_publish_split(self, tables, monkeypatch):
        emitted = self._run(tables, monkeypatch, publish_ok=False, index_ok=True)
        assert emitted["ActivityRelayFailed"] == 1
        assert emitted["ActivityRelayPublishFailed"] == 1
        assert emitted["ActivityRelayIndexFailed"] == 0

    def test_an_index_failure_counts_in_the_total_and_the_index_split(self, tables, monkeypatch):
        emitted = self._run(tables, monkeypatch, publish_ok=True, index_ok=False)
        assert emitted["ActivityRelayFailed"] == 1
        assert emitted["ActivityRelayPublishFailed"] == 0
        assert emitted["ActivityRelayIndexFailed"] == 1

    def test_a_row_failing_both_sinks_is_one_in_the_total_and_one_in_each_split(
        self, tables, monkeypatch
    ):
        emitted = self._run(
            tables, monkeypatch, publish_ok=False, index_ok=False, entity_ids=("e1", "e2")
        )
        assert emitted["ActivityRelayFailed"] == 2
        assert emitted["ActivityRelayPublishFailed"] == 2
        assert emitted["ActivityRelayIndexFailed"] == 2

    def test_no_failure_metric_is_emitted_when_everything_is_delivered(self, tables, monkeypatch):
        emitted = self._run(tables, monkeypatch, publish_ok=True, index_ok=True)
        assert emitted == {"ActivityRelayed": 1}


class TestActivityDocument:
    def test_document_shape(self):
        from infra.activity_index import activity_document, doc_id

        row = {
            "tenant_id": T,
            "entity_id": "e1",
            "activity_id": "op-1#e1",
            "operation_id": "op-1",
            "kind": "relationship.added",
            "role": "primary",
            "occurred_at": "2026-01-01T00:00:00.000000Z",
            "actor": {"type": "user", "id": "u1"},
            "related": [{"kind": "entity", "id": "e2", "role": "target"}],
            "events": [{"source": "x"}],
            "PK": "p",
            "SK": "s",
        }
        doc = activity_document(row)
        assert doc["tenantId"] == T and doc["actorType"] == "user" and doc["relatedIds"] == ["e2"]
        assert "events" not in doc and "PK" not in doc
        assert doc_id("e1", "op-1#e1") == "e1:op-1#e1"


def test_entity_purged_deletes_the_activity_documents():
    from unittest.mock import MagicMock, patch

    from workers.activity_relay import purge

    with patch.object(purge.activity_index, "delete_entity_documents", return_value=3) as delete:
        out = purge.handler(
            {"detail-type": "EntityPurged", "detail": {"tenant_id": "t1", "entity_id": "e1"}},
            MagicMock(),
        )
    delete.assert_called_once_with("t1", "e1")
    assert out == {"entityId": "e1", "deleted": 3}
