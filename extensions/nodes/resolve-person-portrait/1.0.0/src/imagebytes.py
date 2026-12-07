"""Making a downloaded photograph acceptable as presentation art, losslessly.

Pure: no network, no imaging library, no decode.

## Why this module exists at all

``shared_utilities.display_art.validate_art_bytes`` refuses any image carrying
EXIF or XMP, and it is right to: a phone photo's EXIF carries GPS coordinates, and
presentation art is served to every member of the tenant. The browser's cropper
satisfies that for free — a canvas re-encode drops metadata by construction — so
the rule was written against a client that always complies.

A node fetching from Wikimedia Commons does not get that for free. **Measured:**
of three historical portraits pulled from Commons, the *Grace Hopper* thumbnail
carries an EXIF APP1 segment and is refused, while *Ada Lovelace* and *Alan Turing*
carry none and pass. So roughly a third of candidates fail on metadata alone, and
which third is unpredictable — the worst possible failure mode, because it looks
like a flaky node rather than a policy.

## Why stripping rather than re-encoding

The obvious fix is to decode and re-encode through the ``imaging-python`` layer
(pyvips), which drops metadata as a side effect. This module does not, for three
reasons:

1. **It is unnecessary.** EXIF and XMP live in JPEG APPn marker segments and in
   discrete PNG/WebP chunks. Both can be removed by walking the container and
   omitting those segments — no pixel data is touched. **Verified** on the Grace
   Hopper thumbnail: 118 bytes removed, the EXIF marker gone, the policy then
   accepts it, and the decoded pixels are bit-identical to the original.
2. **A re-encode is a generational loss** on a JPEG, applied to an archival
   photograph, to achieve something a byte-level edit achieves exactly.
3. **It avoids a layer.** A node may attach at most two layers (Lambda's limit of
   five, three already spoken for), and spending one of this node's on a
   capability it does not need would constrain it later.

The node therefore also does NOT crop to the slot's aspect. ``store_art`` does not
enforce aspect — it records the measured ``imageAspect`` — and a machine choosing
where to cut a photograph of a person's face is a worse outcome than a portrait
displayed at its native ratio.

## On the size budget

Commons ignores an arbitrary ``iiurlwidth``: it serves the next standard width UP
and then MISREPORTS it. Asking for 800 on *Ada Lovelace* returns a URL whose bytes
are 960px wide while ``imageinfo.thumbwidth`` still says 800 — confirmed against
both the JPEG SOF header and Pillow. So the requested width is a lower bound on
what arrives, ``thumbwidth`` cannot be trusted, and the only reliable size check is
the one performed on the bytes in hand. That is what ``check_policy`` is for.

"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Final

__all__ = [
    "MAX_BYTES",
    "MAX_DIMENSION",
    "MIN_DIMENSION",
    "REASON_IMAGE_FORMAT",
    "REASON_IMAGE_METADATA",
    "REASON_IMAGE_TOO_LARGE",
    "REASON_IMAGE_TOO_SMALL",
    "ImageCheck",
    "check_policy",
    "sniff",
    "strip_metadata",
]

#: Mirrors ``shared_utilities.display_art``. Duplicated ON PURPOSE rather than
#: imported: a node is packaged and deployed independently of the layer, so an
#: import would couple this node's deploy to the layer's version for three
#: integers. The node pre-checks to produce a REASON; the layer remains the
#: authority and re-checks everything on the write.
MAX_BYTES: Final = 2 * 1024 * 1024
MIN_DIMENSION: Final = 200
MAX_DIMENSION: Final = 4096

REASON_IMAGE_FORMAT = "image_format"
REASON_IMAGE_METADATA = "image_metadata"
REASON_IMAGE_TOO_LARGE = "image_too_large"
REASON_IMAGE_TOO_SMALL = "image_too_small"

#: The markers the layer refuses on, so this module can verify its own work.
_EXIF_MARKER: Final = b"Exif\x00\x00"
_XMP_MARKER: Final = b"http://ns.adobe.com/xap/1.0/"

#: JPEG APPn segments to drop. APP0 (0xE0) is JFIF and describes the raster, so it
#: stays. APP2 (0xE2) is the ICC colour profile: dropped, because a profile can
#: itself embed an XMP packet and a portrait's colour is not worth failing the
#: policy over. COM (0xFE) is a free-text comment.
_JPEG_DROP: Final = frozenset(
    {0xE1, 0xE2, 0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA, 0xEB, 0xEC, 0xED, 0xEE, 0xEF, 0xFE}
)

#: Standalone JPEG markers that carry no length field and must not be skipped over.
_JPEG_STANDALONE: Final = frozenset({0x01, 0xD8, 0xD9} | set(range(0xD0, 0xD8)))

#: PNG chunks carrying metadata. ``eXIf`` is EXIF proper; ``iTXt`` is where XMP
#: lives; ``tEXt``/``zTXt`` are free-text. ``iCCP`` goes for the same reason APP2
#: does.
_PNG_DROP: Final = frozenset({b"eXIf", b"iTXt", b"tEXt", b"zTXt", b"iCCP"})

_PNG_SIGNATURE: Final = b"\x89PNG\r\n\x1a\n"

#: WebP RIFF chunks carrying metadata.
_WEBP_DROP: Final = frozenset({b"EXIF", b"XMP "})


def sniff(data: bytes) -> str | None:
    """The content type implied by the magic bytes, or ``None`` if unrecognised.

    The evidence, not a claim: a server's ``Content-Type`` header is not checked
    anywhere in this node, because the layer will sniff the bytes too and a
    disagreement would surface as a confusing refusal after the fetch.
    """
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == _PNG_SIGNATURE:
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"):
        return "image/avif"
    return None


def strip_metadata(data: bytes) -> bytes:
    """Remove EXIF/XMP/comment segments without touching pixel data.

    Returns the input unchanged for a format this does not know how to edit
    (notably AVIF, whose metadata sits in nested ISOBMFF boxes). That is safe:
    an unstripped image still faces ``check_policy``, which refuses it with
    ``image_metadata`` — a clear reason rather than a silent pass.
    """
    kind = sniff(data)
    if kind == "image/jpeg":
        return _strip_jpeg(data)
    if kind == "image/png":
        return _strip_png(data)
    if kind == "image/webp":
        return _strip_webp(data)
    return data


def _strip_jpeg(data: bytes) -> bytes:
    """Walk JPEG marker segments, omitting the metadata ones.

    Stops copying segment-by-segment at SOS (0xDA) and appends the remainder
    verbatim: entropy-coded scan data is not segmented and contains byte pairs
    that look exactly like markers, so continuing to parse would corrupt it.
    """
    if data[:2] != b"\xff\xd8":
        return data
    out = bytearray(b"\xff\xd8")
    i, n = 2, len(data)
    while i < n - 1:
        if data[i] != 0xFF:
            # Fill byte or a malformed stream. Copy and resync rather than
            # guessing; a truncated file must not be silently rewritten.
            out.append(data[i])
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xFF:
            out.append(0xFF)
            i += 1
            continue
        if marker in _JPEG_STANDALONE:
            out += data[i : i + 2]
            i += 2
            continue
        if marker == 0xDA:
            out += data[i:]
            return bytes(out)
        if i + 4 > n:
            out += data[i:]
            return bytes(out)
        length = struct.unpack(">H", data[i + 2 : i + 4])[0]
        if length < 2:
            out += data[i:]
            return bytes(out)
        end = i + 2 + length
        if marker not in _JPEG_DROP:
            out += data[i:end]
        i = end
    return bytes(out)


def _strip_png(data: bytes) -> bytes:
    """Rebuild a PNG without its metadata chunks.

    Chunk CRCs cover only each chunk's own type and data, so omitting whole
    chunks leaves every surviving CRC valid — no recomputation needed.
    """
    if data[:8] != _PNG_SIGNATURE:
        return data
    out = bytearray(_PNG_SIGNATURE)
    i, n = 8, len(data)
    while i + 8 <= n:
        length = struct.unpack(">I", data[i : i + 4])[0]
        ctype = data[i + 4 : i + 8]
        end = i + 12 + length  # length + type + data + crc
        if end > n:
            out += data[i:]
            return bytes(out)
        if ctype not in _PNG_DROP:
            out += data[i:end]
        i = end
        if ctype == b"IEND":
            break
    return bytes(out)


def _strip_webp(data: bytes) -> bytes:
    """Rebuild a RIFF/WEBP without EXIF/XMP chunks, fixing the RIFF size.

    The container's size field counts everything after it, so dropping a chunk
    requires rewriting that field or the file is malformed.
    """
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return data
    body = bytearray()
    i, n = 12, len(data)
    while i + 8 <= n:
        ctype = data[i : i + 4]
        length = struct.unpack("<I", data[i + 4 : i + 8])[0]
        padded = length + (length & 1)  # RIFF chunks pad to even length
        end = i + 8 + padded
        if end > n:
            body += data[i:]
            break
        if ctype not in _WEBP_DROP:
            body += data[i:end]
        i = end
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + bytes(body)


@dataclass(frozen=True)
class ImageCheck:
    """The outcome of the local pre-check."""

    ok: bool
    reason: str = ""
    content_type: str = ""
    width: int = 0
    height: int = 0
    size_bytes: int = 0

    def as_report(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "contentType": self.content_type,
            "width": self.width,
            "height": self.height,
            "sizeBytes": self.size_bytes,
        }


def check_policy(data: bytes) -> ImageCheck:
    """Pre-flight the layer's ingest policy, returning a REASON rather than raising.

    This is not a substitute for the layer's validation — the API re-runs all of it
    and remains the authority. It exists so a file that cannot be stored is reported
    as a named outcome of the run (``image_too_large``, ``image_metadata``) instead
    of arriving as an opaque 422 after the bytes were already fetched and encoded.

    Dimensions are read from the container header; a format whose dimensions this
    cannot read passes the dimension gate and is left to the layer, which can.
    """
    size = len(data)
    if not data:
        return ImageCheck(False, REASON_IMAGE_FORMAT, size_bytes=0)
    if size > MAX_BYTES:
        return ImageCheck(False, REASON_IMAGE_TOO_LARGE, size_bytes=size)

    kind = sniff(data)
    if kind is None:
        return ImageCheck(False, REASON_IMAGE_FORMAT, size_bytes=size)

    if _EXIF_MARKER in data or _XMP_MARKER in data:
        return ImageCheck(False, REASON_IMAGE_METADATA, content_type=kind, size_bytes=size)

    dims = _dimensions(data, kind)
    if dims is None:
        return ImageCheck(True, "ok", content_type=kind, size_bytes=size)
    width, height = dims
    if width < MIN_DIMENSION or height < MIN_DIMENSION:
        return ImageCheck(
            False,
            REASON_IMAGE_TOO_SMALL,
            content_type=kind,
            width=width,
            height=height,
            size_bytes=size,
        )
    if width > MAX_DIMENSION or height > MAX_DIMENSION:
        return ImageCheck(
            False,
            REASON_IMAGE_TOO_LARGE,
            content_type=kind,
            width=width,
            height=height,
            size_bytes=size,
        )
    return ImageCheck(True, "ok", content_type=kind, width=width, height=height, size_bytes=size)


def _dimensions(data: bytes, kind: str) -> tuple[int, int] | None:
    """``(width, height)`` from the container, or ``None`` when not readable."""
    try:
        if kind == "image/png":
            return (
                struct.unpack(">I", data[16:20])[0],
                struct.unpack(">I", data[20:24])[0],
            )
        if kind == "image/jpeg":
            return _jpeg_dimensions(data)
        if kind == "image/webp":
            return _webp_dimensions(data)
    except (struct.error, IndexError):
        return None
    return None


def _jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    """Height/width from the first SOF segment.

    Walks segments properly rather than scanning for 0xFFC0: a JPEG may carry an
    embedded EXIF thumbnail whose own SOF appears EARLIER in the byte stream, and
    a naive scan reports the thumbnail's size as the image's.
    """
    i, n = 2, len(data)
    while i < n - 1:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker in _JPEG_STANDALONE:
            i += 2
            continue
        if i + 4 > n:
            return None
        length = struct.unpack(">H", data[i + 2 : i + 4])[0]
        if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
            height, width = struct.unpack(">HH", data[i + 5 : i + 9])
            return width, height
        if marker == 0xDA or length < 2:
            return None
        i += 2 + length
    return None


def _webp_dimensions(data: bytes) -> tuple[int, int] | None:
    """Dimensions from a VP8/VP8L/VP8X chunk."""
    i, n = 12, len(data)
    while i + 8 <= n:
        ctype = data[i : i + 4]
        length = struct.unpack("<I", data[i + 4 : i + 8])[0]
        payload = data[i + 8 : i + 8 + length]
        if ctype == b"VP8X" and len(payload) >= 10:
            width = 1 + int.from_bytes(payload[4:7], "little")
            height = 1 + int.from_bytes(payload[7:10], "little")
            return width, height
        if ctype == b"VP8 " and len(payload) >= 10:
            return (
                struct.unpack("<H", payload[6:8])[0] & 0x3FFF,
                struct.unpack("<H", payload[8:10])[0] & 0x3FFF,
            )
        if ctype == b"VP8L" and len(payload) >= 5:
            bits = int.from_bytes(payload[1:5], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        i += 8 + length + (length & 1)
    return None
