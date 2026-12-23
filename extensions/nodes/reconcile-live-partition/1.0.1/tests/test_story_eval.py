"""The live story evaluation set: synthetic hours replayed through :func:`stories.assign`.

Every fixture under ``fixtures/eval/`` holds the trimmed hour documents of one validated
sequence of hours (oldest first), the grouping the live pipeline produced (``observed``)
and the grouping it should have produced (``expected``: the observed one with the
validated corrections applied). Rounds 1-7 of the live
speed-up each needed a new story patch; this suite replays all of them, plus the cases that
already passed, so a rule change that fixes one case cannot quietly break another.

The replay feeds each hour's segments in start order, grouped into the runs the live
windows formed (a segment that continues an ``N…`` key joins the run that introduced it),
acknowledges every story action after each run and closes each hour before the next.
The model's ``S…`` keys name live stories; they are rewritten to the replay's keys the
first time a segment of that live story is assigned.
"""

from __future__ import annotations

import copy
import json
import pathlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import stories as st

EVAL = pathlib.Path(__file__).parent / "fixtures" / "eval"
CASES = sorted(p.stem for p in EVAL.glob("*.json") if p.stem != "legacy_doc")
TENANT = "t-1"
NS_PER_MS = 1_000_000


def _load(name: str) -> dict[str, Any]:
    return json.loads((EVAL / f"{name}.json").read_text())


def _iso(ns: int) -> str:
    moment = datetime.fromtimestamp(ns // 1_000_000_000, UTC) + timedelta(
        microseconds=(ns % 1_000_000_000) // 1000
    )
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def _runs(segments: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The hour's segments in start order, grouped as the live windows settled them."""
    runs: list[list[dict[str, Any]]] = []
    introduced: set[str] = set()
    for segment in sorted(segments, key=lambda s: (int(s.get("start_ms") or 0), int(s["seq"]))):
        claim = segment.get("story") if isinstance(segment.get("story"), dict) else {}
        key = str(claim.get("story_key") or "")
        joins = claim.get("decision") == "continues" and key.startswith("N") and key in introduced
        if runs and joins:
            runs[-1].append(segment)
        else:
            runs.append([segment])
            introduced = set()
        if key.startswith("N"):
            introduced.add(key)
    return runs


class Replay:
    """One shared stories document fed hour by hour, as the live pipeline does."""

    def __init__(self, fixture: dict[str, Any]) -> None:
        self.policy = fixture["policy"]
        self.observed: dict[str, str] = fixture.get("observed") or {}
        self.doc: dict[str, Any] | None = None
        self.key_map: dict[str, str] = {}
        self.hours: list[dict[str, Any]] = []

    def _ack(self, run: st.StoryRun, now: str) -> None:
        ids = [str(a["id"]) for a in (run.doc.get("outbox") or {}).get("pending") or []]
        self.doc, _dead, _closed = st.acknowledge(run.doc, ids, [], now=now)

    def _rewrite(self, segment: dict[str, Any]) -> dict[str, Any]:
        segment = copy.deepcopy(segment)
        claim = segment.get("story")
        if isinstance(claim, dict):
            key = str(claim.get("story_key") or "")
            if key.startswith("S") and key in self.key_map:
                claim["story_key"] = self.key_map[key]
        return segment

    def _learn(self, hour: dict[str, Any], segments: list[dict[str, Any]]) -> None:
        index = (self.doc or {}).get("parts_index") or {}
        for segment in segments:
            ident = f"{hour['hour_asset_id']}:{int(segment['seq'])}"
            live_key, entry = self.observed.get(ident), index.get(ident)
            if live_key and entry and live_key not in self.key_map:
                self.key_map[live_key] = str(entry["key"])

    def hour(self, raw: dict[str, Any], *, after_seq=None) -> dict[str, Any]:
        """Replay one hour; ``after_seq(replay, hour, seq)`` runs after each run."""
        hour = copy.deepcopy(raw)
        hour["segments"] = []
        hour["settled_until_ms"] = 0
        hour["processed_until_ms"] = 0
        origin = int(hour["origin_ns"])
        for run_segments in _runs(raw["segments"]):
            segments = [self._rewrite(s) for s in run_segments]
            hour["segments"].extend(segments)
            end = max(int(s.get("end_ms") or 0) for s in segments)
            hour["settled_until_ms"] = max(int(hour["settled_until_ms"]), end)
            now = _iso(origin + (end + 90_000) * NS_PER_MS)
            run = st.assign(self.doc, hour, segments, self.policy, now, tenant_id=TENANT)
            self._ack(run, now)
            self._learn(hour, segments)
            if after_seq is not None:
                for segment in segments:
                    after_seq(self, hour, int(segment["seq"]), now)
        end = int(hour.get("hour_end_ms") or 3_600_000)
        hour["settled_until_ms"] = end
        now = _iso(origin + (end + 120_000) * NS_PER_MS)
        run = st.assign(self.doc, hour, [], self.policy, now, tenant_id=TENANT,
                        hour_status="final")  # fmt: skip
        self._ack(run, now)
        self.hours.append(hour)
        return hour

    def story_of(self) -> dict[str, str]:
        return {
            ident: str(entry["key"])
            for ident, entry in ((self.doc or {}).get("parts_index") or {}).items()
        }


def _replay(fixture: dict[str, Any], **kwargs: Any) -> Replay:
    replay = Replay(fixture)
    for raw in fixture["hours"]:
        replay.hour(raw, **kwargs)
    return replay


def _check_expected(fixture: dict[str, Any], replay: Replay) -> list[str]:
    story = replay.story_of()
    expected = fixture["expected"]
    problems: list[str] = []
    for group in expected["same_story"]:
        keys = {ident: story.get(ident) for ident in group}
        if None in keys.values() or len(set(keys.values())) != 1:
            problems.append(f"same story expected: {keys}")
    for a, b in expected["distinct"]:
        if story.get(a) is not None and story.get(a) == story.get(b):
            problems.append(f"distinct expected: {a} and {b} are both {story[a]}")
    for ident in expected["no_story"]:
        if ident in story:
            problems.append(f"no story expected: {ident} is in {story[ident]}")
    return problems


def _check_invariants(replay: Replay) -> list[str]:
    problems: list[str] = []
    doc = replay.doc or {}
    max_gap_ns = int(replay.policy["max_gap_seconds"]) * 1_000_000_000
    owners: dict[tuple[str, int], str] = {}
    holders = list((doc.get("stories") or {}).items()) + list((doc.get("tombstones") or {}).items())
    for key, story in holders:
        parts = sorted(
            (p for p in story.get("parts") or [] if isinstance(p, dict)),
            key=lambda p: int(p["start_ns"]),
        )
        for p in parts:
            ident = (str(p["hour_asset_id"]), int(p["seq"]))
            if ident in owners:
                problems.append(f"part {ident} is in {owners[ident]} and {key}")
            owners[ident] = key
        for one, two in zip(parts, parts[1:], strict=False):
            gap = int(two["start_ns"]) - int(one["end_ns"])
            if gap > max_gap_ns:
                problems.append(
                    f"{key}: parts {one['seq']} and {two['seq']} are {gap / 1e9:.0f} s apart"
                )
    for hour in replay.hours:
        bands = [r for r in st.lane_items(hour, TENANT) if r.get("kind") == "story"]
        spans = sorted(
            (r["timeRange"]["start_time"]["value"],
             r["timeRange"]["start_time"]["value"] + r["timeRange"]["duration"]["value"],
             r["storyEntityId"])
            for r in bands
        )  # fmt: skip
        for (a0, a1, aid), (b0, _b1, bid) in zip(spans, spans[1:], strict=False):
            if b0 < a1 - 0.001 and aid != bid:
                problems.append(f"{hour['hour_asset_id']}: bands {aid} and {bid} overlap")
    return problems


@pytest.mark.parametrize("case", CASES)
def test_the_replay_matches_the_validated_grouping(case: str) -> None:
    fixture = _load(case)
    replay = _replay(fixture)
    problems = _check_expected(fixture, replay)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("case", CASES)
def test_the_replay_keeps_the_story_invariants(case: str) -> None:
    replay = _replay(_load(case))
    problems = _check_invariants(replay)
    assert not problems, "\n".join(problems)


def test_the_set_pins_a_real_cross_hour_continuation() -> None:
    """Cross-hour lookback is kept behaviour, so at least one validated same-story group
    spans two hours (r7: the delimitation bill story S787 continues into the 04:00Z hour
    with the same guest). Without one, a rule that never looks back would still pass."""
    spanning = [
        (case, group)
        for case in CASES
        for group in _load(case)["expected"]["same_story"]
        if len({ident.split(":")[0] for ident in group}) > 1
    ]
    assert spanning, "no fixture pins a same-story group across an hour boundary"


def test_a_guest_joins_its_introduction_after_the_introduction_closed() -> None:
    """The guest introduction is closed before the interview's claim arrives, so the
    claim meets ``story_not_open``. Introduction and interview still end as one story
    (merge case B, or the introduction rule)."""
    fixture = _load("r1_two_guest_intros")
    intro_hour = fixture["hours"][2]["hour_asset_id"]

    def close_after_intro(replay: Replay, hour: dict[str, Any], seq: int, now: str) -> None:
        if hour["hour_asset_id"] != intro_hour or seq != 3:
            return
        # A wall-clock close: the hour entry is stale and the story idle.
        later = _iso(
            int(st.parse_iso(now) * 1e9) + (st.STALE_HOUR_MARGIN_SECONDS + 120) * 1_000_000_000
        )
        run = st.close_idle_wall(replay.doc, later, 60)
        assert run.closed, "the introduction should have closed"
        replay._ack(run, later)

    replay = _replay(fixture, after_seq=close_after_intro)
    story = replay.story_of()
    assert story[f"{intro_hour}:3"] == story[f"{intro_hour}:5"]
    assert not _check_invariants(replay)


def test_a_legacy_document_loads_and_closes_an_hour() -> None:
    """Deploy safety: the stored legacy document (no ``affiliation``, ``keys`` or
    ``continues_claim``) is read, the hour closes, and nothing outside it is merged."""
    fixture = _load("legacy_doc")
    hour = copy.deepcopy(fixture["hour"])
    hour["settled_until_ms"] = int(hour.get("hour_end_ms") or 3_600_000)
    before = copy.deepcopy(fixture["stories"])
    now = "2026-11-30T04:30:00Z"
    run = st.assign(before, hour, hour["segments"], fixture["policy"], now, tenant_id=TENANT,
                    hour_status="final")  # fmt: skip
    for merged in run.merged:
        tomb = (before.get("tombstones") or {}).get(merged["loser"]) or (
            before.get("stories") or {}
        ).get(merged["loser"])
        assert all(
            p.get("hour_asset_id") == hour["hour_asset_id"] for p in (tomb or {}).get("parts") or []
        ), merged
    doc, _dead, _closed = st.acknowledge(
        run.doc, [a["id"] for a in run.doc["outbox"]["pending"]], [], now=now
    )
    assert doc["schema"] == st.SCHEMA
