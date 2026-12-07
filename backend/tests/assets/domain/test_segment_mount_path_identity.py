"""``mount_path`` in the segment id and the projection key.

The bug this closes was reproducible against shipped code: two **lanes** of one
block share a namespace, so an ASR cue and a human-authored cue with identical
text over an identical span derived the **same** ``uuid5`` and one silently
overwrote the other.

Two properties are tested, and both are needed:

* the derived **id** differs per lane, which covers every writer that lets the id
  be derived;
* the **document id** differs per lane, which covers the writer that supplies an
  explicit ``segment_id`` (the per-marker edit path, where carried identity wins
  over derivation) — the hash alone does not cover that one.

And one property that is equally load-bearing: **omitting ``mount_path``
reproduces the pre-A1 value exactly**, because segment rows are immutable and
re-deriving their ids would move their sort keys and orphan their documents.
"""

from __future__ import annotations

import json
import uuid

from domain.segment_service import build_segment_row, deterministic_segment_id
from workers.index_segments.search_gateway import doc_id

ASR = "segments.audio.transcript.asr"
HUMAN = "segments.audio.transcript.human"
#: A real OTIO ``timerange`` is mandatory on a row build — ``range_to_ms``
#: rejects anything else, which is the "one validation call covers the time range
#: and the author fields" showing up as a hard precondition.
TIMERANGE = {
    "start_time": {"value": 1.0, "rate": 1.0},
    "duration": {"value": 1.5, "rate": 1.0},
}
PAYLOAD = {"label": "and we're back", "timerange": TIMERANGE}


class TestTheCollisionIsClosed:
    def test_two_lanes_of_one_block_no_longer_derive_one_id(self) -> None:
        asr = deterministic_segment_id("audio.transcript", PAYLOAD, ASR)
        human = deterministic_segment_id("audio.transcript", PAYLOAD, HUMAN)
        assert asr != human

    def test_the_collision_is_real_without_the_mount_path(self) -> None:
        """The negative half: this is what shipped, and it must stay demonstrable."""
        asr = deterministic_segment_id("audio.transcript", PAYLOAD)
        human = deterministic_segment_id("audio.transcript", PAYLOAD)
        assert asr == human

    def test_one_lane_is_still_deterministic(self) -> None:
        """Idempotency survives: a retry must be a no-op, not a duplicate."""
        first = deterministic_segment_id("audio.transcript", PAYLOAD, ASR)
        second = deterministic_segment_id("audio.transcript", PAYLOAD, ASR)
        assert first == second

    def test_different_payloads_in_one_lane_still_differ(self) -> None:
        a = deterministic_segment_id("audio.transcript", {"label": "a"}, ASR)
        b = deterministic_segment_id("audio.transcript", {"label": "b"}, ASR)
        assert a != b

    def test_different_namespaces_at_one_mount_path_still_differ(self) -> None:
        a = deterministic_segment_id("audio.transcript", PAYLOAD, ASR)
        b = deterministic_segment_id("audio.speaker-turns", PAYLOAD, ASR)
        assert a != b


class TestPreA1IdsAreUnchanged:
    """Rows written before A1 are immutable; re-deriving them would move their keys."""

    def test_omitting_the_mount_path_reproduces_the_original_seed(self) -> None:
        expected = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                "audio.transcript:"
                + json.dumps(PAYLOAD, sort_keys=True, separators=(",", ":"), default=str),
            )
        )
        assert deterministic_segment_id("audio.transcript", PAYLOAD) == expected

    def test_an_empty_mount_path_is_treated_as_absent(self) -> None:
        """So a caller passing "" for "no lane" does not fork every id."""
        assert deterministic_segment_id("audio.transcript", PAYLOAD, "") == (
            deterministic_segment_id("audio.transcript", PAYLOAD)
        )

    def test_the_version_is_still_not_in_the_seed(self) -> None:
        """Putting it back would empty ``diff_segment_versions``' intersection again."""
        with_mount = deterministic_segment_id("audio.transcript", PAYLOAD, ASR)
        # Two rows in different versions of one lane share an id, which is what
        # makes a diff report only what moved.
        row_v1 = build_segment_row(
            namespace="audio.transcript",
            version=1,
            payload=PAYLOAD,
            produced_by=None,
            created_by="u-1",
            created_by_type="user",
            now="2026-08-25T00:00:00Z",
            mount_path=ASR,
        )
        row_v2 = build_segment_row(
            namespace="audio.transcript",
            version=2,
            payload=PAYLOAD,
            produced_by=None,
            created_by="u-1",
            created_by_type="user",
            now="2026-08-25T00:00:00Z",
            mount_path=ASR,
        )
        assert row_v1["segment_id"] == row_v2["segment_id"] == with_mount


class TestTheRowCarriesTheLane:
    def test_the_mount_path_is_stored_not_only_hashed(self) -> None:
        """The hash is one-way, so nothing downstream could recover the lane."""
        row = build_segment_row(
            namespace="audio.transcript",
            version=1,
            payload=PAYLOAD,
            produced_by=None,
            created_by="u-1",
            created_by_type="user",
            now="2026-08-25T00:00:00Z",
            mount_path=ASR,
        )
        assert row["mount_path"] == ASR

    def test_an_unmounted_row_omits_the_key_entirely(self) -> None:
        """Same item shape as before A1, so nothing reads a null it did not expect."""
        row = build_segment_row(
            namespace="audio.transcript",
            version=1,
            payload=PAYLOAD,
            produced_by=None,
            created_by="u-1",
            created_by_type="user",
            now="2026-08-25T00:00:00Z",
        )
        assert "mount_path" not in row

    def test_a_carried_segment_id_still_wins_over_derivation(self) -> None:
        """The per-marker edit path: identity through an edit is carried, not derived."""
        row = build_segment_row(
            namespace="audio.transcript",
            version=1,
            payload=PAYLOAD,
            produced_by=None,
            created_by="u-1",
            created_by_type="user",
            now="2026-08-25T00:00:00Z",
            segment_id="seg-carried",
            mount_path=ASR,
        )
        assert row["segment_id"] == "seg-carried"


class TestTheProjectionKey:
    def test_two_lanes_get_two_documents_even_with_one_carried_id(self) -> None:
        """This is the case the hash cannot cover — a supplied id is not derived."""
        asr = doc_id("t-1", "a-1", "audio.transcript", 3, "seg-carried", ASR)
        human = doc_id("t-1", "a-1", "audio.transcript", 3, "seg-carried", HUMAN)
        assert asr != human

    def test_omitting_the_mount_path_gives_the_bare_key(self) -> None:
        assert doc_id("t-1", "a-1", "audio.transcript", 180_000, "seg-1") == (
            "t-1:a-1:audio.transcript:180000:seg-1"
        )

    def test_the_lane_sits_before_the_chunk_so_the_key_stays_parseable(self) -> None:
        """``tenant:asset:ns[:mount_path][:relationship_id]:chunk_start_ms:segment_id``
        (live-source-read-efficiency)."""
        assert doc_id("t-1", "a-1", "audio.transcript", 180_000, "seg-1", ASR) == (
            f"t-1:a-1:audio.transcript:{ASR}:180000:seg-1"
        )

    def test_the_chunk_is_its_own_component(self) -> None:
        """Re-projecting a chunk is idempotent; the same row id in another chunk (a long
        asset re-chunked, a copy) is another document."""
        c1 = doc_id("t-1", "a-1", "audio.transcript", 0, "seg-1", ASR)
        c2 = doc_id("t-1", "a-1", "audio.transcript", 60_000, "seg-1", ASR)
        assert c1 != c2

    def test_the_tenant_is_still_the_first_component(self) -> None:
        """A cross-tenant document id collision would be a tenancy failure."""
        assert doc_id("t-1", "a-1", "ns", 1, "s", ASR) != doc_id("t-2", "a-1", "ns", 1, "s", ASR)


class TestTheSearchMappingCanFilterALane:
    def test_mount_path_is_a_mapped_keyword_on_the_segment_kind(self) -> None:
        """`dynamic: false` means an unmapped field is visible but unqueryable."""
        import json
        from pathlib import Path

        baseline = Path(__file__).resolve().parents[4] / "contracts" / "indexes"
        kinds = json.loads((baseline / "assets.baseline.json").read_text())["kinds"]
        properties = kinds["segment"]["mappings"]["properties"]
        assert properties["mount_path"] == {"type": "keyword"}
