"""Segment downloads beyond clips: stills, crops and page ranges (cutter faked)."""

from __future__ import annotations

from fractions import Fraction

import pytest
from domain.download_jobs import SelectionItem
from domain.download_render import (
    box_label,
    ffmpeg_args,
    frame_at,
    render_seconds,
    spec_signature,
)

from tests.assets.domain.download_fakes import OUT, SRC, Ctx, World

VIDEO_TECH = {
    "video": [{"frame_rate": 29.97}],
    "audio": [{"channels": 2}],
    "general": {"duration_seconds": 60},
}


def point(t, rate=1):
    return {"kind": "time_point", "time": {"value": t, "rate": rate}}


def region(x, y, w, h, frame_time=None):
    e = {"kind": "region", "box": {"x": x, "y": y, "width": w, "height": h}}
    if frame_time is not None:
        e["frameTime"] = {"value": frame_time, "rate": 1}
    return e


def pages(a, b):
    return {"kind": "page_range", "pageStart": a, "pageEnd": b}


def seg(asset_id, extent, **kw):
    return SelectionItem(asset_id=asset_id, extent=extent, **kw)


def world() -> World:
    w = World()
    w.asset(
        "v1",
        "Interview.mov",
        files={"v1/interview.mov": b"V" * 6000},
        technical=VIDEO_TECH,
        proxy=b"P" * 600,
    )
    w.asset("i1", "Poster.jpg", files={"i1/poster.jpg": b"I" * 1000}, asset_type="image")
    w.asset("d1", "Contract.pdf", files={"d1/contract.pdf": b"%PDF" * 100}, asset_type="document")
    w.asset(
        "s1",
        "Song.mp3",
        files={"s1/song.mp3": b"S" * 100},
        asset_type="audio",
        technical={"video": [], "audio": [{}]},
    )
    return w


class TestPure:
    def test_frame_at_seeks_a_quarter_frame_early(self) -> None:
        rate = Fraction(30000, 1001)
        f = frame_at(Fraction("10.01"), rate)
        assert f.frame == 300 and f.timecode == "00:00:10:00"
        assert f.seek_seconds == (Fraction(300) - Fraction(1, 4)) / rate
        assert frame_at(Fraction(0), rate).seek_seconds == 0

    def test_ffmpeg_args_for_a_still_and_a_crop(self) -> None:
        still = {"kind": "still", "seek_seconds": "1/4", "frame": 6}
        args = ffmpeg_args(still, "http://127.0.0.1:9/source", "/tmp/o")
        assert args[args.index("-ss") + 1] == "0.250000"
        assert args.index("-ss") < args.index("-i")
        assert args[-1] == "/tmp/o" and "-vf" not in args
        crop = {"kind": "crop", "box": {"x": "0.5", "y": "0", "width": "0.25", "height": "1"}}
        args = ffmpeg_args(crop, "u", "o")
        assert "-ss" not in args
        assert args[args.index("-vf") + 1] == (
            "crop=w='max(1,trunc(iw*0.25))':h='max(1,trunc(ih*1))'"
            ":x='trunc(iw*0.5)':y='trunc(ih*0)'"
        )
        with pytest.raises(ValueError):
            ffmpeg_args({"kind": "pages"}, "u", "o")

    def test_labels_signatures_and_seconds(self) -> None:
        assert box_label({"x": "0.25", "y": "0.1", "width": "0.5", "height": "0.333"}) == (
            "x25 y10 w50 h33.3"
        )
        a = {
            "kind": "pages",
            "media": "document",
            "quality": "viewing",
            "page_start": 1,
            "page_end": 2,
        }
        b = {**a, "page_end": 3}
        assert spec_signature(a) != spec_signature(b)
        assert render_seconds(a) == 0
        # Specs written before kinds existed keep their old signature.
        clip = {
            "media": "video",
            "quality": "viewing",
            "start_timecode": "a",
            "end_timecode": "b",
            "frame_rate": "25",
            "has_audio": True,
        }
        assert spec_signature(clip) == "video|viewing|a|b|25|True"


class TestSelection:
    def test_a_point_in_a_video_is_a_png_still(self) -> None:
        w = world()
        out = w.service.start(Ctx(), [seg("v1", point(10.01))])
        f = out["files"][0]
        assert f["archive_path"] == "Interview frame 00-00-10-00.png"
        assert f["content_type"] == "image/png"
        assert out["job"]["state"] == "rendering"

    def test_a_region_of_an_image_and_of_a_video_frame(self) -> None:
        w = world()
        out = w.service.start(
            Ctx(),
            [seg("i1", region(0.25, 0, 0.5, 0.5)), seg("v1", region(0, 0, 1, 0.5, frame_time=2))],
        )
        names = sorted(f["archive_path"] for f in out["files"])
        assert names == [
            "Interview frame 00-00-01-29 region x0 y0 w100 h50.png",
            "Poster region x25 y0 w50 h50.png",
        ]
        image = next(f for f in out["files"] if f["asset_id"] == "i1")
        assert image["size"] == 250  # a quarter of the source, until the real size is known

    def test_pages_of_a_pdf(self) -> None:
        w = world()
        out = w.service.start(Ctx(), [seg("d1", pages(3, 4)), seg("d1", pages(2, 2))])
        assert sorted(f["archive_path"] for f in out["files"]) == [
            "Contract page 2.pdf",
            "Contract pages 3-4.pdf",
        ]

    def test_pages_come_from_the_derived_pdf_when_the_original_is_office(self) -> None:
        w = World()
        w.storage.add(SRC, "d2/memo.docx", b"D" * 50)
        w.storage.add(SRC, "d2/memo.pdf", b"%PDF" * 10)
        w.assets.add_asset(
            "d2",
            "Memo.docx",
            [
                {
                    "id": "orig",
                    "purposes": ["source/original"],
                    "components": [{"uri": f"s3://{SRC}/d2/memo.docx", "size": 50}],
                },
                {
                    "id": "pdf",
                    "purposes": ["proxy/viewing"],  # what office-to-pdf registers
                    "components": [{"uri": f"s3://{SRC}/d2/memo.pdf", "size": 40}],
                },
            ],
            asset_type="document",
        )
        out = w.service.start(Ctx(), [seg("d2", pages(1, 1))])
        assert out["files"][0]["archive_path"] == "Memo page 1.pdf"
        w.queue.drain(w.worker)
        assert w.cutter.calls[0]["source"] == "d2/memo.pdf"

    def test_a_document_without_a_pdf_is_refused(self) -> None:
        w = World()
        w.asset("d3", "Sheet.xlsx", files={"d3/sheet.xlsx": b"X" * 5}, asset_type="document")
        w.asset("i1", "Poster.jpg", files={"i1/poster.jpg": b"I"}, asset_type="image")
        out = w.service.start(Ctx(), [seg("d3", pages(1, 1)), SelectionItem(asset_id="i1")])
        assert out["rejected"][0]["code"] == "SEGMENT_SOURCE_UNSUPPORTED"
        assert "PDF" in out["rejected"][0]["reason"]

    @pytest.mark.parametrize(
        ("asset", "extent", "code"),
        [
            ("s1", point(1), "SEGMENT_KIND_UNSUPPORTED"),  # a point in audio
            ("i1", point(1), "SEGMENT_KIND_UNSUPPORTED"),  # a point in a still image
            ("v1", pages(1, 1), "SEGMENT_KIND_UNSUPPORTED"),
            (
                "i1",
                {
                    "kind": "time_range",
                    "timeRange": {
                        "start_time": {"value": 0, "rate": 1},
                        "duration": {"value": 1, "rate": 1},
                    },
                },
                "SEGMENT_KIND_UNSUPPORTED",
            ),
            ("v1", point(61), "SEGMENT_OUT_OF_RANGE"),
            ("v1", region(0, 0, 1, 1, frame_time=75), "SEGMENT_OUT_OF_RANGE"),
        ],
    )
    def test_what_cannot_be_downloaded_is_a_named_rejection(self, asset, extent, code) -> None:
        w = world()
        out = w.service.start(Ctx(), [seg(asset, extent), SelectionItem(asset_id="d1")])
        assert out["rejected"][0]["code"] == code, out["rejected"]


class TestCut:
    def test_mixed_zip_with_a_clip_a_still_a_crop_and_pages(self) -> None:
        w = world()
        out = w.service.start(
            Ctx(),
            [
                seg(
                    "v1",
                    {
                        "kind": "time_range",
                        "timeRange": {
                            "start_time": {"value": 1, "rate": 1},
                            "duration": {"value": 1, "rate": 1},
                        },
                    },
                ),
                seg("v1", point(10.01)),
                seg("i1", region(0.25, 0, 0.5, 0.5)),
                seg("d1", pages(3, 4)),
            ],
        )
        job_id = out["job"]["job_id"]
        w.queue.drain(w.worker)
        job = w.jobs.get_job("t1", job_id)
        assert job["state"] == "ready", job
        assert (job["render_done"], job["render_failed"]) == (4, 0)
        assert len(w.render.jobs) == 1  # only the clip went to MediaConvert
        assert sorted(c["spec"]["kind"] for c in w.cutter.calls) == ["crop", "pages", "still"]
        z = w.zip_of(job_id)
        assert z.read("Interview frame 00-00-10-00.png") == b"still v1/proxy.mp4 300   "  # viewing
        assert z.read("Contract pages 3-4.pdf").endswith(b"3 4")
        assert z.testzip() is None
        assert not [k for (b, k) in w.storage.objects if b == OUT and "/render/" in k]

    def test_a_single_still_downloads_directly(self) -> None:
        w = world()
        out = w.service.start(Ctx(), [seg("v1", point(2))])
        w.queue.drain(w.worker)
        urls = w.service.mint_urls(Ctx(), out["job"]["job_id"])["files"]
        assert urls[0]["filename"] == "Interview frame 00-00-01-29.png"
        assert "/downloads/job1/clip-0.png" in urls[0]["url"]

    def test_a_failed_cut_is_left_out_with_its_reason(self) -> None:
        w = world()
        w.cutter.fail = "ffmpeg could not read the frame: Invalid data"
        out = w.service.start(Ctx(), [seg("v1", point(2)), SelectionItem(asset_id="d1")])
        w.queue.drain(w.worker)
        job = w.jobs.get_job("t1", out["job"]["job_id"])
        assert job["state"] == "ready" and job["file_count"] == 1
        assert job["rejected"][-1]["reason"].startswith("ffmpeg could not read")

    def test_a_transient_cut_error_is_retried(self) -> None:
        w = world()
        w.cutter.transient = 1
        out = w.service.start(Ctx(), [seg("v1", point(2))])
        w.worker.handle(w.queue.messages.pop(0))  # render -> one cut message
        cut = w.queue.messages.pop(0)
        with pytest.raises(Exception, match="throttled"):
            w.worker.handle(cut)  # left on the queue for SQS to redeliver
        assert w.jobs.get_job("t1", out["job"]["job_id"])["state"] == "rendering"
        w.worker.handle(cut)  # the redelivery
        w.queue.drain(w.worker)
        assert w.jobs.get_job("t1", "job1")["state"] == "ready"

    def test_a_redelivered_cut_counts_once(self) -> None:
        w = world()
        out = w.service.start(Ctx(), [seg("v1", point(2)), seg("v1", point(4))])
        w.worker.handle(w.queue.messages.pop(0))  # render: two cut messages
        first = w.queue.messages[0]
        w.worker.handle(first)
        w.worker.handle(first)
        assert w.jobs.get_job("t1", out["job"]["job_id"])["render_done"] == 1

    def test_the_sweep_resends_a_lost_cut(self) -> None:
        w = world()
        out = w.service.start(Ctx(), [seg("v1", point(2))])
        w.worker.handle(w.queue.messages.pop(0))
        w.queue.messages.clear()  # the cut message is lost
        w.now += 20 * 60
        w.worker.sweep()
        w.queue.drain(w.worker)
        assert w.jobs.get_job("t1", out["job"]["job_id"])["state"] == "ready"
        assert w.render.jobs == {}

    def test_kinds_count_against_segments_not_render_seconds(self) -> None:
        from domain.download_jobs import DownloadLimits
        from domain.download_service import DownloadLimitError

        w = World(limits=DownloadLimits(max_job_segments=2, max_render_seconds=60))
        w.asset("v1", "I.mov", technical=VIDEO_TECH)
        w.service.start(Ctx(), [seg("v1", point(1)), seg("v1", point(2))])
        with pytest.raises(DownloadLimitError):
            w.service.start(Ctx(), [seg("v1", point(t)) for t in (1, 2, 3)])
