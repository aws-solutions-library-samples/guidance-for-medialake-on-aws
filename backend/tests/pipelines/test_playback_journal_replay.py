"""Journal → event-stream replay tool tests.

The event-rebuild half of the recovery contract: OpenSearch is rebuildable
from the S3 journal — original timestamps and deterministic IDs verbatim,
distinct-event-id dedup (journal objects legitimately contain cross-batch
duplicates), create-only projection identical to the live writer's.
"""

from __future__ import annotations

import gzip
import json
from unittest.mock import MagicMock

import pytest

TENANT = "tenant-a"


def _event(event_id: str, **extra) -> dict:
    return {
        "schema_id": "ml.pipeline-execution-event",
        "schema_version": 1,
        "event_id": event_id,
        "event_type": "step.completed",
        "tenant_id": TENANT,
        "execution_id": "pipe-abc-0001",
        "redrive_epoch": 0,
        "event_producer": "sfn_events_ingest",
        "fact_origin": "sfn_history",
        "source": "sfn_history",
        "source_identity": "27",
        "timestamp_source": "sfn_history",
        "@timestamp": "2026-08-08T22:03:12.921Z",
        **extra,
    }


def _journal_key(batch: str, event_date: str = "2026-08-08", tenant: str = TENANT) -> str:
    return (
        f"playback-events/tenant_id={tenant}/event_date={event_date}/"
        f"source=sfn_history/shard=00/batch-{batch}.ndjson.gz"
    )


class FakeJournalS3:
    """In-memory S3 with the list_objects_v2/get_object surface the tool uses."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_batch(self, key: str, events: list[dict]) -> None:
        ndjson = "\n".join(json.dumps(e) for e in events) + "\n"
        self.objects[key] = gzip.compress(ndjson.encode())

    def list_objects_v2(self, **kwargs):
        prefix = kwargs.get("Prefix", "")
        keys = sorted(k for k in self.objects if k.startswith(prefix))
        return {
            "Contents": [{"Key": k} for k in keys],
            "IsTruncated": False,
        }

    def get_object(self, *, Bucket, Key):  # noqa: N803 — boto surface
        body = MagicMock()
        body.read.return_value = self.objects[Key]
        return {"Body": body}


def _bulk_response(statuses: list[int]) -> dict:
    return {"items": [{"create": {"status": s}} for s in statuses]}


def _replay(payload: dict, s3: FakeJournalS3, os_client: MagicMock) -> dict:
    from pipelines.workers.playback_journal_replay.handler import replay

    return replay(payload, bucket="journal-bucket", s3_client=s3, os_client=os_client)


class TestReplay:
    def test_replays_verbatim_with_create_only_and_original_fields(self):
        s3 = FakeJournalS3()
        s3.put_batch(_journal_key("001"), [_event("a" * 64), _event("b" * 64)])
        os_client = MagicMock()
        os_client.bulk.return_value = _bulk_response([201, 201])

        result = _replay({}, s3, os_client)

        assert result["objects_read"] == 1
        assert result["events_seen"] == 2
        assert result["distinct_event_ids"] == 2
        assert result["created"] == 2
        assert result["next_token"] is None

        body = os_client.bulk.call_args.kwargs["body"]
        lines = [json.loads(line) for line in body.strip().split("\n")]
        actions, docs = lines[::2], lines[1::2]
        # create-only, deterministic ids, live write alias by default.
        assert all("create" in a for a in actions)
        assert actions[0]["create"]["_index"] == "ml-pipeline-execution-events-write"
        # Original timestamps and order fields ride verbatim.
        assert docs[0]["@timestamp"] == "2026-08-08T22:03:12.921Z"
        assert docs[0]["event_producer"] == "sfn_events_ingest"

    def test_cross_batch_duplicates_dedup_by_distinct_event_id(self):
        """Journal objects legitimately contain cross-batch duplicates (a
        projection failure after a committed journal re-journals the batch)
        — the rebuild deduplicates by DISTINCT event id."""
        s3 = FakeJournalS3()
        s3.put_batch(_journal_key("001"), [_event("a" * 64), _event("b" * 64)])
        s3.put_batch(_journal_key("002"), [_event("b" * 64), _event("c" * 64)])
        os_client = MagicMock()
        os_client.bulk.return_value = _bulk_response([201, 201, 201])

        result = _replay({}, s3, os_client)

        assert result["events_seen"] == 4
        assert result["distinct_event_ids"] == 3
        assert result["created"] == 3
        body = os_client.bulk.call_args.kwargs["body"]
        assert body.count('"create"') == 3

    def test_scopes_by_tenant_and_date_range(self):
        s3 = FakeJournalS3()
        s3.put_batch(_journal_key("001", "2026-08-07"), [_event("a" * 64)])
        s3.put_batch(_journal_key("002", "2026-08-08"), [_event("b" * 64)])
        s3.put_batch(_journal_key("003", "2026-08-09"), [_event("c" * 64)])
        s3.put_batch(_journal_key("004", "2026-08-08", tenant="tenant-b"), [_event("d" * 64)])
        os_client = MagicMock()
        os_client.bulk.return_value = _bulk_response([201])

        result = _replay(
            {
                "tenant_id": TENANT,
                "event_date_from": "2026-08-08",
                "event_date_to": "2026-08-08",
            },
            s3,
            os_client,
        )
        assert result["objects_read"] == 1
        assert result["created"] == 1

    def test_replay_into_a_versioned_rebuild_target(self):
        s3 = FakeJournalS3()
        s3.put_batch(_journal_key("001"), [_event("a" * 64)])
        os_client = MagicMock()
        os_client.bulk.return_value = _bulk_response([201])

        result = _replay({"target_alias": "ml-pipeline-execution-events-000002"}, s3, os_client)
        assert result["target_alias"] == "ml-pipeline-execution-events-000002"
        body = os_client.bulk.call_args.kwargs["body"]
        assert json.loads(body.split("\n")[0])["create"]["_index"] == (
            "ml-pipeline-execution-events-000002"
        )

    def test_dry_run_scans_and_accounts_without_writing(self):
        s3 = FakeJournalS3()
        s3.put_batch(_journal_key("001"), [_event("a" * 64), _event("a" * 64)])
        os_client = MagicMock()

        result = _replay({"dry_run": True}, s3, os_client)

        assert result["dry_run"] is True
        assert result["events_seen"] == 2
        assert result["distinct_event_ids"] == 1
        assert result["created"] == 0
        os_client.bulk.assert_not_called()

    def test_replaying_into_the_live_stream_only_fills_holes(self):
        """Duplicates against the live stream are 409s — the replay converges
        instead of overwriting (the same rule as the live writer)."""
        s3 = FakeJournalS3()
        s3.put_batch(_journal_key("001"), [_event("a" * 64), _event("b" * 64)])
        os_client = MagicMock()
        os_client.bulk.return_value = _bulk_response([409, 201])

        result = _replay({}, s3, os_client)
        assert result["created"] == 1
        assert result["duplicates"] == 1

    def test_hard_projection_failure_aborts_loudly(self):
        from infra.event_projection import ProjectionHardFailure

        s3 = FakeJournalS3()
        s3.put_batch(_journal_key("001"), [_event("a" * 64)])
        os_client = MagicMock()
        os_client.bulk.return_value = _bulk_response([400])

        with pytest.raises(ProjectionHardFailure):
            _replay({}, s3, os_client)


class PaginatingJournalS3(FakeJournalS3):
    """A fake that actually paginates — honours MaxKeys and StartAfter.

    ``FakeJournalS3`` returns every key in one untruncated page and ignores the
    continuation arguments, so no test using it could ever exercise the resume
    path. That is why the boundary defect below shipped.
    """

    def __init__(self, page_size: int = 1000) -> None:
        super().__init__()
        self.page_size = page_size
        self.requests: list[dict] = []

    def list_objects_v2(self, **kwargs):
        self.requests.append(dict(kwargs))
        prefix = kwargs.get("Prefix", "")
        start_after = kwargs.get("StartAfter")
        if kwargs.get("ContinuationToken"):
            # The tool must no longer use page-level tokens.
            raise AssertionError("ContinuationToken is page-level and skips keys")

        keys = sorted(k for k in self.objects if k.startswith(prefix))
        if start_after:
            keys = [k for k in keys if k > start_after]

        page = keys[: min(self.page_size, kwargs.get("MaxKeys", 1000))]
        truncated = len(keys) > len(page)
        resp: dict = {"Contents": [{"Key": k} for k in page], "IsTruncated": truncated}
        if truncated:
            resp["NextContinuationToken"] = "page-token-that-must-not-be-used"
        return resp


class TestSliceBoundaryLosesNothing:
    """Every journal object is replayed exactly once across bounded slices.

    The tool stops at ``_MAX_OBJECTS`` and hands back a continuation. It used to
    hand back S3's PAGE token, so keys after the cap *within the same page* were
    never replayed — and because a single untruncated page has no next token, the
    run reported the journal exhausted while silently dropping them.
    """

    def _seed(self, s3: PaginatingJournalS3, count: int) -> list[str]:
        keys = []
        for i in range(count):
            key = _journal_key(f"{i:04d}")
            s3.put_batch(key, [_event(f"ev-{i:04d}")])
            keys.append(key)
        return keys

    def test_every_object_is_replayed_exactly_once_across_slices(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pipelines.workers.playback_journal_replay import handler as mod

        # Cap below the object count so the tool must stop mid-page and resume.
        monkeypatch.setattr(mod, "_MAX_OBJECTS", 3)

        s3 = PaginatingJournalS3()
        seeded = self._seed(s3, 7)

        os_client = MagicMock()
        os_client.bulk.return_value = _bulk_response([201])

        read_keys: list[str] = []
        real_read = mod._read_batch

        def spy_read(bucket, key, client):
            read_keys.append(key)
            return real_read(bucket, key, client)

        monkeypatch.setattr(mod, "_read_batch", spy_read)

        token = None
        slices = 0
        while True:
            payload = {"phase": "replay"}
            if token:
                payload["next_token"] = token
            result = mod.replay(payload, bucket="journal-bucket", s3_client=s3, os_client=os_client)
            slices += 1
            token = result["next_token"]
            assert slices <= 10, "did not terminate"
            if not token:
                break

        # The regression: pre-fix this replayed only the first 3 and reported
        # next_token=None, so 4 of 7 objects were lost with a success result.
        assert sorted(read_keys) == sorted(seeded)
        assert len(read_keys) == len(set(read_keys)), "an object was replayed twice"
        assert slices == 3, f"expected 3 bounded slices for 7 objects at cap 3, got {slices}"

    def test_resumes_after_the_last_processed_key_not_the_last_page(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pipelines.workers.playback_journal_replay import handler as mod

        monkeypatch.setattr(mod, "_MAX_OBJECTS", 2)

        s3 = PaginatingJournalS3()
        seeded = self._seed(s3, 5)

        os_client = MagicMock()
        os_client.bulk.return_value = _bulk_response([201])

        first = mod.replay(
            {"phase": "replay"}, bucket="journal-bucket", s3_client=s3, os_client=os_client
        )

        # The continuation is a KEY — the 2nd seeded object — so the next slice
        # starts at the 3rd. A page token here would have skipped 3, 4 and 5.
        assert first["next_token"] == seeded[1]
        assert first["objects_read"] == 2

        second = mod.replay(
            {"phase": "replay", "next_token": first["next_token"]},
            bucket="journal-bucket",
            s3_client=s3,
            os_client=os_client,
        )
        assert second["next_token"] == seeded[3]
        assert second["objects_read"] == 2

        # And StartAfter is what was actually sent.
        assert any(r.get("StartAfter") == seeded[1] for r in s3.requests)
