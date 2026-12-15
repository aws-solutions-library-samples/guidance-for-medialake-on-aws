"""The saved-match worker's message handling: parsing, partial batch failures and metrics."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from workers.saved_match import handler as worker
from workers.saved_match import logic

from tests.search.workers.saved_match_world import R1, T

pytest_plugins = ["tests._support.document_events"]


def _detail(**over):
    return {"tenant_id": T, "kind": "asset", "id": "a1", "docSeq": 3, **over}


class TestParsing:
    def test_an_indexed_event(self):
        event = logic.parse_event("DocumentIndexed", _detail())
        assert (event.tenant_id, event.kind, event.id, event.doc_seq, event.deleted) == (
            T,
            "asset",
            "a1",
            3,
            False,
        )

    def test_a_deleted_event(self):
        assert logic.parse_event("DocumentDeleted", _detail()).deleted is True

    def test_the_events_own_timestamp_is_read(self):
        stamp = datetime(2026, 1, 1, tzinfo=UTC).isoformat().replace("+00:00", "Z")
        event = logic.parse_event("DocumentIndexed", _detail(timestamp=stamp))
        assert event.emitted_at == datetime(2026, 1, 1, tzinfo=UTC).timestamp()

    def test_unknown_fields_are_tolerated(self):
        logic.parse_event("DocumentIndexed", _detail(future="x"))

    @pytest.mark.parametrize(
        "detail_type, detail",
        [
            ("SomethingElse", _detail()),
            ("DocumentIndexed", None),
            ("DocumentIndexed", "text"),
            ("DocumentIndexed", {"kind": "asset", "id": "a", "docSeq": 1}),
            ("DocumentIndexed", {"tenant_id": T, "id": "a", "docSeq": 1}),
            ("DocumentIndexed", {"tenant_id": T, "kind": "asset", "docSeq": 1}),
            ("DocumentIndexed", {"tenant_id": T, "kind": "asset", "id": "a"}),
            ("DocumentIndexed", _detail(docSeq=-1)),
            ("DocumentIndexed", _detail(docSeq="3")),
            ("DocumentIndexed", _detail(docSeq=True)),
            ("DocumentIndexed", _detail(tenant_id="tnt_1")),
        ],
    )
    def test_a_malformed_event_is_refused(self, detail_type, detail):
        with pytest.raises(logic.MalformedEvent):
            logic.parse_event(detail_type, detail)

    def test_the_contract_fixtures_parse(self):
        from tests._support import lifecycle_contract as contract

        for name, deleted in (("document-indexed", False), ("document-deleted", True)):
            fixture = contract.valid(name)
            event = logic.parse_event(fixture["detail-type"], {**fixture["detail"], "tenant_id": T})
            assert event.deleted is deleted


def _sqs(detail_type, detail, message_id):
    body = {"detail-type": detail_type, "source": "media-lake.assets", "detail": detail}
    return {"messageId": message_id, "body": json.dumps(body)}


class TestHandler:
    @pytest.fixture(autouse=True)
    def _wire(self, world, monkeypatch):
        monkeypatch.setattr(worker, "_client", lambda: world.os)
        monkeypatch.setattr(logic.time, "sleep", lambda _s: None)
        self.added: list[tuple[str, float]] = []
        monkeypatch.setattr(
            worker.metrics,
            "add_metric",
            lambda name, unit, value: self.added.append((name, value)),
        )
        self.world = world
        self.context = SimpleNamespace(
            function_name="evaluate-saved-matches",
            memory_limit_in_mb=128,
            invoked_function_arn="arn:aws:lambda:us-east-1:000000000000:function:f",
            aws_request_id="req",
        )

    def _invoke(self, *records):
        return worker.handler({"Records": list(records)}, self.context)

    def _metric(self, name):
        return [v for n, v in self.added if n == name]

    def test_a_batch_reports_only_the_records_that_failed(self, published):
        self.world.register(T, R1, lambda d: True)
        self.world.os.put(T, "asset", "a1", 1)
        good = _sqs("DocumentIndexed", _detail(docSeq=1), "good")
        malformed = _sqs("DocumentIndexed", {"kind": "asset"}, "malformed")
        garbage = {"messageId": "garbage", "body": "not json"}

        response = self._invoke(good, malformed, garbage)

        assert response == {
            "batchItemFailures": [
                {"itemIdentifier": "malformed"},
                {"itemIdentifier": "garbage"},
            ]
        }
        assert len(published) == 1
        assert self._metric("SavedMatchEventFailed") == [1, 1]

    def test_a_retryable_failure_is_reported_and_the_rest_of_the_batch_goes_on(self, published):
        self.world.register(T, R1, lambda d: True)
        self.world.os.put(T, "asset", "a1", 1)
        self.world.os.put(T, "asset", "a2", 1)
        # a1's index copy is older than its event; a2 is fine.
        stale = _sqs("DocumentIndexed", _detail(docSeq=4), "stale")
        fine = _sqs("DocumentIndexed", _detail(id="a2", docSeq=1), "fine")

        response = self._invoke(stale, fine)

        assert response == {"batchItemFailures": [{"itemIdentifier": "stale"}]}
        assert [e["detail"]["document_id"] for e in published] == ["a2"]

    def test_metrics_count_evaluations_hits_misses_and_lag(self, published):
        self.world.register(T, R1, lambda d: d.get("tags") == ["x"])
        self.world.os.put(T, "asset", "a1", 1, tags=["x"])
        stamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        self._invoke(_sqs("DocumentIndexed", _detail(docSeq=1, timestamp=stamp), "m1"))
        self.world.os.put(T, "asset", "a1", 2, tags=[])
        self._invoke(_sqs("DocumentIndexed", _detail(docSeq=2, timestamp=stamp), "m2"))

        assert self._metric("SavedMatchEvaluations") == [1, 1]
        assert self._metric("SavedMatchHits") == [1]
        assert self._metric("SavedMatchMisses") == [1]
        lags = self._metric("SavedMatchLagSeconds")
        assert len(lags) == 2 and all(0 <= v < 60 for v in lags)

    def test_a_skipped_event_is_counted_as_skipped_not_evaluated(self, published):
        self._invoke(_sqs("DocumentIndexed", _detail(), "m1"))
        assert self._metric("SavedMatchSkipped") == [1]
        assert self._metric("SavedMatchEvaluations") == []

    def test_a_delete_counts_its_misses(self, published):
        self.world.register(T, R1, lambda d: True)
        self.world.os.put(T, "asset", "a1", 1)
        self._invoke(_sqs("DocumentIndexed", _detail(docSeq=1), "m1"))
        self._invoke(_sqs("DocumentDeleted", _detail(docSeq=2), "m2"))
        assert self._metric("SavedMatchMisses") == [1]
        assert self._metric("SavedMatchEvaluations") == [1]
