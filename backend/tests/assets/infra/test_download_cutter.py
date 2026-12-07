"""DownloadCutter against a real static ffmpeg, a real pypdf, and moto S3.

The frame fixture carries its own frame number as a 12-bit barcode, so a still is
checked by decoding which frame it is, not by trusting a timestamp.
"""

from __future__ import annotations

import io
import subprocess
from fractions import Fraction

import boto3
import pytest
from domain.download_ports import CutError
from domain.download_render import RenderKind, RenderMedia, RenderQuality, cut_spec, frame_at
from moto import mock_aws

imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
pypdf = pytest.importorskip("pypdf")
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
BUCKET = "src"
W, H = 384, 96
BARCODE = (
    "geq=lum='if(gt(Y,0)*lt(Y,96)*eq(mod(floor(N/pow(2,11-floor(X/32))),2),1),235,16)'"
    ":cb=128:cr=128"
)


def _frame_number(png: bytes, width: int = W, row: int = 48) -> int:
    raw = subprocess.run(
        [FFMPEG, "-v", "error", "-i", "-", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        input=png,
        capture_output=True,
        check=True,
    ).stdout
    value = 0
    for bit in range(12):
        value = (value << 1) | (1 if raw[row * width + bit * 32 + 16] > 128 else 0)
    return value


def _png_size(png: bytes) -> tuple[int, int]:
    return int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")


@pytest.fixture(scope="module")
def video(tmp_path_factory) -> bytes:
    path = tmp_path_factory.mktemp("cut") / "frames.mp4"
    subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=black:s={W}x{H}:r=30000/1001:d=12,format=yuv420p,{BARCODE}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "12",
            "-g",
            "48",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


@pytest.fixture
def s3(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.create_bucket(Bucket="out")
        yield client


def _cutter(s3):
    from infra.download_cutter import DownloadCutter

    return DownloadCutter(s3=s3, ffmpeg=FFMPEG)


def _run(s3, spec, key, content_type="image/png") -> bytes:
    _cutter(s3).cut(
        spec,
        source_bucket=BUCKET,
        source_key=key,
        output_bucket="out",
        output_key="o",
        content_type=content_type,
    )
    obj = s3.get_object(Bucket="out", Key="o")
    assert obj["ContentType"] == content_type
    return obj["Body"].read()


RATE = Fraction(30000, 1001)


@pytest.mark.parametrize(
    "t", [Fraction(0), Fraction("0.01"), Fraction(301) / RATE, Fraction("7.7")]
)
def test_a_still_is_exactly_the_frame_shown_at_the_time(s3, video, t) -> None:
    s3.put_object(Bucket=BUCKET, Key="v.mp4", Body=video)
    frame = frame_at(t, RATE)
    spec = cut_spec(
        kind=RenderKind.STILL,
        media=RenderMedia.VIDEO,
        quality=RenderQuality.ORIGINAL,
        ref_key="k",
        extent={},
        source_uri="s3://src/v.mp4",
        frame=frame,
        rate=RATE,
    )
    png = _run(s3, spec, "v.mp4")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert _frame_number(png) == frame.frame


def test_a_crop_of_a_video_frame(s3, video) -> None:
    s3.put_object(Bucket=BUCKET, Key="v.mp4", Body=video)
    frame = frame_at(Fraction(5), RATE)
    spec = cut_spec(
        kind=RenderKind.CROP,
        media=RenderMedia.VIDEO,
        quality=RenderQuality.ORIGINAL,
        ref_key="k",
        extent={},
        source_uri="u",
        frame=frame,
        rate=RATE,
        box={"x": "0", "y": "0", "width": "1", "height": "0.5"},
    )
    png = _run(s3, spec, "v.mp4")
    assert _png_size(png) == (W, H // 2)
    assert _frame_number(png, row=24) == frame.frame


def test_a_crop_of_an_image(s3, tmp_path) -> None:
    img = tmp_path / "quad.png"
    subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=200x100,format=rgb24",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=200x100,format=rgb24",
            "-filter_complex",
            "[0][1]hstack",
            "-frames:v",
            "1",
            str(img),
        ],
        check=True,
    )
    s3.put_object(Bucket=BUCKET, Key="i.png", Body=img.read_bytes())
    spec = cut_spec(
        kind=RenderKind.CROP,
        media=RenderMedia.IMAGE,
        quality=RenderQuality.ORIGINAL,
        ref_key="k",
        extent={},
        source_uri="u",
        box={"x": "0.5", "y": "0.25", "width": "0.25", "height": "0.5"},
    )
    png = _run(s3, spec, "i.png")
    assert _png_size(png) == (100, 50)
    raw = subprocess.run(
        [FFMPEG, "-v", "error", "-i", "-", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        input=png,
        capture_output=True,
        check=True,
    ).stdout
    assert tuple(raw[:3]) == (0, 0, 255)  # the right half is blue


def test_bytes_ffmpeg_cannot_read_are_a_permanent_failure(s3) -> None:
    s3.put_object(Bucket=BUCKET, Key="bad.mp4", Body=b"not a video" * 100)
    spec = cut_spec(
        kind=RenderKind.STILL,
        media=RenderMedia.VIDEO,
        quality=RenderQuality.VIEWING,
        ref_key="k",
        extent={},
        source_uri="u",
        frame=frame_at(Fraction(1), RATE),
        rate=RATE,
    )
    with pytest.raises(CutError) as info:
        _run(s3, spec, "bad.mp4")
    assert info.value.permanent and "ffmpeg could not read the frame" in str(info.value)


def test_a_missing_source_is_permanent(s3) -> None:
    spec = {"kind": "still", "seek_seconds": "0", "frame": 0}
    with pytest.raises(CutError) as info:
        _run(s3, spec, "gone.mp4")
    assert info.value.permanent


def _pdf(sizes: list[int]) -> bytes:
    writer = pypdf.PdfWriter()
    for width in sizes:
        writer.add_blank_page(width=width, height=100)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _pages_spec(a: int, b: int) -> dict:
    return cut_spec(
        kind=RenderKind.PAGES,
        media=RenderMedia.DOCUMENT,
        quality=RenderQuality.VIEWING,
        ref_key="k",
        extent={},
        source_uri="u",
        pages=(a, b),
    )


def test_pages_are_the_ones_asked_for(s3) -> None:
    s3.put_object(Bucket=BUCKET, Key="d.pdf", Body=_pdf([101, 102, 103, 104, 105]))
    out = pypdf.PdfReader(io.BytesIO(_run(s3, _pages_spec(2, 4), "d.pdf", "application/pdf")))
    assert [int(p.mediabox.width) for p in out.pages] == [102, 103, 104]


def test_a_range_past_the_end_is_clamped_or_refused(s3) -> None:
    s3.put_object(Bucket=BUCKET, Key="d.pdf", Body=_pdf([101, 102]))
    out = pypdf.PdfReader(io.BytesIO(_run(s3, _pages_spec(2, 9), "d.pdf", "application/pdf")))
    assert len(out.pages) == 1
    with pytest.raises(CutError, match="has 2 page"):
        _run(s3, _pages_spec(3, 3), "d.pdf", "application/pdf")


def test_a_file_that_is_not_a_pdf_is_permanent(s3) -> None:
    s3.put_object(Bucket=BUCKET, Key="d.pdf", Body=b"%PDF-1.4 garbage")
    with pytest.raises(CutError) as info:
        _run(s3, _pages_spec(1, 1), "d.pdf", "application/pdf")
    assert info.value.permanent
