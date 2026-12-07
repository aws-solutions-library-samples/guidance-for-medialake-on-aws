"""Byte-policy tests.

The JPEG fixtures are built here rather than committed, so the structural claims
(APP1 removed, scan data untouched, an embedded thumbnail's SOF not mistaken for
the image's) are visible in the test rather than hidden in a binary.
"""

from __future__ import annotations

import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from imagebytes import (  # noqa: E402
    MAX_BYTES,
    REASON_IMAGE_FORMAT,
    REASON_IMAGE_METADATA,
    REASON_IMAGE_TOO_LARGE,
    REASON_IMAGE_TOO_SMALL,
    check_policy,
    sniff,
    strip_metadata,
)

EXIF_MARKER = b"Exif\x00\x00"
XMP_MARKER = b"http://ns.adobe.com/xap/1.0/"


def segment(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def sof0(width: int, height: int) -> bytes:
    return segment(0xC0, b"\x08" + struct.pack(">HH", height, width) + b"\x03" + b"\x00" * 9)


def jpeg(*, width=800, height=1200, exif=False, xmp=False, scan=b"\x00" * 64) -> bytes:
    parts = [b"\xff\xd8", segment(0xE0, b"JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x00\x00")]
    if exif:
        parts.append(segment(0xE1, EXIF_MARKER + b"MM\x00*" + b"\x00" * 40))
    if xmp:
        parts.append(segment(0xE1, XMP_MARKER + b"\x00<x:xmpmeta/>"))
    parts.append(sof0(width, height))
    parts.append(segment(0xC4, b"\x00" * 20))  # DHT — must survive
    parts.append(b"\xff\xda" + struct.pack(">H", 8) + b"\x01\x00\x00\x3f\x00" + scan)
    parts.append(b"\xff\xd9")
    return b"".join(parts)


def png_chunk(ctype: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + ctype
        + payload
        + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)
    )


def png(*, width=800, height=1200, exif=False, text=False) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    parts = [b"\x89PNG\r\n\x1a\n", png_chunk(b"IHDR", ihdr)]
    if exif:
        parts.append(png_chunk(b"eXIf", EXIF_MARKER + b"MM\x00*"))
    if text:
        parts.append(png_chunk(b"iTXt", b"XML:com.adobe.xmp\x00" + XMP_MARKER))
    parts.append(png_chunk(b"IDAT", zlib.compress(b"\x00" * 32)))
    parts.append(png_chunk(b"IEND", b""))
    return b"".join(parts)


def webp(*, width=800, height=1200, exif=False) -> bytes:
    def chunk(ctype, payload):
        pad = b"\x00" if len(payload) & 1 else b""
        return ctype + struct.pack("<I", len(payload)) + payload + pad

    flags = 0x08 if exif else 0x00
    vp8x = (
        struct.pack("<I", flags)
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
    )
    body = chunk(b"VP8X", vp8x)
    if exif:
        body += chunk(b"EXIF", EXIF_MARKER + b"MM\x00*")
    body += chunk(b"VP8 ", b"\x00" * 16)
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body


class TestSniff:
    def test_each_accepted_format(self):
        assert sniff(jpeg()) == "image/jpeg"
        assert sniff(png()) == "image/png"
        assert sniff(webp()) == "image/webp"

    def test_avif(self):
        assert sniff(b"\x00\x00\x00\x20ftypavif" + b"\x00" * 16) == "image/avif"

    def test_unrecognised(self):
        assert sniff(b"GIF89a" + b"\x00" * 16) is None
        assert sniff(b"<svg xmlns=") is None
        assert sniff(b"") is None


class TestStripJpeg:
    def test_removes_the_exif_segment(self):
        dirty = jpeg(exif=True)
        assert EXIF_MARKER in dirty
        assert EXIF_MARKER not in strip_metadata(dirty)

    def test_removes_an_xmp_packet(self):
        assert XMP_MARKER not in strip_metadata(jpeg(xmp=True))

    def test_keeps_jfif_and_the_huffman_table(self):
        clean = strip_metadata(jpeg(exif=True))
        assert b"JFIF" in clean
        assert b"\xff\xc4" in clean

    def test_scan_data_is_copied_verbatim(self):
        # Entropy-coded data contains byte pairs that look like markers, so the
        # walker must stop segmenting at SOS.
        scan = bytes(range(256)) * 2
        clean = strip_metadata(jpeg(exif=True, scan=scan))
        assert scan in clean

    def test_dimensions_survive_the_strip(self):
        clean = strip_metadata(jpeg(width=640, height=960, exif=True))
        check = check_policy(clean)
        assert (check.width, check.height) == (640, 960)

    def test_an_already_clean_jpeg_is_unchanged(self):
        clean = jpeg()
        assert strip_metadata(clean) == clean

    def test_a_truncated_jpeg_is_not_silently_rewritten(self):
        truncated = jpeg(exif=True)[:20]
        assert strip_metadata(truncated).startswith(b"\xff\xd8")

    def test_an_embedded_thumbnail_sof_is_not_read_as_the_image_size(self):
        # An EXIF thumbnail's own SOF appears EARLIER in the stream than the
        # image's. A naive 0xFFC0 scan would report 60x80 here.
        thumb = sof0(60, 80)
        dirty = b"".join(
            [
                b"\xff\xd8",
                segment(0xE1, EXIF_MARKER + thumb),
                sof0(800, 1200),
                b"\xff\xda" + struct.pack(">H", 8) + b"\x01\x00\x00\x3f\x00" + b"\x00" * 16,
                b"\xff\xd9",
            ]
        )
        check = check_policy(strip_metadata(dirty))
        assert (check.width, check.height) == (800, 1200)


class TestStripPng:
    def test_removes_the_exif_chunk(self):
        assert EXIF_MARKER not in strip_metadata(png(exif=True))

    def test_removes_an_itxt_xmp_chunk(self):
        assert XMP_MARKER not in strip_metadata(png(text=True))

    def test_keeps_ihdr_and_idat(self):
        clean = strip_metadata(png(exif=True))
        assert b"IHDR" in clean and b"IDAT" in clean and b"IEND" in clean

    def test_surviving_crcs_stay_valid(self):
        # Chunk CRCs cover only their own chunk, so omitting whole chunks needs no
        # recomputation. This asserts that rather than assuming it.
        clean = strip_metadata(png(exif=True))
        i = 8
        while i + 8 <= len(clean):
            length = struct.unpack(">I", clean[i : i + 4])[0]
            ctype = clean[i + 4 : i + 8]
            data = clean[i + 8 : i + 8 + length]
            want = struct.unpack(">I", clean[i + 8 + length : i + 12 + length])[0]
            assert zlib.crc32(ctype + data) & 0xFFFFFFFF == want, ctype
            i += 12 + length

    def test_dimensions_are_read(self):
        check = check_policy(strip_metadata(png(width=300, height=400, exif=True)))
        assert (check.width, check.height) == (300, 400)


class TestStripWebp:
    def test_removes_the_exif_chunk(self):
        assert EXIF_MARKER not in strip_metadata(webp(exif=True))

    def test_riff_size_is_corrected(self):
        clean = strip_metadata(webp(exif=True))
        declared = struct.unpack("<I", clean[4:8])[0]
        assert declared == len(clean) - 8

    def test_dimensions_are_read(self):
        check = check_policy(strip_metadata(webp(width=512, height=768, exif=True)))
        assert (check.width, check.height) == (512, 768)


class TestCheckPolicy:
    def test_a_clean_portrait_passes(self):
        check = check_policy(jpeg(width=800, height=1200))
        assert check.ok
        assert check.content_type == "image/jpeg"

    def test_metadata_is_refused_with_its_own_reason(self):
        assert check_policy(jpeg(exif=True)).reason == REASON_IMAGE_METADATA

    def test_an_unknown_format_is_refused(self):
        assert check_policy(b"GIF89a" + b"\x00" * 32).reason == REASON_IMAGE_FORMAT

    def test_empty_bytes(self):
        assert check_policy(b"").reason == REASON_IMAGE_FORMAT

    def test_over_the_size_cap(self):
        assert check_policy(b"\xff\xd8\xff" + b"\x00" * MAX_BYTES).reason == (
            REASON_IMAGE_TOO_LARGE
        )

    def test_below_the_minimum_edge(self):
        assert check_policy(jpeg(width=150, height=400)).reason == REASON_IMAGE_TOO_SMALL

    def test_above_the_maximum_edge(self):
        assert check_policy(jpeg(width=5000, height=400)).reason == REASON_IMAGE_TOO_LARGE

    def test_size_is_checked_before_format(self):
        # Cheapest first, and it bounds the work everything else does.
        assert check_policy(b"nonsense" * MAX_BYTES).reason == REASON_IMAGE_TOO_LARGE

    def test_an_unreadable_dimension_defers_to_the_layer(self):
        # AVIF dimensions live in nested boxes this does not parse. Passing it on
        # is correct: the layer can read them and remains the authority.
        avif = b"\x00\x00\x00\x20ftypavif" + b"\x00" * 64
        assert check_policy(avif).ok

    def test_the_reported_size_is_the_real_one(self):
        data = jpeg()
        assert check_policy(data).size_bytes == len(data)

    def test_strip_then_check_is_the_order_that_works(self):
        # Checking first would refuse an image that is perfectly storable once
        # stripped — the sequencing bug this asserts against.
        dirty = jpeg(exif=True)
        assert not check_policy(dirty).ok
        assert check_policy(strip_metadata(dirty)).ok
