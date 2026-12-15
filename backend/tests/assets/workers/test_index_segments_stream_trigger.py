"""Stream-trigger classification for the segment indexer (live-source-read-efficiency).

The lane's chunk items are the publication event: a ``C#`` INSERT/MODIFY on a lane
partition re-projects that chunk, its REMOVE (TTL) withdraws it, a lane ``STATE`` with
``purged_at`` withdraws the lane. ``P#`` (pending), ``H#`` (history), ``V#``/``VA#``
and ``SUM#`` never trigger — a chunk holds production and nothing else, so unapproved
content cannot reach search. ``META#CORE`` (the asset-level facets) updates documents
in place; ``REL#`` edge rows trigger nothing.
"""

from __future__ import annotations

import pytest
from workers.index_segments import logic
from workers.index_segments.logic import (
    StreamTrigger,
    classify_stream_record,
)

TENANT = "t1"
ASSET = "a1"
PK = f"TENANT#{TENANT}#ASSET#{ASSET}"
LANE_PK = f"{PK}#LANE#audio.transcript"


def _record(
    sk: str, event_name: str = "MODIFY", new_image: dict | None = None, pk: str = PK
) -> dict:
    record: dict = {
        "eventID": "e1",
        "eventName": event_name,
        "dynamodb": {"Keys": {"PK": {"S": pk}, "SK": {"S": sk}}},
    }
    if new_image is not None:
        record["dynamodb"]["NewImage"] = new_image
    return record


class TestChunkTriggers:
    def test_a_chunk_write_triggers_that_chunk_of_that_lane(self):
        trigger = classify_stream_record(_record("C#0000029353334", "INSERT", pk=LANE_PK))
        assert trigger == StreamTrigger(
            kind="chunk",
            tenant_id=TENANT,
            asset_ids=(ASSET,),
            namespace="audio.transcript",
            chunk=29353334,
        )

    def test_a_chunk_modify_triggers_too(self):
        trigger = classify_stream_record(_record("C#0000029353334", pk=LANE_PK))
        assert trigger is not None and trigger.kind == "chunk" and trigger.chunk == 29353334

    def test_a_chunk_removal_is_a_withdrawal_of_that_chunk(self):
        trigger = classify_stream_record(_record("C#0000029353334", "REMOVE", pk=LANE_PK))
        assert trigger is not None and trigger.kind == "chunk" and trigger.removed is True

    def test_a_continuation_part_does_not_trigger(self):
        """The base item carries the rows map; a part is the same chunk again."""
        assert classify_stream_record(_record("C#0000029353334#P1", pk=LANE_PK)) is None

    def test_a_purged_lane_state_withdraws_the_lane(self):
        trigger = classify_stream_record(
            _record("STATE", new_image={"purged_at": {"S": "2026-10-31T00:00:00Z"}}, pk=LANE_PK)
        )
        assert trigger == StreamTrigger(
            kind="lane_purged", tenant_id=TENANT, asset_ids=(ASSET,), namespace="audio.transcript"
        )

    def test_a_live_state_change_does_not_trigger(self):
        """`latest`, `head_ms`, counters move on every window; none changes a document."""
        assert (
            classify_stream_record(
                _record(
                    "STATE", new_image={"latest": {"N": "42"}, "head_ms": {"N": "1"}}, pk=LANE_PK
                )
            )
            is None
        )


class TestUnapprovedContentNeverTriggers:
    @pytest.mark.parametrize(
        "sk",
        [
            "P#000000000007#0000029353334",  # a pending version's staged rows
            "PENDING#000000000007",
            "H#0000029353334#000000000041",  # history
            "V#000000000041",
            "VA#000000000042",
            "SUM#H#0000490222",
            "SUM#D#00020425",
        ],
    )
    def test_other_lane_families_do_not_trigger(self, sk):
        assert classify_stream_record(_record(sk, pk=LANE_PK)) is None


def _core(old: dict | None, new: dict | None, event_name: str = "MODIFY") -> dict:
    record = _record("META#CORE", event_name)
    record["dynamodb"].pop("NewImage", None)
    if new is not None:
        record["dynamodb"]["NewImage"] = new
    if old is not None:
        record["dynamodb"]["OldImage"] = old
    return record


class TestFacetTriggers:
    def test_the_core_row_triggers_an_asset_refresh(self):
        trigger = classify_stream_record(_record("META#CORE"))
        assert trigger == StreamTrigger(
            kind="asset", tenant_id=TENANT, asset_ids=(ASSET,), namespace=None
        )

    def test_a_head_only_timeline_move_does_not_trigger(self):
        """R6 / task 0.7: the media-timeline PUT rewrites META#CORE every minute on a
        live source; nothing a segment document carries changed."""
        base = {
            "title": {"S": "Studio A"},
            "status": {"S": "active"},
            "asset_type": {"S": "video"},
            "media_timeline": {"M": {"start": {"S": "0"}, "head": {"S": "60"}}},
            "media_timeline_rev": {"N": "7"},
        }
        moved = {
            **base,
            "media_timeline": {"M": {"start": {"S": "0"}, "head": {"S": "120"}}},
            "media_timeline_rev": {"N": "8"},
        }
        assert classify_stream_record(_core(base, moved)) is None

    @pytest.mark.parametrize(
        "change",
        [
            {"title": {"S": "Renamed"}},
            {"status": {"S": "trashed"}},
            {"asset_type": {"S": "audio"}},
            {"projects": {"L": [{"S": "p1"}]}},
            {"collection_items": {"M": {"c1|ASSET#a": {"M": {"v": {"N": "1"}}}}}},
            # No `sensitivity` or `is_deleted` case: main took sensitivity out of the
            # access envelope, and trash is the lifecycle `status` (case above).
            {"media_timeline": {"M": {"start": {"S": "5"}, "head": {"S": "120"}}}},
        ],
    )
    def test_a_changed_facet_access_or_timeline_start_triggers(self, change):
        base = {
            "title": {"S": "Studio A"},
            "status": {"S": "active"},
            "asset_type": {"S": "video"},
            "media_timeline": {"M": {"start": {"S": "0"}, "head": {"S": "60"}}},
        }
        trigger = classify_stream_record(_core(base, {**base, **change}))
        assert trigger is not None and trigger.kind == "asset"

    def test_a_core_record_without_images_still_triggers(self):
        """No visibility into what changed: redundant work beats a stale facet."""
        record = _core(None, None)
        assert classify_stream_record(record) is not None

    def test_a_version_of_edge_row_triggers_nothing(self):
        """The cross-asset VERSION_OF edge is retired; versions live inside one asset."""
        assert classify_stream_record(_record("REL#VERSION_OF#a-old", "INSERT")) is None

    def test_an_unrelated_edge_type_does_not_trigger(self):
        """USES / GROUPED_WITH change no denormalised segment column, so a refresh
        would re-read every lane of the asset for nothing."""
        assert classify_stream_record(_record("REL#USES#a-other", "INSERT")) is None


class TestNoiseIsIgnored:
    @pytest.mark.parametrize(
        "sk",
        [
            "META#NS#technical#ALIAS",
            "META#NS#technical#VERSION#000000000001",
            "REP#rep-1#META",
            "REP#rep-1#COMP#comp-1",
            "rep-1#000000000001#EXIF",
            "LOCPTR#s3#bucket/key",
        ],
    )
    def test_other_single_table_families_do_not_trigger(self, sk):
        """The assets table is single-table: most SK families have nothing to do
        with segments. These are also excluded by the ESM filters, so reaching the
        handler at all means a filter regression — it must still be inert."""
        assert classify_stream_record(_record(sk)) is None

    def test_a_record_with_no_keys_is_ignored(self):
        assert classify_stream_record({"eventName": "MODIFY", "dynamodb": {}}) is None

    def test_a_non_asset_partition_is_ignored(self):
        record = {
            "eventName": "MODIFY",
            "dynamodb": {"Keys": {"PK": {"S": "TENANT#t1#CONNECTOR#c1"}, "SK": {"S": "META#CORE"}}},
        }
        assert classify_stream_record(record) is None


class TestAssetDeletionWithdrawsDocuments:
    def test_removing_the_core_row_classifies_as_a_delete(self):
        """A permanently deleted asset must not keep a searchable transcript.

        Relying on the cascade's per-lane ``SEGALIAS#`` REMOVE records would work
        but leaves the outcome dependent on delivery order and on every lane
        having an alias row. An explicit delete on the core row's removal is the
        direct expression of "this asset is gone"."""
        trigger = classify_stream_record(_record("META#CORE", "REMOVE"))
        assert trigger == StreamTrigger(
            kind="delete", tenant_id=TENANT, asset_ids=(ASSET,), namespace=None
        )

    def test_a_core_row_modify_is_still_a_facet_refresh(self):
        trigger = classify_stream_record(_record("META#CORE", "MODIFY"))
        assert trigger.kind == "asset"


class TestIntraBatchDeduplication:
    """Several records of one chunk in one batch (six 10 s windows of a 60 s chunk, a
    write and its summary refresh) do one projection, not six."""

    def test_two_records_for_one_chunk_do_one_projection(self, monkeypatch):
        calls: list[tuple] = []
        logic.begin_batch()
        monkeypatch.setattr(
            logic, "index_chunk", lambda t, a, n, c: calls.append((t, a, n, c)) or 1
        )
        logic.process_stream_record(_record("C#0000029353334", "INSERT", pk=LANE_PK))
        logic.process_stream_record(_record("C#0000029353334", "MODIFY", pk=LANE_PK))
        assert calls == [(TENANT, ASSET, "audio.transcript", 29353334)]

    def test_distinct_chunks_and_lanes_are_each_projected(self, monkeypatch):
        calls: list[tuple] = []
        logic.begin_batch()
        monkeypatch.setattr(
            logic, "index_chunk", lambda t, a, n, c: calls.append((t, a, n, c)) or 1
        )
        logic.process_stream_record(_record("C#0000029353334", pk=LANE_PK))
        logic.process_stream_record(_record("C#0000029353335", pk=LANE_PK))
        logic.process_stream_record(_record("C#0000029353334", pk=f"{PK}#LANE#audio.speaker-turns"))
        assert len(calls) == 3

    def test_a_new_batch_projects_again(self, monkeypatch):
        calls: list[tuple] = []
        monkeypatch.setattr(
            logic, "index_chunk", lambda t, a, n, c: calls.append((t, a, n, c)) or 1
        )
        logic.begin_batch()
        logic.process_stream_record(_record("C#0000029353334", pk=LANE_PK))
        logic.begin_batch()
        logic.process_stream_record(_record("C#0000029353334", pk=LANE_PK))
        assert len(calls) == 2

    def test_an_asset_change_updates_documents_in_place(self, monkeypatch):
        calls: list[tuple] = []
        logic.begin_batch()
        monkeypatch.setattr(logic, "propagate_asset_fields", lambda t, a: calls.append((t, a)) or 1)
        logic.process_stream_record(_record("META#CORE"))
        assert calls == [(TENANT, ASSET)]
