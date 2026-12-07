"""The segment indexer's namespace gate, now derived from the registry.

The allowlist this replaces was **completely untested** — no test asserted the skip,
so nothing would have caught it drifting behind the seeder. It had: the seeder
governs four lanes, the allowlist named two, and the two it omitted
(``appearances.people``, ``video.shots``) were written by shipped pipelines and
silently never searchable.

Three behaviours are pinned here that the old gate got wrong or never had:

1. an eligible-and-texted lane indexes, including the two the allowlist withheld;
2. a NOT-indexed lane has its documents **withdrawn**, not merely skipped — the old
   gate returned before the withdrawal path below it, so a lane that stopped being
   projected kept its documents in the index forever;
3. an UNKNOWN lane raises, so the record retries and alarms instead of resolving to
   a silent corpus-wide default in either direction.

"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from domain.namespace_eligibility import NamespaceEligibilityUnknown
from workers.index_segments import logic


def _row(
    namespace: str,
    *,
    text_fields: list[str] | None = None,
    queryable_fields: list[str] | None = None,
    status: str = "active",
    scope: str = "asset",
    grain: str = "segment",
    is_output_contract: bool = False,
) -> dict:
    return {
        "namespace": namespace,
        "scope": scope,
        "grain": grain,
        "status": status,
        "is_output_contract": is_output_contract,
        "queryable_fields": queryable_fields if queryable_fields is not None else ["label"],
        "text_fields": text_fields if text_fields is not None else ["label", "notes"],
        "revision": 1,
    }


def _state(**over):
    from infra.lane_repository import LaneState

    base = {
        "latest": 3,
        "chunk_ms": 60_000,
        "origin_ns": None,
        "head_ms": 60_000,
        "max_span_ms": 4000,
        "production_count": 1,
        "pending_count": 0,
        "erasure_epoch": 0,
        "purged_at": None,
        "created_at": "t",
    }
    base.update(over)
    return LaneState(**base)


def _chunk(rows=None, *, rev=2, exists=True):
    from infra.lane_repository import Chunk

    if not exists:
        return Chunk.empty(0)
    rows = (
        rows
        if rows is not None
        else {"s-1": {"payload": {"label": "hello"}, "start_ms": 0, "end_ms": 1000, "ver": 3}}
    )
    return Chunk(index=0, rows=rows, rev=rev, ver=3)


@patch("workers.index_segments.logic.search_gateway")
@patch("workers.index_segments.logic._lanes")
@patch("workers.index_segments.logic._repository")
class TestTheGateIsDerivedNotHardCoded:
    def _lane_ready(self, repo, lanes, rows: list[dict]):
        repo.list_namespace_eligibility.return_value = rows
        repo.find_meta_core.return_value = {}
        lanes.get_state.return_value = _state()
        lanes.read_chunks.return_value = {0: _chunk()}
        logic.begin_batch()

    @pytest.mark.parametrize(
        "namespace",
        ["audio.transcript", "audio.speaker-turns", "appearances.people"],
    )
    def test_every_texted_lane_indexes_including_the_two_withheld(
        self, repo, lanes, gateway, namespace
    ):
        """``appearances.people`` is the phase's proof: its leaves were already mapped, so
        the allowlist was the ONLY thing withholding it."""
        self._lane_ready(repo, lanes, [_row(namespace)])
        gateway.bulk_index_segments.return_value = 1
        gateway.doc_id.side_effect = lambda *a, **k: ":".join(str(x) for x in a if x)

        written = logic.index_chunk("t1", "a1", namespace, 0)

        assert written == 1
        gateway.bulk_index_segments.assert_called_once()
        docs = gateway.bulk_index_segments.call_args.args[0]
        assert docs[0]["chunk_start_ms"] == 0 and docs[0]["chunk_rev"] == 2
        # write-then-delete, chunk-local: only this chunk's other documents go
        gateway.delete_chunk_documents.assert_called_once()
        assert gateway.delete_chunk_documents.call_args.kwargs["keep_ids"] == {docs[0]["doc_id"]}

    def test_a_lane_with_no_text_surface_is_withdrawn_not_skipped(self, repo, lanes, gateway):
        """``video.shots`` today — a lane that is not indexed must own no documents."""
        self._lane_ready(
            repo, lanes, [_row("video.shots", text_fields=[], queryable_fields=["shotIndex"])]
        )
        gateway.delete_lane_documents.return_value = 4

        written = logic.index_chunk("t1", "a1", "video.shots", 0)

        assert written == 0
        gateway.bulk_index_segments.assert_not_called()
        gateway.delete_lane_documents.assert_called_once()

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"status": "withdrawn"},
            {"is_output_contract": True},
            {"queryable_fields": []},
            {"grain": "whole"},
        ],
    )
    def test_every_disqualification_withdraws(self, repo, lanes, gateway, kwargs):
        self._lane_ready(repo, lanes, [_row("some.lane", **kwargs)])

        assert logic.index_chunk("t1", "a1", "some.lane", 0) == 0
        gateway.bulk_index_segments.assert_not_called()
        gateway.delete_lane_documents.assert_called_once()

    def test_an_unknown_lane_raises_so_the_record_retries(self, repo, lanes, gateway):
        """Neither default is acceptable, so there is no default."""
        self._lane_ready(repo, lanes, [_row("audio.transcript")])

        with pytest.raises(NamespaceEligibilityUnknown, match="refusing to guess"):
            logic.index_chunk("t1", "a1", "never.heard.of", 0)

        gateway.bulk_index_segments.assert_not_called()
        gateway.delete_lane_documents.assert_not_called()

    def test_a_lane_published_after_deploy_needs_no_code_change(self, repo, lanes, gateway):
        self._lane_ready(repo, lanes, [_row("music.chorus", text_fields=["label"])])
        gateway.bulk_index_segments.return_value = 1
        gateway.doc_id.return_value = "id"

        assert logic.index_chunk("t1", "a1", "music.chorus", 0) == 1

    def test_a_gone_chunk_withdraws_its_documents_only(self, repo, lanes, gateway):
        """A TTL REMOVE re-reads the chunk; finding nothing, it withdraws that chunk — not
        the lane, and never without looking (a rewrite may have raced the expiry)."""
        self._lane_ready(repo, lanes, [_row("audio.transcript")])
        lanes.read_chunks.return_value = {7: _chunk(exists=False)}

        assert logic.index_chunk("t1", "a1", "audio.transcript", 7) == 0
        gateway.bulk_index_segments.assert_not_called()
        gateway.delete_chunk_documents.assert_called_once()
        assert gateway.delete_chunk_documents.call_args.args[3] == 7 * 60_000
        gateway.delete_lane_documents.assert_not_called()

    def test_a_purged_lane_withdraws_everything(self, repo, lanes, gateway):
        self._lane_ready(repo, lanes, [_row("audio.transcript")])
        lanes.get_state.return_value = _state(purged_at="2026-10-31T00:00:00Z")

        assert logic.index_chunk("t1", "a1", "audio.transcript", 0) == 0
        gateway.delete_lane_documents.assert_called_once()

    def test_times_are_relative_to_the_timeline_start(self, repo, lanes, gateway):
        """The lane stores absolute ms on the source's clock; a document speaks the
        asset's timeline, like every API read."""
        self._lane_ready(repo, lanes, [_row("audio.transcript")])
        origin_ms = 1_761_200_040_000
        lanes.get_state.return_value = _state(origin_ns=origin_ms * 1_000_000)
        lanes.read_chunks.return_value = {
            29353335: _chunk(
                {
                    "s-1": {
                        "payload": {"label": "x"},
                        "start_ms": origin_ms + 65_000,
                        "end_ms": origin_ms + 68_000,
                        "ver": 3,
                    }
                }
            )
        }
        gateway.bulk_index_segments.return_value = 1
        gateway.doc_id.return_value = "id"

        logic.index_chunk("t1", "a1", "audio.transcript", 29353335)

        doc = gateway.bulk_index_segments.call_args.args[0][0]
        assert (doc["start_ms"], doc["end_ms"]) == (65_000, 68_000)
        assert doc["chunk_start_ms"] == 29353335 * 60_000 - origin_ms == 60_000


@patch("workers.index_segments.logic.search_gateway")
@patch("workers.index_segments.logic._lanes")
@patch("workers.index_segments.logic._repository")
class TestTheProjectionIsReadOncePerBatch:
    def _ready(self, repo, lanes, rows):
        repo.list_namespace_eligibility.return_value = rows
        repo.find_meta_core.return_value = {}
        lanes.get_state.return_value = _state()
        lanes.read_chunks.side_effect = lambda t, a, n, chunks, **kw: {c: _chunk() for c in chunks}

    def test_projecting_several_chunks_reads_eligibility_once(self, repo, lanes, gateway):
        """Per invocation, not per chunk: six 10 s windows of one batch would otherwise
        Query the registry six times for a projection that cannot change mid-batch."""
        self._ready(repo, lanes, [_row("audio.transcript"), _row("audio.speaker-turns")])
        gateway.bulk_index_segments.return_value = 1
        gateway.doc_id.return_value = "id"
        logic.begin_batch()

        for c in range(3):
            logic.index_chunk("t1", "a1", "audio.transcript", c)
        logic.index_chunk("t1", "a1", "audio.speaker-turns", 0)

        assert repo.list_namespace_eligibility.call_count == 1

    def test_begin_batch_drops_the_cache(self, repo, lanes, gateway):
        """Per-invocation, not TTL'd: a lane published now must not wait out a horizon."""
        self._ready(repo, lanes, [_row("audio.transcript")])
        gateway.doc_id.return_value = "id"
        logic.begin_batch()
        logic.index_chunk("t1", "a1", "audio.transcript", 0)

        logic.begin_batch()
        logic.index_chunk("t1", "a1", "audio.transcript", 0)

        assert repo.list_namespace_eligibility.call_count == 2

    def test_two_tenants_do_not_share_a_projection(self, repo, lanes, gateway):
        """Tenant isolation is unconditional, caches included."""
        self._ready(repo, lanes, [_row("audio.transcript")])
        repo.list_namespace_eligibility.side_effect = [
            [_row("audio.transcript")],
            [_row("audio.transcript")],
        ]
        gateway.doc_id.return_value = "id"
        logic.begin_batch()

        logic.index_chunk("t1", "a1", "audio.transcript", 0)
        logic.index_chunk("t2", "a1", "audio.transcript", 0)

        assert repo.list_namespace_eligibility.call_count == 2
        assert [c.args[0] for c in repo.list_namespace_eligibility.call_args_list] == ["t1", "t2"]
