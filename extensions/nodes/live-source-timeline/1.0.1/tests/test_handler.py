"""live-source-timeline 1.0.2 (live-source)."""

from __future__ import annotations

import functools
import logging
from pathlib import Path

import handler as module
import pytest
from handler import handler
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput, NodePermanentError, NodeTransientError
from shared_utilities.tams import nodes
from shared_utilities.tams.fake_platform import NS, WORLD_T0, tams_world

SRC = "src-asset"
T0 = WORLD_T0 * NS
MIN = 60 * NS

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


@pytest.fixture(autouse=True)
def _wired(monkeypatch):
    nodes.clear_store_cache()
    monkeypatch.setattr(module, "get_base_url", lambda: "https://api.example.test/v1")
    yield
    nodes.clear_store_cache()


def _world(monkeypatch, **kw):
    world = tams_world(**kw)
    monkeypatch.setattr(
        module,
        "open_store",
        functools.partial(
            nodes.open_store, secrets=world.secrets, client_factory=lambda _c: world.store
        ),
    )
    return world


def _run(world, **params):
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="live-source-timeline",
        instance_id="n_timeline",
        version="1.0.2",
        http=world.platform,
        logger=logging.getLogger("timeline-test"),
    )
    base = {
        "connector_id": world.connector_id,
        "source_ref": world.source_ref,
        "asset_id": SRC,
        "tams_event_type": "flows/segments_added",
        "report_interval": 60,
    }
    data = {"params": {**base, **params}, "origin": {"triggeredBy": "x"}}
    out = handler.__wrapped__(ctx, NodeInput(data=data)).data
    # Every output shape the handler returns is held to the manifest's output_schema.
    assert_output_matches_manifest(out, _MANIFEST)
    return out


def _store_reads(world):
    return [c.operation for c in world.store.calls]


def _timeline(world, asset_id=SRC):
    return world.platform.assets[asset_id]["mediaTimeline"]


# --------------------------------------------------------------------- first write


def test_first_write_muxed_reads_two_store_requests(monkeypatch) -> None:
    world = _world(monkeypatch)
    head = world.add_segments(5)
    out = _run(world, head=str(head))
    assert _store_reads(world) == ["get_first_segment", "get_flow"]
    timeline = _timeline(world)
    assert timeline["start"] == str(T0)
    assert timeline["head"] == str(head)
    assert timeline["availableFrom"] == str(T0)
    assert timeline["segmentDuration"] == 6.0
    assert timeline["clock"] == {"kind": "epoch_utc"}
    assert timeline["windowSeconds"] == 60
    assert timeline["reportInterval"] == 60
    assert out["timeline"]["first_write"] is True
    assert out["segment_duration"] == 6.0


def test_first_write_split_reads_the_playing_flows_never_the_collector(monkeypatch) -> None:
    world = _world(monkeypatch, split=True)
    head = world.add_segments(3)
    _run(world, head=str(head))
    reads = [(c.operation, c.resource_id) for c in world.store.calls]
    assert reads == [
        ("get_first_segment", world.playing_flow_ids[0]),
        ("get_first_segment", world.playing_flow_ids[1]),
        ("get_flow", world.playing_flow_ids[0]),
    ]
    assert world.playing_external_id not in {r for _, r in reads}


def test_first_write_waits_for_media(monkeypatch) -> None:
    world = _world(monkeypatch)
    with pytest.raises(NodeTransientError, match="WAITING_FOR_TAMS_MEDIA"):
        _run(world, head=str(T0 + 6 * NS))


# ------------------------------------------------------------------- every write


def _seeded(monkeypatch, *, head, end=None, **kw):
    world = _world(monkeypatch, **kw)
    world.platform.assets[SRC]["mediaTimeline"] = {
        "start": str(T0),
        "head": str(head),
        "end": None if end is None else str(end),
        "segmentDuration": 6.0,
    }
    return world


def test_head_is_the_greater_of_event_and_stored(monkeypatch) -> None:
    world = _seeded(monkeypatch, head=T0 + 10 * MIN)
    out = _run(world, head=str(T0 + 5 * MIN))
    assert _timeline(world)["head"] == str(T0 + 10 * MIN)
    assert out["timeline"]["written"] is True
    assert world.store.calls == ()  # no store read after the first write


def test_report_interval_is_the_events(monkeypatch) -> None:
    world = _seeded(monkeypatch, head=T0 + MIN)
    _run(world, head=str(T0 + 2 * MIN), report_interval=300)
    assert _timeline(world)["reportInterval"] == 300


def test_a_conflict_for_an_older_event_is_a_no_op(monkeypatch) -> None:
    world = _seeded(monkeypatch, head=T0 + MIN)

    def concurrent(method, path):
        if method == "PUT" and path == f"/assets/{SRC}/media-timeline":
            world.platform.assets[SRC]["mediaTimeline"]["head"] = str(T0 + 9 * MIN)
            world.platform.before = None

    world.platform.before = concurrent
    out = _run(world, head=str(T0 + 2 * MIN))
    assert out["timeline"] == {**out["timeline"], "written": False, "skipped": "older_event"}
    assert out["derived"] == []


def test_another_conflict_fails_the_run(monkeypatch) -> None:
    world = _seeded(monkeypatch, head=T0 + MIN)
    world.platform.fail_next[("PUT", f"/assets/{SRC}/media-timeline")] = (
        409,
        "MEDIA_TIMELINE_CONFLICT",
    )
    with pytest.raises(NodePermanentError, match="refused the write"):
        _run(world, head=str(T0 + 2 * MIN))


def test_idle_quiet_writes_the_stored_head_and_complete_sets_the_end(monkeypatch) -> None:
    world = _seeded(monkeypatch, head=T0 + 2 * MIN + 30 * NS)
    _run(world, head=str(T0 + MIN), idle_kind="quiet", tams_event_type=None)
    assert _timeline(world)["head"] == str(T0 + 2 * MIN + 30 * NS)
    assert _timeline(world)["end"] is None
    # A higher head whose media event was superseded reaches the timeline, and closes it.
    out = _run(world, head=str(T0 + 2 * MIN + 48 * NS), idle_kind="complete")
    assert _timeline(world)["head"] == _timeline(world)["end"] == str(T0 + 2 * MIN + 48 * NS)
    last = out["derived"][-1]
    assert last["closed"] is True
    derived_tl = _timeline(world, last["asset_id"])
    assert derived_tl["end"] == str(T0 + 2 * MIN + 48 * NS)


# ------------------------------------------------------------------ derived ranges


def test_ranges_from_the_stored_head_mint_idempotently_with_the_origin(monkeypatch) -> None:
    world = _seeded(monkeypatch, head=T0 + 30 * NS)
    out = _run(world, head=str(T0 + MIN + 12 * NS))
    ranges = [d["range"] for d in out["derived"]]
    assert ranges == [
        {"start": str(T0), "end": str(T0 + MIN)},
        {"start": str(T0 + MIN), "end": str(T0 + 2 * MIN)},
    ]
    first, second = out["derived"]
    assert (first["closed"], second["closed"]) == (True, False)
    assert (first["opened"], second["opened"]) == (False, True)
    assert first["previous_head"] == str(T0 + 30 * NS)
    assert second["previous_head"] == str(T0 + MIN)
    assert second["range_start"] == str(T0 + MIN)
    assert second["segment_duration"] == 6.0
    mints = world.platform.calls_to("POST", "/assets")
    assert all(
        c.body["derivedFrom"]["originRendition"] == {"externalId": world.playing_external_id}
        for c in mints
    )
    assert all(c.headers["X-Source-Service"] == "live-source-node" for c in world.platform.calls)
    # A replay of the same event mints nothing new and moves nothing back.
    again = _run(world, head=str(T0 + MIN + 12 * NS))
    assert again["derived_created"] == 0
    assert len(world.platform.mints) == 2


def test_first_event_of_an_open_source_opens_only_the_range_the_head_is_in(monkeypatch) -> None:
    world = _world(monkeypatch)
    head = world.add_segments(25)  # 150 s: ranges 0-60, 60-120, 120-180
    out = _run(world, head=str(head))
    assert [d["range"]["start"] for d in out["derived"]] == [str(T0 + 2 * MIN)]
    assert out["derived"][0]["opened"] is True
    assert out["derived"][0]["previous_head"] is None


def test_at_most_24_ranges_a_run_and_the_next_continues(monkeypatch) -> None:
    world = _seeded(monkeypatch, head=T0)
    out = _run(world, head=str(T0 + 30 * MIN))
    assert len(out["derived"]) == 24
    assert out["truncated"] is True
    assert _timeline(world)["head"] == str(T0 + 24 * MIN)
    rest = _run(world, head=str(T0 + 30 * MIN))
    assert rest["truncated"] is False
    assert len(world.platform.mints) == 31  # 0..30 minutes, the last one open


def test_reprocess_from_rebuilds_older_ranges(monkeypatch) -> None:
    world = _seeded(monkeypatch, head=T0 + 5 * MIN + NS)
    out = _run(
        world, head=str(T0 + 5 * MIN + NS), reprocess_from=str(T0 + MIN), observed_by="republish"
    )
    assert [d["range"]["start"] for d in out["derived"]][:2] == [str(T0 + MIN), str(T0 + 2 * MIN)]


def test_write_back_from_write_since(monkeypatch) -> None:
    world = _seeded(monkeypatch, head=T0 + 30 * NS, write_back=True)
    world.platform.sources[(world.connector_id, world.source_ref)]["writeSince"] = str(T0 + MIN)
    out = _run(world, head=str(T0 + MIN + 12 * NS))
    assert [d["write_back"] for d in out["derived"]] == [False, True]
    assert out["any_write_back"] is True


def test_output_carries_no_secret_or_url(monkeypatch) -> None:
    world = _world(monkeypatch)
    head = world.add_segments(5)
    out = str(_run(world, head=str(head)))
    for forbidden in ("read-secret-value", "write-secret-value", "https://", "secretArn"):
        assert forbidden not in out


# ------------------------------------------------------- write-back recovery (1.0.1, 1.0.2)


def test_write_back_includes_the_range_open_when_it_was_turned_on(monkeypatch) -> None:
    """1.0.0 needed the range to start at writeSince, so the hour open when write-back
    was turned on never got its own store Source. Its earlier media is still in the
    store and is registered by reference, so it gets one."""
    world = _seeded(monkeypatch, head=T0 + 10 * NS, write_back=True)
    world.platform.sources[(world.connector_id, world.source_ref)]["writeSince"] = str(T0 + 30 * NS)
    out = _run(world, head=str(T0 + MIN + 12 * NS))
    assert [d["write_back"] for d in out["derived"]] == [True, True]


def _minted(monkeypatch, *, minutes=10):
    """Ranges 0..minutes minted with write-back from T0, the head 30 s into the last."""
    world = _seeded(monkeypatch, head=T0, write_back=True)
    _run(world, head=str(T0 + minutes * MIN + 30 * NS))
    return world


def _range_id(world, minute):
    return world.platform.mints[(SRC, "interval-60-0", str(T0 + minute * MIN))]


def _attach_all_but(world, *minutes):
    for (_, _, start), derived_id in world.platform.mints.items():
        if (int(start) - T0) // MIN not in minutes:
            world.platform.assets[derived_id]["sourceRenditions"] = {"revision": 1}


def test_a_closed_range_left_without_its_own_source_is_passed_on_as_recovered(
    monkeypatch,
) -> None:
    world = _minted(monkeypatch)
    _attach_all_but(world, 3)
    # 10.5 -> 15.2 minutes crosses the 15-minute recovery boundary.
    out = _run(world, head=str(T0 + 15 * MIN + 12 * NS))
    recovered = [d for d in out["derived"] if d.get("recovered")]
    assert [d["asset_id"] for d in recovered] == [_range_id(world, 3)]
    (item,) = recovered
    assert item["range"] == {"start": str(T0 + 3 * MIN), "end": str(T0 + 4 * MIN)}
    assert (item["closed"], item["opened"], item["write_back"]) == (True, False, True)
    assert item["head"] == item["previous_head"] == str(T0 + 4 * MIN)
    # The newest two closed ranges (9 and 8) were read first, then the rotating slice
    # (all eight older ranges, newest first: 7 down to 3) and the check stopped at the
    # first find.
    assert out["recovery"] == {"due": True, "checked": 7, "recovered": [_range_id(world, 3)]}
    assert out["any_write_back"] is True


def test_no_recovery_check_without_a_boundary_crossing(monkeypatch) -> None:
    world = _minted(monkeypatch)
    _attach_all_but(world, 3)
    before = len(world.platform.calls_to("GET", "/assets/derived-"))
    out = _run(world, head=str(T0 + 11 * MIN + 12 * NS))
    assert out["recovery"] == {"due": False, "checked": 0, "recovered": []}
    assert len(world.platform.calls_to("GET", "/assets/derived-")) == before
    assert not any(d.get("recovered") for d in out["derived"])


def test_the_complete_idle_event_makes_a_recovery_check(monkeypatch) -> None:
    world = _minted(monkeypatch)
    _attach_all_but(world, 9)
    out = _run(world, head=str(T0 + 10 * MIN + 30 * NS), idle_kind="complete")
    assert out["recovery"]["recovered"] == [_range_id(world, 9)]


def test_recovery_skips_a_range_the_origin_no_longer_holds_whole(monkeypatch) -> None:
    world = _minted(monkeypatch)
    _attach_all_but(world, 3)
    world.platform.assets[SRC]["mediaTimeline"]["availableFrom"] = str(T0 + 3 * MIN + 30 * NS)
    out = _run(world, head=str(T0 + 15 * MIN + 12 * NS))
    assert out["recovery"]["recovered"] == []


def test_recovery_skips_a_range_cut_from_another_rendition(monkeypatch) -> None:
    world = _minted(monkeypatch)
    _attach_all_but(world, 3)
    world.platform.assets[_range_id(world, 3)]["derivation"]["originRendition"] = {
        "externalId": "another-rendition"
    }
    out = _run(world, head=str(T0 + 15 * MIN + 12 * NS))
    assert out["recovery"]["recovered"] == []


def test_a_failed_recovery_read_skips_recovery_and_the_run_still_succeeds(monkeypatch) -> None:
    world = _minted(monkeypatch)
    _attach_all_but(world, 9)
    world.platform.fail_next[("GET", f"/assets/{_range_id(world, 9)}")] = 503
    out = _run(world, head=str(T0 + 15 * MIN + 12 * NS))
    assert out["recovery"] == {"due": True, "checked": 0, "recovered": []}
    assert out["timeline"]["written"] is True
    assert _timeline(world)["head"] == str(T0 + 15 * MIN + 12 * NS)


def test_recovery_needs_write_back(monkeypatch) -> None:
    world = _seeded(monkeypatch, head=T0)
    _run(world, head=str(T0 + 10 * MIN + 30 * NS))
    out = _run(world, head=str(T0 + 15 * MIN + 12 * NS))
    assert out["recovery"] == {"due": True, "checked": 0, "recovered": []}


def test_the_rotating_slice_visits_every_older_range():
    rules = module.rules_from(
        {"derivationMethod": "interval", "derivationEverySeconds": 60, "derivationAnchorSeconds": 0}
    )
    candidates = sorted(
        module.ranges_meeting(rules, start=T0, end=T0 + 20 * MIN - 1),
        key=lambda r: r.end,
        reverse=True,
    )
    assert len(candidates) == 20
    seen = set()
    width = module.RECOVERY_CHECKS - module.RECOVERY_NEWEST
    checks = -(-(len(candidates) - module.RECOVERY_NEWEST) // width)
    dwell = module.RECOVERY_DWELL * module.RECOVERY_EVERY_NS
    for n in range(checks):
        picks = module.recovery_picks(candidates, head=T0 + n * dwell)
        assert len(picks) == module.RECOVERY_CHECKS
        assert picks[: module.RECOVERY_NEWEST] == candidates[: module.RECOVERY_NEWEST]
        seen.update(p.start for p in picks)
    assert seen == {c.start for c in candidates}


def test_the_slice_stays_on_a_found_range_for_the_dwell():
    """derived-source-write finishes a recovered hour over several runs (8 posts each),
    so every check of one dwell period picks the same older ranges."""
    rules = module.rules_from(
        {"derivationMethod": "interval", "derivationEverySeconds": 60, "derivationAnchorSeconds": 0}
    )
    candidates = sorted(
        module.ranges_meeting(rules, start=T0, end=T0 + 40 * MIN - 1),
        key=lambda r: r.end,
        reverse=True,
    )
    every = module.RECOVERY_EVERY_NS
    period = module.RECOVERY_DWELL * every
    base = (T0 // period + 1) * period
    picks = [module.recovery_picks(candidates, head=base + n * every) for n in range(6)]
    assert all(p == picks[0] for p in picks)
    assert module.recovery_picks(candidates, head=base + period) != picks[0]


# --------------------------------------------------------------------- the store's clock


def _ranges(world):
    """``(label, start, end)`` of every derived range registered, oldest first."""
    found = []
    for asset in world.platform.assets.values():
        record = asset.get("derivation")
        if record:
            span = record["range"]
            found.append((record["label"], int(span["start"]), int(span["end"])))
    return sorted(found, key=lambda r: r[1])


def test_a_utc_store_is_cut_on_its_own_whole_minutes(monkeypatch) -> None:
    world = _world(monkeypatch, every_seconds=3600)
    _run(world, head=str(world.add_segments(5)))
    ((label, start, end),) = _ranges(world)
    assert (start % (3600 * NS), end - start) == (0, 3600 * NS)
    # The label is the hour a wall clock reads.
    assert label.endswith(" UTC") and label[11:16] == _hhmm(start)


def test_a_tai_store_is_cut_when_a_wall_clock_reads_the_hour(monkeypatch) -> None:
    """A TAI store's stamps run 37 s ahead of UTC, so the real hour is 37 s later on its
    timeline. Seen on a test deployment: hours cut on the store's own hour were titled
    for an hour they did not hold."""
    world = _world(monkeypatch, every_seconds=3600, clock={"kind": "epoch_tai"})
    _run(world, head=str(world.add_segments(5)))
    ((label, start, end),) = _ranges(world)
    assert (start % (3600 * NS), end - start) == (37 * NS, 3600 * NS)
    assert label[11:16] == _hhmm(start - 37 * NS)
    # The source's timeline and the hour's both say which clock they are on.
    assert _timeline(world)["clock"] == {"kind": "epoch_tai"}
    (hour_id,) = [a for a, v in world.platform.assets.items() if v.get("derivation")]
    assert _timeline(world, hour_id)["clock"] == {"kind": "epoch_tai"}


def test_a_declared_offset_moves_the_hour_with_it(monkeypatch) -> None:
    clock = {"kind": "epoch_utc", "offsetSeconds": -9}
    world = _world(monkeypatch, every_seconds=3600, clock=clock)
    _run(world, head=str(world.add_segments(5)))
    ((label, start, _end),) = _ranges(world)
    # wall = media - 9 s, so the wall hour begins 9 s later on the timeline.
    assert start % (3600 * NS) == 9 * NS
    assert label[11:16] == _hhmm(start - 9 * NS)
    assert _timeline(world)["clock"] == clock


def test_a_changed_clock_reaches_a_timeline_already_written(monkeypatch) -> None:
    world = _world(monkeypatch)
    _run(world, head=str(world.add_segments(5)))
    assert _timeline(world)["clock"] == {"kind": "epoch_utc"}
    world.platform.sources[(world.connector_id, world.source_ref)]["clock"] = {"kind": "epoch_tai"}
    _run(world, head=str(world.add_segments(5)))
    assert _timeline(world)["clock"] == {"kind": "epoch_tai"}


def test_a_source_no_tick_has_stamped_is_not_cut_on_a_guessed_clock(monkeypatch) -> None:
    world = _world(monkeypatch)
    del world.platform.sources[(world.connector_id, world.source_ref)]["clock"]
    with pytest.raises(NodePermanentError, match="SOURCE_CLOCK_MISSING"):
        _run(world, head=str(world.add_segments(5)))
    assert "mediaTimeline" not in world.platform.assets[SRC]


def _hhmm(position_ns: int) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(position_ns // NS, tz=UTC).strftime("%H:%M")
