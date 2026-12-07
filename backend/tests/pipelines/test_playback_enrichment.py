"""Read-time chunk_key enrichment tests.

``chunk_key`` never rides the canonical event — it resolves from the
immutable map-run manifest at read time, best-effort, without ever failing
or reshaping the timeline page.
"""

from __future__ import annotations

import io
import json
from unittest.mock import MagicMock, patch

TENANT = "tenant-test"
EXEC = "pipe-abc-0001"
MAP_RUN = "mr_deadbeef"
MANIFEST_URI = "s3://bucket/executions/t/p/exec/nodes/n_map/map-runs/mr_deadbeef/manifest.json"


def _chunk_event(index: int, *, map_run_id: str = MAP_RUN, event_type: str = "map.chunk.completed"):
    return {
        "event_type": event_type,
        "step_name": "fan_out",
        "map_run_id": map_run_id,
        "map_iteration_index": index,
        "redrive_epoch": 0,
    }


def _manifest(*, map_run_id: str = MAP_RUN, chunk_keys: dict[int, str] | None = None):
    chunk_keys = chunk_keys or {0: "chunk-0[0-99]", 1: "chunk-1[100-199]"}
    return {
        "manifest_version": 1,
        "map_run_id": map_run_id,
        "chunks": [{"index": i, "chunk_key": k} for i, k in chunk_keys.items()],
    }


def _s3_returning(manifest: dict) -> MagicMock:
    s3 = MagicMock()
    s3.get_object.return_value = {"Body": io.BytesIO(json.dumps(manifest).encode())}
    return s3


def _repo_with_step(manifest_uri: str | None = MANIFEST_URI) -> MagicMock:
    repo = MagicMock()
    step = MagicMock()
    step.map_manifest_uri = manifest_uri
    repo.get_step_execution.return_value = step
    return repo


def _enrich(events, *, repo=None, s3=None):
    from infra.playback_enrichment import enrich_map_chunk_keys

    with (
        patch("infra.playback_enrichment._get_exec_repository", return_value=repo or MagicMock()),
        patch("infra.playback_enrichment._get_s3_client", return_value=s3 or MagicMock()),
    ):
        enrich_map_chunk_keys(TENANT, EXEC, events)
    return events


class TestChunkKeyEnrichment:
    def test_chunk_events_get_keys_from_the_manifest(self):
        repo = _repo_with_step()
        s3 = _s3_returning(_manifest())
        events = [_chunk_event(0), _chunk_event(1)]
        _enrich(events, repo=repo, s3=s3)
        assert events[0]["chunk_key"] == "chunk-0[0-99]"
        assert events[1]["chunk_key"] == "chunk-1[100-199]"
        # Step-row bridge mirrors the ingest lookup exactly.
        repo.get_step_execution.assert_called_once_with(TENANT, EXEC, "fan_out", 0)

    def test_one_manifest_load_per_map_run(self):
        s3 = _s3_returning(_manifest())
        events = [_chunk_event(i % 2) for i in range(6)]
        _enrich(events, repo=_repo_with_step(), s3=s3)
        assert s3.get_object.call_count == 1

    def test_non_chunk_events_are_untouched_with_no_lookups(self):
        repo = MagicMock()
        events = [
            {"event_type": "step.completed", "step_name": "fan_out"},
            {"event_type": "execution.started"},
        ]
        _enrich(events, repo=repo)
        assert all("chunk_key" not in e for e in events)
        repo.get_step_execution.assert_not_called()

    def test_manifest_identity_mismatch_never_relabels(self):
        """A redriven/re-prepared step row must not stamp another run's keys."""
        s3 = _s3_returning(_manifest(map_run_id="mr_other"))
        events = [_chunk_event(0)]
        _enrich(events, repo=_repo_with_step(), s3=s3)
        assert "chunk_key" not in events[0]

    def test_missing_step_row_or_uri_leaves_events_unchanged(self):
        repo_no_step = MagicMock()
        repo_no_step.get_step_execution.return_value = None
        events = [_chunk_event(0)]
        _enrich(events, repo=repo_no_step)
        assert "chunk_key" not in events[0]

        events = [_chunk_event(0)]
        _enrich(events, repo=_repo_with_step(manifest_uri=""))
        assert "chunk_key" not in events[0]

    def test_lookup_failure_is_swallowed_per_run(self):
        """Enrichment is best-effort by contract — a failing manifest load
        leaves the page intact and is attempted once per run, not per event."""
        repo = _repo_with_step()
        s3 = MagicMock()
        s3.get_object.side_effect = RuntimeError("s3 down")
        events = [_chunk_event(0), _chunk_event(1)]
        _enrich(events, repo=repo, s3=s3)
        assert all("chunk_key" not in e for e in events)
        assert s3.get_object.call_count == 1  # negative-cached for the page

    def test_index_absent_from_manifest_is_left_unstamped(self):
        s3 = _s3_returning(_manifest(chunk_keys={0: "chunk-0[0-9]"}))
        events = [_chunk_event(5)]
        _enrich(events, repo=_repo_with_step(), s3=s3)
        assert "chunk_key" not in events[0]

    def test_pre_stamped_chunk_key_is_never_overwritten(self):
        repo = MagicMock()
        events = [{**_chunk_event(0), "chunk_key": "already-here"}]
        _enrich(events, repo=repo)
        assert events[0]["chunk_key"] == "already-here"
        repo.get_step_execution.assert_not_called()
