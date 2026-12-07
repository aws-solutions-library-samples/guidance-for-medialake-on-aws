"""Moment merge is keyed on ``(asset_id, level)`` and never spans two levels.

This is the one place hierarchy changes an existing algorithm,
and the reason it has to be in the KEY rather than a special case inside the interval sweep
is that interval arithmetic cannot tell the two situations apart:

* a transcript line, a speaker turn and a face at 0–5 s — three lanes *describing* one
  instant. Merging is the whole point; three rows for one moment is clutter and makes every
  count wrong.
* a chorus at 30–45 s inside its song at 0–180 s — one lane at two *granularities*.
  Merging destroys the finer row, which is the row the user searching for a chorus asked
  for.

Both are "overlapping intervals on one asset". Only the declared level separates them.

**A lane that declares no levels carries no level, so every test here that omits the field
asserts today's behaviour is unchanged** — which is what the search design promises for the lanes
that have no hierarchy.

"""

from __future__ import annotations

from domain.moment_merge import merge_moments


def _segment(
    segment_id: str,
    *,
    start: int,
    end: int,
    namespace: str = "audio.transcript",
    score: float = 1.0,
    asset_id: str = "a1",
    level: str | None = None,
) -> dict:
    row = {
        "document_kind": "segment",
        "asset_id": asset_id,
        "segment_id": segment_id,
        "namespace": namespace,
        "start_ms": start,
        "end_ms": end,
        "score": score,
    }
    if level is not None:
        row["level"] = level
    return row


def _merged(items: list[dict]) -> list[dict]:
    return merge_moments(items, max_span_seconds=60.0).items


class TestContainmentIsNeverMerged:
    def test_a_chorus_is_not_merged_into_its_song(self):
        """The failure this whole key exists to prevent: the finer row disappears, and the
        coarser one silently absorbs it while looking like a normal merged moment."""
        rows = _merged(
            [
                _segment("song", start=0, end=180_000, level="song", score=5.0),
                _segment("chorus", start=30_000, end=45_000, level="chorus", score=9.0),
            ]
        )
        assert len(rows) == 2
        assert {r["segment_id"] for r in rows} == {"song", "chorus"}

    def test_neither_row_reports_itself_as_merged(self):
        rows = _merged(
            [
                _segment("song", start=0, end=180_000, level="song"),
                _segment("chorus", start=30_000, end=45_000, level="chorus"),
            ]
        )
        assert all("merged" not in r for r in rows)

    def test_a_coextensive_chorus_is_still_not_merged(self):
        """The ambiguous case interval inference cannot resolve: a chorus starting on the
        song's first frame is both contained by it and coextensive with it. The declared
        level answers it; timestamps never could."""
        rows = _merged(
            [
                _segment("song", start=0, end=45_000, level="song"),
                _segment("chorus", start=0, end=45_000, level="chorus"),
            ]
        )
        assert len(rows) == 2

    def test_three_levels_stay_three_rows(self):
        rows = _merged(
            [
                _segment("song", start=0, end=180_000, level="song"),
                _segment("chorus", start=30_000, end=45_000, level="chorus"),
                _segment("verse", start=32_000, end=40_000, level="verse"),
            ]
        )
        assert len(rows) == 3


class TestDescriptiveOverlapStillMerges:
    def test_two_namespaces_at_one_instant_merge(self):
        """Cross-namespace overlap is descriptive — several lanes reporting one moment from
        different angles — and merging it is the feature."""
        rows = _merged(
            [
                _segment("t1", start=0, end=5_000, namespace="audio.transcript"),
                _segment("f1", start=1_000, end=4_000, namespace="appearances.people"),
            ]
        )
        assert len(rows) == 1
        assert rows[0]["merged"] is True

    def test_two_namespaces_at_the_same_declared_level_merge(self):
        """The level is part of the key, not a ban on merging: same level, different lanes,
        overlapping time is exactly the descriptive case."""
        rows = _merged(
            [
                _segment("t1", start=0, end=5_000, namespace="audio.transcript", level="line"),
                _segment(
                    "f1", start=1_000, end=4_000, namespace="appearances.people", level="line"
                ),
            ]
        )
        assert len(rows) == 1

    def test_two_people_sharing_an_interval_in_one_lane_merge(self):
        rows = _merged(
            [
                _segment("p1", start=0, end=5_000, namespace="appearances.people"),
                _segment("p2", start=0, end=5_000, namespace="appearances.people"),
            ]
        )
        assert len(rows) == 1
        assert rows[0]["contributors"] and len(rows[0]["contributors"]) == 2


class TestLanesWithoutLevelsAreUnaffected:
    def test_an_absent_level_merges_as_before(self):
        rows = _merged(
            [
                _segment("s1", start=0, end=5_000),
                _segment("s2", start=2_000, end=7_000),
            ]
        )
        assert len(rows) == 1

    def test_an_empty_level_is_the_implicit_level(self):
        """``""`` is not a level. Treating it as one would split a lane whose indexer wrote
        a blank value from one whose indexer wrote nothing."""
        rows = _merged(
            [
                {**_segment("s1", start=0, end=5_000), "level": ""},
                _segment("s2", start=2_000, end=7_000),
            ]
        )
        assert len(rows) == 1

    def test_a_level_named_none_does_not_collide_with_the_implicit_level(self):
        """The key is a tuple, so ``("a1", None)`` and ``("a1", "None")`` are different
        groups even for a lane perverse enough to name a level ``None``."""
        rows = _merged(
            [
                _segment("s1", start=0, end=5_000, level="None"),
                _segment("s2", start=2_000, end=7_000),
            ]
        )
        assert len(rows) == 2


class TestTheAssetHalfOfTheKeyStillHolds:
    def test_two_assets_never_merge_even_at_one_level(self):
        rows = _merged(
            [
                _segment("s1", start=0, end=5_000, asset_id="a1", level="line"),
                _segment("s2", start=0, end=5_000, asset_id="a2", level="line"),
            ]
        )
        assert len(rows) == 2

    def test_a_segment_without_an_asset_stands_alone(self):
        rows = _merged(
            [
                {
                    "document_kind": "segment",
                    "segment_id": "orphan",
                    "start_ms": 0,
                    "end_ms": 5_000,
                    "score": 1.0,
                },
                _segment("s2", start=0, end=5_000),
            ]
        )
        assert len(rows) == 2


class TestSubsumptionIsAlsoScopedToOneLevel:
    def test_a_chunk_does_not_absorb_a_member_at_another_level(self):
        """G1 subsumption is exact, but exactness is about the RELATIONSHIP, not about
        whether absorbing is safe. Absorbing across levels destroys the finer row for the
        same reason temporal merging across levels does."""
        rows = _merged(
            [
                {
                    **_segment("unit", start=0, end=180_000, level="song", score=5.0),
                    "source_segment_ids": ["chorus"],
                },
                _segment("chorus", start=30_000, end=45_000, level="chorus", score=9.0),
            ]
        )
        assert len(rows) == 2

    def test_subsumption_within_one_level_still_works(self):
        rows = _merged(
            [
                {
                    **_segment("unit", start=0, end=10_000, level="line", score=5.0),
                    "source_segment_ids": ["member"],
                },
                _segment("member", start=0, end=4_000, level="line", score=9.0),
            ]
        )
        assert len(rows) == 1
