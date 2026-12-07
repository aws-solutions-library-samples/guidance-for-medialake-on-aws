"""Segment downloads: rendered clips in zips and on their own (MediaConvert faked)."""

from __future__ import annotations

from fractions import Fraction

import pytest
from domain.download_jobs import DownloadFile, DownloadLimits, SelectionItem
from domain.download_render import (
    RenderMedia,
    RenderQuality,
    audio_window,
    build_job_settings,
    estimate_bytes,
    snap_frame_rate,
    video_window,
)
from domain.download_service import DownloadLimitError, apply_head, restore_options

from tests.assets.domain.download_fakes import OUT, SRC, Ctx, World

VIDEO_TECH = {
    "video": [{"frame_rate": 29.97, "frame_rate_mode": "CFR"}],
    "audio": [{"channels": 2}],
    "general": {"duration_seconds": 60},
}
AUDIO_TECH = {"video": [], "audio": [{"channels": 2}], "general": {"duration_seconds": 60}}


def tr(start, duration, rate=1):
    return {
        "kind": "time_range",
        "timeRange": {
            "start_time": {"value": start, "rate": rate},
            "duration": {"value": duration, "rate": rate},
        },
    }


def seg(asset_id, extent, **kw):
    return SelectionItem(asset_id=asset_id, extent=extent, **kw)


def video_world(**kw) -> World:
    w = World(**kw)
    w.asset(
        "v1",
        "Interview.mov",
        files={"v1/interview.mov": b"V" * 6000},
        technical=VIDEO_TECH,
        proxy=b"P" * 600,
        proxy_technical=VIDEO_TECH,
    )
    return w


# ---------------------------------------------------------------------------
# Timing (the spike's numbers, verified frame-exact on a test deployment)
# ---------------------------------------------------------------------------


class TestWindows:
    def test_ntsc_rates_snap_to_their_exact_rationals(self) -> None:
        assert snap_frame_rate(29.97) == Fraction(30000, 1001)
        assert snap_frame_rate("23.976") == Fraction(24000, 1001)
        assert snap_frame_rate(59.94) == Fraction(60000, 1001)
        assert snap_frame_rate(25) == 25 and snap_frame_rate(30) == 30
        assert snap_frame_rate(0) is None and snap_frame_rate("x") is None
        assert snap_frame_rate(None) is None and snap_frame_rate(True) is None

    def test_2997_window_matches_the_dev15_spike(self) -> None:
        w = video_window(Fraction("10.01"), Fraction("12.345"), Fraction(30000, 1001))
        assert (w.first, w.last) == (300, 369)
        assert (w.start_timecode, w.end_timecode) == ("00:00:10:00", "00:00:12:09")

    def test_25_window_matches_the_dev15_spike(self) -> None:
        w = video_window(Fraction("7.3"), Fraction("9.5"), Fraction(25))
        assert (w.first, w.last) == (182, 237)
        assert (w.start_timecode, w.end_timecode) == ("00:00:07:07", "00:00:09:12")

    def test_an_exact_frame_boundary_does_not_move(self) -> None:
        rate = Fraction(30000, 1001)
        start = Fraction(301) / rate  # exactly frame 301
        end = Fraction(311) / rate  # exactly frame 311: excluded
        w = video_window(start, end, rate)
        assert (w.first, w.last) == (301, 310)

    def test_a_window_under_one_frame_renders_that_frame(self) -> None:
        w = video_window(Fraction("1.001"), Fraction("1.002"), Fraction(25))
        assert w.first == w.last == 25

    def test_long_ntsc_clip_does_not_drift(self) -> None:
        rate = Fraction(30000, 1001)
        w = video_window(Fraction(3600), Fraction(3601), rate)
        # 1 hour of 29.97 is 107,892 frames, labelled 00:59:56;12-ish in a 30 base.
        assert w.first == 107_892
        assert w.start_timecode == "00:59:56:12"

    def test_audio_counts_hundredths(self) -> None:
        w = audio_window(Fraction("9.8"), Fraction("10.5"))
        assert (w.start_timecode, w.end_timecode) == ("00:00:09:80", "00:00:10:50")
        assert w.duration_seconds == Fraction("0.7")

    def test_audio_rounds_outward(self) -> None:
        w = audio_window(Fraction("1.234"), Fraction("2.001"))
        assert (w.start_timecode, w.end_timecode) == ("00:00:01:23", "00:00:02:01")

    def test_reversed_window_is_refused(self) -> None:
        with pytest.raises(ValueError):
            video_window(Fraction(2), Fraction(1), Fraction(25))


class TestSettings:
    def _spec(self, **kw):
        base = {
            "media": "video",
            "quality": "viewing",
            "start_timecode": "00:00:10:00",
            "end_timecode": "00:00:12:09",
            "has_audio": True,
            "source_uri": "s3://src/a.mov",
        }
        return {**base, **kw}

    def test_video_clip_is_zero_based_with_a_known_output_key(self) -> None:
        s = build_job_settings(self._spec(), output_bucket="out", output_key="w/render/3.mp4")
        inp = s["Inputs"][0]
        assert inp["TimecodeSource"] == "ZEROBASED"
        assert inp["InputClippings"] == [
            {"StartTimecode": "00:00:10:00", "EndTimecode": "00:00:12:09"}
        ]
        group = s["OutputGroups"][0]
        assert group["OutputGroupSettings"]["FileGroupSettings"]["Destination"] == (
            "s3://out/w/render/3"
        )
        out = group["Outputs"][0]
        assert out["Extension"] == "mp4" and "NameModifier" not in out
        assert out["VideoDescription"]["CodecSettings"]["Codec"] == "H_264"
        assert out["AudioDescriptions"][0]["CodecSettings"]["Codec"] == "AAC"

    def test_silent_video_has_no_audio_selector(self) -> None:
        s = build_job_settings(self._spec(has_audio=False), output_bucket="o", output_key="k/1.mp4")
        assert "AudioSelectors" not in s["Inputs"][0]
        assert "AudioDescriptions" not in s["OutputGroups"][0]["Outputs"][0]

    def test_original_audio_is_wav_and_has_no_video(self) -> None:
        s = build_job_settings(
            self._spec(media="audio", quality="original"), output_bucket="o", output_key="k/1.wav"
        )
        out = s["OutputGroups"][0]["Outputs"][0]
        assert "VideoSelector" not in s["Inputs"][0]
        assert out["ContainerSettings"]["Container"] == "RAW"
        assert out["AudioDescriptions"][0]["CodecSettings"]["Codec"] == "WAV"

    def test_original_video_is_higher_quality(self) -> None:
        view = build_job_settings(self._spec(), output_bucket="o", output_key="a.mp4")
        orig = build_job_settings(
            self._spec(quality="original"), output_bucket="o", output_key="a.mp4"
        )

        def qvbr(s):
            codec = s["OutputGroups"][0]["Outputs"][0]["VideoDescription"]["CodecSettings"]
            return codec["H264Settings"]["QvbrSettings"]["QvbrQualityLevel"]

        assert qvbr(orig) > qvbr(view)

    def test_estimate_is_proportional_to_duration(self) -> None:
        est = estimate_bytes(
            media=RenderMedia.VIDEO,
            quality=RenderQuality.VIEWING,
            seconds=Fraction(6),
            source_bytes=600,
            source_seconds=60,
        )
        assert est == 60


# ---------------------------------------------------------------------------
# Flows
# ---------------------------------------------------------------------------


class TestSelection:
    def test_a_clip_alone_becomes_a_job_named_by_its_timecodes(self) -> None:
        w = video_world()
        out = w.service.start(Ctx(), [seg("v1", tr(10.01, 2.335))])
        assert out["mode"] == "job" and out["job"]["state"] == "rendering"
        assert out["job"]["kind"] == "direct" and out["job"]["render_total"] == 1
        f = out["files"][0]
        assert f["archive_path"] == "Interview 00-00-10-00 to 00-00-12-09.mp4"
        assert f["segment"]["start_timecode"] == "00:00:10:00"
        assert f["size_estimated"] is True
        assert w.queue.messages == [{"type": "render", "tenant_id": "t1", "job_id": "job1"}]

    def test_viewing_cuts_the_proxy_and_original_cuts_the_original(self) -> None:
        w = video_world()
        w.service.start(Ctx(), [seg("v1", tr(1, 1))])
        w.queue.drain(w.worker)
        spec = w.render.jobs["mc-1"]["settings"]["Inputs"][0]["FileInput"]
        assert spec == f"s3://{SRC}/v1/proxy.mp4"
        w.service.start(Ctx(), [seg("v1", tr(1, 1), quality="original")])
        w.queue.drain(w.worker)
        assert w.render.jobs["mc-2"]["settings"]["Inputs"][0]["FileInput"] == (
            f"s3://{SRC}/v1/interview.mov"
        )

    def test_other_extent_kinds_are_rejected_per_item(self) -> None:
        w = video_world()
        w.asset("a2", "Still.png", files={"a2/still.png": b"i" * 9})
        out = w.service.start(
            Ctx(),
            [
                # A region of a video needs the frame it is on.
                seg("v1", {"kind": "region", "box": {"x": 0, "y": 0, "width": 1, "height": 1}}),
                SelectionItem(asset_id="a2"),
            ],
        )
        assert out["mode"] == "direct"
        assert out["rejected"][0]["code"] == "SEGMENT_KIND_UNSUPPORTED"
        assert out["rejected"][0]["extent"]["kind"] == "region"

    def test_malformed_segment_is_rejected_not_a_500(self) -> None:
        w = video_world()
        w.asset("a2", "Still.png", files={"a2/still.png": b"i" * 9})
        bad = {"kind": "time_range", "timeRange": {"start_time": {"value": 1, "rate": 1}}}
        out = w.service.start(Ctx(), [seg("v1", bad), SelectionItem(asset_id="a2")])
        assert out["rejected"][0]["code"] == "INVALID_SEGMENT"

    def test_unknown_frame_rate_is_refused(self) -> None:
        w = World()
        w.asset("v1", "X.mov", technical={"video": [{"width": 10}], "audio": []})
        w.asset("a2", "Still.png", files={"a2/still.png": b"i" * 9})
        out = w.service.start(Ctx(), [seg("v1", tr(1, 1)), SelectionItem(asset_id="a2")])
        assert out["rejected"][0]["code"] == "FRAME_RATE_UNKNOWN"

    def test_start_past_the_media_is_refused_and_the_end_is_clamped(self) -> None:
        w = video_world()
        w.asset("a2", "Still.png", files={"a2/still.png": b"i" * 9})
        out = w.service.start(Ctx(), [seg("v1", tr(61, 2)), SelectionItem(asset_id="a2")])
        assert out["rejected"][0]["code"] == "SEGMENT_OUT_OF_RANGE"
        out = w.service.start(Ctx(), [seg("v1", tr(59, 10))])
        # 60 s at 29.97 ends inside frame 1798 (00:00:59;28 in a 30 base), the last frame.
        assert out["files"][0]["segment"]["end_timecode"] == "00:00:59:28"

    def test_audio_segment_cuts_hundredths_and_original_is_wav(self) -> None:
        w = World()
        w.asset(
            "s1",
            "Song.mp3",
            files={"s1/song.mp3": b"S" * 600},
            technical=AUDIO_TECH,
            asset_type="audio",
        )
        out = w.service.start(Ctx(), [seg("s1", tr(9.8, 0.7), quality="original")])
        f = out["files"][0]
        assert f["archive_path"] == "Song 00-00-09-80 to 00-00-10-50.wav"
        assert f["content_type"] == "audio/wav"

    def test_same_segment_twice_is_one_job_different_ranges_two_files(self) -> None:
        w = video_world()
        a = w.service.start(Ctx(), [seg("v1", tr(1, 1))])
        b = w.service.start(Ctx(), [seg("v1", tr(1, 1))])
        assert b["reused"] is True and b["job"]["job_id"] == a["job"]["job_id"]
        both = w.service.start(Ctx(), [seg("v1", tr(1, 1)), seg("v1", tr(5, 1))])
        assert both["job"]["file_count"] == 2 and both["job"]["kind"] == "zip"

    def test_segment_limits(self) -> None:
        w = video_world(limits=DownloadLimits(max_job_segments=2))
        with pytest.raises(DownloadLimitError):
            w.service.start(Ctx(), [seg("v1", tr(i, 1)) for i in range(3)])
        w = video_world(limits=DownloadLimits(max_render_seconds=5))
        with pytest.raises(DownloadLimitError):
            w.service.start(Ctx(), [seg("v1", tr(0, 3)), seg("v1", tr(10, 3))])


class TestRender:
    def test_mixed_zip_holds_whole_assets_and_rendered_clips(self) -> None:
        w = video_world()
        w.asset("a2", "Still.png", files={"a2/still.png": b"i" * 9})
        out = w.service.start(
            Ctx(),
            [SelectionItem(asset_id="a2"), seg("v1", tr(1, 1)), seg("v1", tr(5, 2))],
        )
        job_id = out["job"]["job_id"]
        w.queue.drain(w.worker)
        job = w.jobs.get_job("t1", job_id)
        assert job["state"] == "ready", job
        z = w.zip_of(job_id)
        names = sorted(z.namelist())
        assert names == [
            "Interview 00-00-00-29 to 00-00-01-29.mp4",
            "Interview 00-00-04-29 to 00-00-06-29.mp4",
            "Still.png",
        ]
        assert z.read(names[0]).startswith(b"CLIP s3://ingest-bucket/v1/proxy.mp4 00:00:00:29")
        assert z.testzip() is None
        # The clips' scratch is gone with the job's work prefix.
        assert not [k for (b, k) in w.storage.objects if b == OUT and "/render/" in k]
        # The real size replaced the estimate.
        assert job["total_bytes"] == sum(i.file_size for i in z.infolist())

    def test_one_clip_is_delivered_directly(self) -> None:
        w = video_world()
        out = w.service.start(Ctx(), [seg("v1", tr(1, 1))])
        job_id = out["job"]["job_id"]
        w.queue.drain(w.worker)
        assert w.jobs.get_job("t1", job_id)["state"] == "ready"
        urls = w.service.mint_urls(Ctx(), job_id)["files"]
        assert urls[0]["filename"] == "Interview 00-00-00-29 to 00-00-01-29.mp4"
        assert urls[0]["url"].startswith(
            f"https://signed.example/{OUT}/tenants/t1/downloads/{job_id}/clip-0.mp4"
        )
        assert [e.__class__.__name__ for e in w.events] == ["DownloadReady"]
        # Removing the finished job removes its clip too.
        w.service.cancel(Ctx(), job_id)
        assert not [k for (b, k) in w.storage.objects if b == OUT and "clip-" in k]

    def test_a_failed_clip_is_left_out_with_its_reason(self) -> None:
        w = video_world()
        w.asset("a2", "Still.png", files={"a2/still.png": b"i" * 9})
        w.render.fail_next = "Unsupported codec"
        out = w.service.start(Ctx(), [seg("v1", tr(1, 1)), SelectionItem(asset_id="a2")])
        w.queue.drain(w.worker)
        job = w.jobs.get_job("t1", out["job"]["job_id"])
        assert job["state"] == "ready"
        assert job["file_count"] == 1
        assert job["rejected"][-1]["code"] == "RENDER_FAILED"
        assert job["rejected"][-1]["reason"] == "Unsupported codec"
        assert job["rejected"][-1]["extent"]["kind"] == "time_range"
        assert w.zip_of(job["job_id"]).namelist() == ["Still.png"]

    def test_nothing_rendered_fails_the_job(self) -> None:
        w = video_world()
        w.render.reject = "Invalid input"
        out = w.service.start(Ctx(), [seg("v1", tr(1, 1)), seg("v1", tr(3, 1))])
        w.queue.drain(w.worker)
        job = w.jobs.get_job("t1", out["job"]["job_id"])
        assert job["state"] == "failed" and job["error_code"] == "RENDER_FAILED"
        assert "Invalid input" in job["error_message"]
        assert [e.__class__.__name__ for e in w.events] == ["DownloadFailed"]

    def test_redelivered_messages_render_and_count_once(self) -> None:
        w = video_world()
        w.asset("a2", "Still.png", files={"a2/still.png": b"i" * 9})
        out = w.service.start(Ctx(), [seg("v1", tr(1, 1)), SelectionItem(asset_id="a2")])
        job_id = out["job"]["job_id"]
        render = w.queue.messages.pop(0)
        w.worker.handle(render)
        w.worker.handle(render)  # SQS redelivery
        assert len(w.render.jobs) == 1
        done = w.queue.messages.pop(0)
        w.worker.handle(done)
        assert w.jobs.get_job("t1", job_id)["render_done"] == 1
        w.queue.drain(w.worker)
        assert w.jobs.get_job("t1", job_id)["state"] == "ready"

    def test_cancel_stops_renders_and_ignores_late_events(self) -> None:
        w = video_world()
        w.render.auto = False
        out = w.service.start(Ctx(), [seg("v1", tr(1, 1)), seg("v1", tr(3, 1))])
        job_id = out["job"]["job_id"]
        w.queue.drain(w.worker)
        w.service.cancel(Ctx(), job_id)
        w.queue.drain(w.worker)
        assert sorted(w.render.cancelled) == ["mc-1", "mc-2"]
        w.render.finish("mc-1")  # a completion that was already in flight
        w.queue.drain(w.worker)
        assert w.jobs.get_job("t1", job_id)["state"] == "cancelled"

    def test_sweep_recovers_a_lost_completion(self) -> None:
        w = video_world()
        w.render.auto = False
        out = w.service.start(Ctx(), [seg("v1", tr(1, 1))])
        job_id = out["job"]["job_id"]
        w.queue.drain(w.worker)
        w.render.finish("mc-1", notify=False)  # the EventBridge event never arrives
        w.now += 10 * 60
        assert w.worker.sweep()["renders_rechecked"] == 0  # not quiet long enough
        w.now += 10 * 60
        assert w.worker.sweep()["renders_rechecked"] == 1
        w.queue.drain(w.worker)
        assert w.jobs.get_job("t1", job_id)["state"] == "ready"

    def test_sweep_resends_a_lost_render_message(self) -> None:
        w = video_world()
        out = w.service.start(Ctx(), [seg("v1", tr(1, 1))])
        w.queue.messages.clear()
        w.now += 20 * 60
        w.worker.sweep()
        w.queue.drain(w.worker)
        assert w.jobs.get_job("t1", out["job"]["job_id"])["state"] == "ready"

    def test_renders_that_never_finish_time_out(self) -> None:
        w = video_world()
        w.render.auto = False
        out = w.service.start(Ctx(), [seg("v1", tr(1, 1))])
        w.queue.drain(w.worker)
        w.now += 7 * 3600
        w.worker.sweep()
        job = w.jobs.get_job("t1", out["job"]["job_id"])
        assert job["state"] == "failed" and job["error_code"] == "RENDER_TIMEOUT"
        assert w.render.cancelled == ["mc-1"]

    def test_archived_source_restores_then_renders(self) -> None:
        w = World()
        w.asset(
            "v1",
            "Cold.mov",
            files={"v1/cold.mov": b"C" * 3000},
            technical=VIDEO_TECH,
            storage_class="GLACIER",
        )
        ask = w.service.start(Ctx(), [seg("v1", tr(1, 1))])
        assert ask["mode"] == "restore_required"
        assert ask["restore"]["total_bytes"] == 3000  # the source, not the clip estimate
        out = w.service.start(Ctx(), [seg("v1", tr(1, 1))], restore_tier="Standard")
        job_id = out["job"]["job_id"]
        assert out["job"]["state"] == "restoring"
        w.queue.drain(w.worker)
        assert w.render.jobs == {}  # nothing is cut before the bytes are back
        w.storage.finish_restores()
        w.now += 6 * 3600
        w.worker.sweep()
        assert w.jobs.get_job("t1", job_id)["state"] == "rendering"
        w.queue.drain(w.worker)
        assert w.jobs.get_job("t1", job_id)["state"] == "ready"

    def test_sidecar_says_exactly_what_was_cut(self) -> None:
        import json

        w = video_world()
        out = w.service.start(Ctx(), [seg("v1", tr(1, 1))], include_metadata=True)
        w.queue.drain(w.worker)
        z = w.zip_of(out["job"]["job_id"])
        sidecar = json.loads(z.read("Interview 00-00-00-29 to 00-00-01-29.metadata.json"))
        segment = sidecar["files"][0]["segment"]
        assert segment["startTimecode"] == "00:00:00:29"  # 1.000 s is inside frame 29
        assert segment["frameRate"] == "30000/1001"
        assert segment["ref"]["extent"]["kind"] == "time_range"
        assert segment["refKey"] == "ASEG#v1#T#0000000001000000#0000000002000000"


def test_apply_head_keeps_a_clip_estimate_and_records_the_source_size() -> None:
    f = DownloadFile(
        index=0,
        asset_id="a",
        archive_path="c.mp4",
        bucket="b",
        key="k",
        size=10,
        content_type="video/mp4",
        render={"media": "video"},
        render_state="pending",
    )
    apply_head(f, {"size": 9999, "etag": "e", "content_type": "video/quicktime"})
    assert (f.size, f.source_size, f.content_type) == (10, 9999, "video/mp4")
    f.restore_state = "required"
    f.family = "GLACIER"
    assert restore_options([f])["total_bytes"] == 9999


def test_a_render_mediaconvert_has_forgotten_is_settled_as_failed() -> None:
    from domain.download_ports import RenderRejectedError

    w = video_world()
    w.asset("a2", "Still.png", files={"a2/still.png": b"i" * 9})
    w.render.auto = False
    out = w.service.start(Ctx(), [seg("v1", tr(1, 1)), SelectionItem(asset_id="a2")])
    w.queue.drain(w.worker)

    def gone(_job_id):
        raise RenderRejectedError("Job not found")

    w.render.status = gone
    w.worker.handle(
        {
            "type": "render_done",
            "tenant_id": "t1",
            "job_id": "job1",
            "file_index": 0,
            "mc_job_id": "mc-1",
        }
    )
    w.queue.drain(w.worker)
    job = w.jobs.get_job("t1", out["job"]["job_id"])
    assert job["state"] == "ready" and job["rejected"][-1]["reason"] == "Job not found"
