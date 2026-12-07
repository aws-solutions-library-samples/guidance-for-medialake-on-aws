"""One ffmpeg encode into MP4 analysis clips plus a growing fragmented MP4.

The ``tee`` muxer writes both outputs from ONE encode:

* ``segment`` → ``clip_%05d.mp4``: self-contained conventional MP4s (``+faststart``,
  timestamps reset to zero per clip), cut at the forced keyframes every
  ``clip_seconds``. ``clips.csv`` gets a row per CLOSED clip: ``file,start,end`` in
  source seconds — the clip's place on the asset's timeline.
* ``mp4`` with ``+frag_keyframe+delay_moov+default_base_moof`` → ``full.fmp4``: decodable
  as it grows; remuxed to a conventional ``faststart`` MP4 when the upload is complete.

Clips are a whole number of embedding segments (``segment_seconds``, Marengo's fixed
segmentation length) and a keyframe opens every segment, so a clip embedded with
fixed segmentation yields segments that sit on one grid across the whole asset:
clip 1's first segment starts where clip 0's last one ended.
"""

from __future__ import annotations

import csv
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class EncodeSettings:
    """Encode settings. Defaults match the Default Video Pipeline's MediaConvert proxy
    (``proxy-1080p-padded``: H.264 High, QVBR 7 capped at 8 Mbps, 1080 lines, AAC
    stereo 128 kbps at 48 kHz, deinterlaced, short video padded with black)."""

    clip_seconds: int = 30
    max_height: int = 1080
    crf: int = 20
    preset: str = "veryfast"
    max_bitrate_kbps: int = 8000
    audio_bitrate_kbps: int = 128
    audio_sample_rate: int = 48000
    pad_video: bool = True
    #: The embedding segment length; also the longest gap between keyframes.
    #: MediaConvert's proxy put a keyframe every 6 s (measured on the same source), and 6
    #: is Marengo's default fixed segment, so one setting serves both.
    segment_seconds: int = 6


def aligned_clip_seconds(clip_seconds: int, segment_seconds: int) -> int:
    """``clip_seconds`` rounded to the nearest whole number of segments (at least one).

    A clip that is not a multiple of the segment would end in a short segment, and the
    next clip's segments would start off the grid: 30 s clips of 7 s segments give
    segments at 28-30 and then 30-37, so the same moment is cut differently depending on
    which clip it fell in.
    """
    segments = max(1, round(clip_seconds / segment_seconds))
    return segments * segment_seconds


@dataclass(frozen=True)
class Clip:
    index: int
    path: Path
    start_seconds: float
    end_seconds: float


def video_filter(s: EncodeSettings, pad_seconds: float = 0.0) -> str:
    """Deinterlace, pad, then scale, in the order MediaConvert applies them.

    - ``bwdif`` with ``deint=interlaced`` only touches frames flagged interlaced, the
      equivalent of MediaConvert's ``Deinterlacer`` with ``Control: NORMAL``
      (motion-adaptive, like its ``INTERPOLATE`` algorithm). Progressive frames pass
      through untouched.
    - ``tpad`` adds black frames so the video lasts as long as the audio, the
      equivalent of ``PadVideo: BLACK`` (without it players stop at the end of the
      video track and the rest of the audio is unreachable).
    - The scale sets the output height to ``max_height`` with the width following the
      aspect ratio, as MediaConvert does for a ``Height`` with no ``Width``; Lanczos
      stands in for its ``AntiAlias``.
    """
    steps = ["bwdif=mode=send_frame:parity=auto:deint=interlaced"]
    if pad_seconds > 0:
        steps.append(f"tpad=stop_mode=add:stop_duration={pad_seconds:.3f}:color=black")
    steps.append(f"scale=-2:{s.max_height}:flags=lanczos")
    return ",".join(steps)


def keyframe_expr(clip_seconds: int, segment_seconds: int = 6) -> str:
    """Force a keyframe at every embedding segment boundary, which includes every clip
    boundary because a clip is a whole number of segments.

    The keyframes sit on the source-time grid ``n * segment_seconds`` rather than
    ``segment_seconds`` after the previous one, so a scene-cut keyframe in between
    never shifts the grid. The small epsilon keeps a boundary that lands a rounding
    error early from slipping a frame.
    """
    del clip_seconds  # a multiple of segment_seconds; kept for the call sites' clarity
    g, e = segment_seconds, 0.001
    return f"expr:gte(t+{e},n_forced*{g})"


def build_command(
    ffmpeg: str, source_url: str, workdir: Path, s: EncodeSettings, pad_seconds: float = 0.0
) -> list[str]:
    """The ffmpeg argv for the streaming encode."""
    clip_pattern = workdir / "clip_%05d.mp4"
    clips_csv = workdir / "clips.csv"
    full = workdir / "full.fmp4"
    # segment_time_delta: with B-frames the forced keyframe's timestamp lands a frame
    # after the boundary the segment muxer compares against, so it skipped the first cut
    # and clip 0 ran to the next natural keyframe (38.4 s, found in the spike). The delta
    # lets it cut at a keyframe up to half a second off the boundary.
    # avoid_negative_ts=disabled on both outputs: by default the muxer shifts the
    # B-frame-delayed timestamps forward by the delay (2 frames), so the clip list read
    # 30.067 s where the clip really starts on source frame 900 (30.000 s), and clip 0
    # started 0.066 s late. Leaving the negative DTS alone keeps both in source time.
    segment = (
        f"[f=segment:avoid_negative_ts=disabled:segment_time={s.clip_seconds}"
        f":segment_time_delta=0.5:segment_format=mp4"
        f":segment_format_options=movflags=+faststart:reset_timestamps=1"
        f":segment_list={clips_csv}:segment_list_type=csv"
        f":segment_list_flags=live]{clip_pattern}"
    )
    # delay_moov, not empty_moov: the header is written after the first fragment, once the
    # encoder's B-frame delay is known, so it carries the edit list that starts the video
    # at 0. With empty_moov the video started 2 frames (0.066 s) after the audio, which
    # survived the remux and put every frame off by two against the source.
    fragmented = (
        f"[f=mp4:avoid_negative_ts=disabled"
        f":movflags=+frag_keyframe+delay_moov+default_base_moof]{full}"
    )
    # The audio once more, as raw self-framing ADTS, for the transcript stems
    # (stems.StemCutter). onfail=ignore: a source with no audio has no stream for
    # this output to select, and that must not fail the encode. flush_packets: without
    # it the file grew in 256 KB bursts (~16 s of audio), so a stem waited that long.
    adts = f"[f=adts:select=a:onfail=ignore:flush_packets=1]{workdir / 'audio.aac'}"
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "warning",
        "-stats_period",
        "5",
        "-progress",
        str(workdir / "progress.txt"),
        # The spool server holds a read open while bytes are missing; never time out on it.
        "-rw_timeout",
        "0",
        # Non-seekable on purpose. With a seekable input the MP4 demuxer jumps to the end
        # of the `mdat` box (the end of the file) as soon as it reads the box header, to
        # look for further top-level boxes, and that read cannot be answered until the
        # upload completes, so nothing was decoded early (found in the spike). A source
        # streamed here has its `moov` before `mdat`, so reading forward is all it needs.
        "-seekable",
        "0",
        "-i",
        source_url,
        "-map",
        "0:v:0?",
        "-map",
        "0:a:0?",
        "-vf",
        video_filter(s, pad_seconds),
        # Constant frame rate from the source, like FramerateControl INITIALIZE_FROM_SOURCE.
        "-fps_mode",
        "cfr",
        "-c:v",
        "libx264",
        "-preset",
        s.preset,
        # CRF capped by a VBV buffer is x264's nearest equivalent of QVBR with a maximum
        # bitrate: quality-targeted, never above the cap. MediaConvert's default HRD buffer
        # is twice the maximum bitrate.
        "-crf",
        str(s.crf),
        "-maxrate",
        f"{s.max_bitrate_kbps}k",
        "-bufsize",
        f"{2 * s.max_bitrate_kbps}k",
        "-profile:v",
        "high",
        "-pix_fmt",
        "yuv420p",
        # Keyframes at every embedding segment boundary (every clip boundary is one), so
        # each clip and each segment starts on one and the segment muxer cuts where we
        # said. x264's scene-cut keyframes stay on (MediaConvert SceneChangeDetect).
        "-force_key_frames",
        keyframe_expr(s.clip_seconds, s.segment_seconds),
        # libx264 makes a forced keyframe a plain I-frame unless told otherwise; the
        # segment muxer only cuts on IDR frames, so clips ran to x264's next natural
        # keyframe (38.4 s instead of 30 s in the spike).
        "-forced-idr",
        "1",
        # MP4 keeps codec headers in the sample description, not in-band. ffmpeg sets
        # this flag itself for a plain mp4 output, but cannot see through the tee muxer,
        # and without it full.fmp4 had no decodable headers (found in the spike).
        "-flags:v",
        "+global_header",
        "-c:a",
        "aac",
        "-flags:a",
        "+global_header",
        "-b:a",
        f"{s.audio_bitrate_kbps}k",
        "-ar",
        str(s.audio_sample_rate),
        "-ac",
        "2",
        "-f",
        "tee",
        f"{segment}|{fragmented}|{adts}",
    ]


def start(
    ffmpeg: str, source_url: str, workdir: Path, s: EncodeSettings, pad_seconds: float = 0.0
) -> subprocess.Popen:
    log = (workdir / "ffmpeg.log").open("wb")
    return subprocess.Popen(  # noqa: S603 - argv list, no shell
        build_command(ffmpeg, source_url, workdir, s, pad_seconds),
        stdout=log,
        stderr=subprocess.STDOUT,
    )


def closed_clips(workdir: Path) -> list[Clip]:
    """Clips the segment muxer has finished (listed in clips.csv)."""
    path = workdir / "clips.csv"
    if not path.exists():
        return []
    out: list[Clip] = []
    with path.open(newline="") as f:
        for row in csv.reader(f):
            if len(row) < 3:
                continue
            name = row[0]
            index = int(name.rsplit("_", 1)[-1].split(".")[0])
            out.append(Clip(index, workdir / name, float(row[1]), float(row[2])))
    return out


def remux_to_mp4(ffmpeg: str, fragmented: Path, out: Path) -> None:
    """Fragmented MP4 → conventional faststart MP4, by stream copy (no re-encode)."""
    subprocess.run(  # noqa: S603
        [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(fragmented),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(out),
        ],
        check=True,
        capture_output=True,
    )


def probe_duration(ffprobe: str, path: Path) -> float | None:
    proc = subprocess.run(  # noqa: S603
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None


def progress(workdir: Path) -> dict[str, Any]:
    """The last block of ffmpeg's -progress output."""
    path = workdir / "progress.txt"
    if not path.exists():
        return {}
    block: dict[str, Any] = {}
    for line in path.read_text().splitlines()[-20:]:
        key, _, value = line.partition("=")
        block[key] = value
    return block
