"""Opt-in integration test against the REAL REDline binary and a REAL clip.

Skipped unless both are present:

* ``REDLINE_TEST_CLIP`` — path to one ``.R3D`` segment of a clip (a RED sample
  clip downloaded under RED's Sample R3D File License, which allows internal
  testing only — never commit one).
* ``REDLINE_BIN`` / ``REDLINE_LIB_DIR`` — the extracted installer's ``bin/REDline``
  and ``libs/`` (or an installed ``/usr/local/bin/REDline`` + ``/usr/local/lib``).

Exercises the pieces that can only be verified with the binary: ``--printMeta``
parsing on real output, the explicit-resize behaviour, the ``<outDir>/<o>.mov``
output contract, and the encode summary parsing. Kept short (12 frames at
quarter resolution, a few seconds on CPU).

Run::

    REDLINE_TEST_CLIP=/path/A001_C001_0101AB_001.R3D \\
    REDLINE_BIN=/opt/REDline/bin/REDline REDLINE_LIB_DIR=/opt/REDline/libs \\
    pytest extensions/nodes/red-raw-mezzanine/1.0.0/tests/test_redline_integration.py -q
"""

from __future__ import annotations

import os
import shutil
import struct
import tempfile

import handler as h
import pytest

CLIP = os.environ.get("REDLINE_TEST_CLIP", "")
pytestmark = pytest.mark.skipif(
    not (CLIP and os.path.isfile(CLIP) and os.path.isfile(h._redline_exe())),
    reason="set REDLINE_TEST_CLIP (+ REDLINE_BIN/REDLINE_LIB_DIR) to run against the real REDline",
)


def _mov_dimensions(path: str) -> tuple[int, int] | None:
    """Read the first video track's width/height from a QuickTime ``tkhd`` atom.

    Walks moov → trak → tkhd; the track header's last 8 bytes are fixed-point
    width/height. Avoids needing ffprobe in the test environment.
    """
    with open(path, "rb") as f:
        data = f.read()

    def _children(buf: bytes, start: int, end: int):
        pos = start
        while pos + 8 <= end:
            size, kind = struct.unpack(">I4s", buf[pos : pos + 8])
            hdr = 8
            if size == 1:
                size = struct.unpack(">Q", buf[pos + 8 : pos + 16])[0]
                hdr = 16
            if size < hdr:
                return
            yield kind, pos + hdr, pos + size
            pos += size

    for kind, a, b in _children(data, 0, len(data)):
        if kind != b"moov":
            continue
        for k2, a2, b2 in _children(data, a, b):
            if k2 != b"trak":
                continue
            for k3, a3, b3 in _children(data, a2, b2):
                if k3 == b"tkhd":
                    w, hgt = struct.unpack(">II", data[b3 - 8 : b3])
                    w, hgt = w >> 16, hgt >> 16
                    if w and hgt:
                        return w, hgt
    return None


def test_metadata_and_quarter_res_encode_on_a_real_clip():
    raw, camera = h.read_red_metadata(CLIP)
    assert raw, "printMeta produced nothing"
    assert camera["width"] > 0 and camera["height"] > 0
    assert camera["frame_rate"] > 0 and camera["frame_count"] > 0
    assert camera["clip_name"]
    assert "camera_model" in camera

    size = h.output_dimensions(
        camera["width"], camera["height"], decode_resolution="quarter", max_width=0
    )
    assert size is not None

    workdir = tempfile.mkdtemp(prefix="red-it-")
    try:
        args = h.build_redline_args(
            h._redline_exe(),
            first_segment_path=CLIP,
            out_dir=workdir,
            out_base="clip",
            prores_profile="prores_422_proxy",
            decode_resolution="quarter",
            max_width=0,
            color_science="ipp2",
            apply_camera_look=True,
            include_audio=True,
            decode_threads=0,
            rmd_path=None,
            output_size=size,
        ) + ["--frameCount", "12"]
        mov, stats = h._encode(args, workdir)
        assert mov == os.path.join(workdir, "clip.mov")
        assert os.path.getsize(mov) > 0
        assert stats.get("encode_fps", 0) > 0 and stats.get("encode_seconds", 0) > 0
        assert _mov_dimensions(mov) == size
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
