"""DPX (SMPTE 268M) decoding.

DPX is the workhorse frame format of film/VFX pipelines, and nothing else in the
stack can read it: libvips has no DPX loader (it relies on ImageMagick, which is
absent from the pyvips-binary wheel) and Pillow has no DPX plugin at all. Since
``.dpx`` was already being classified as an image — producing assets whose proxy
generation could only ever fail — it is decoded here directly.

Scope is deliberately the combinations that real DPX files actually use:

* descriptors 50 (RGB), 51 (RGBA), 52 (ABGR), 6 (luma)
* bit depths 8, 10, 12, 16 (and 32-bit float)
* packing 0 (packed), 1 (filled, padding in the low bits), 2 (filled, padding high)
* uncompressed only — RLE-encoded DPX raises a clear unsupported error

Cineon (``.cin``) is recognised only so it can fail with an explanatory message;
its header layout differs and is out of scope.

Log-encoded files (Cineon printing density, the norm for film scans) are converted
to linear via the Cineon transfer function, using the reference black/white points
from the file's own header when they are sane. Treating log code values as if they
were display values is the classic mistake that makes a scan look washed out and
milky, so this matters for the proxy to be recognisable.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any

import numpy as np

__all__ = [
    "CINEON_MAGIC",
    "DPX_EXTENSIONS",
    "DPX_MAGIC_BE",
    "DPX_MAGIC_LE",
    "DecodedDpx",
    "DpxDecodeError",
    "decode_dpx",
    "is_dpx_bytes",
]

DPX_EXTENSIONS = frozenset({"dpx"})

DPX_MAGIC_BE = b"SDPX"
DPX_MAGIC_LE = b"XPDS"
# Cineon shares DPX's lineage and log encoding but has a different header layout,
# so it is detected only to produce a clear "unsupported" error rather than a
# confusing misparse. ``.cin`` is deliberately NOT classified as a renderable image.
CINEON_MAGIC = b"\x80\x2a\x5f\xd7"

_GENERIC_IMAGE_OFFSET = 768
_ELEMENT_OFFSET = 780
_ELEMENT_STRIDE = 72

# DPX fills unset numeric header fields with all-ones ("undefined"), so 0xFFFFFFFF
# in a u32 field means "not specified" — never a real offset or length.
_UNDEFINED_U32 = 0xFFFFFFFF

# Descriptor -> (component count, channel order into RGB[A]).
_DESCRIPTORS: dict[int, tuple[int, tuple[int, ...]]] = {
    6: (1, (0,)),  # luma
    50: (3, (0, 1, 2)),  # RGB
    51: (4, (0, 1, 2, 3)),  # RGBA
    52: (4, (3, 2, 1, 0)),  # ABGR -> RGBA
}

# Transfer characteristics that mean "these are log density code values".
_LOG_TRANSFERS = frozenset({1, 3})
# Transfer characteristics that mean "these are already scene-linear".
_LINEAR_TRANSFERS = frozenset({2, 11})

# Cineon defaults (10-bit code values).
_CINEON_REF_BLACK = 95.0
_CINEON_REF_WHITE = 685.0
_CINEON_DENSITY_PER_CODE = 0.002
_CINEON_DISPLAY_GAMMA = 0.6


class DpxDecodeError(RuntimeError):
    """Raised when a DPX/Cineon file cannot be decoded."""


@dataclass
class DecodedDpx:
    """Pixels decoded from a DPX/Cineon file.

    Attributes:
        rgb: ``(H, W, 3)`` float32.
        alpha: Optional ``(H, W)`` coverage in 0-1.
        is_linear: True when ``rgb`` is scene-linear and still needs tone mapping;
            False when it is already display-referred (0-1 display values).
        info: Header facts for the node's technical metadata.
    """

    rgb: np.ndarray
    alpha: np.ndarray | None
    is_linear: bool
    info: dict[str, Any] = field(default_factory=dict)


def is_dpx_bytes(data: bytes) -> bool:
    """Return True for DPX (either endianness) or Cineon magic bytes."""
    return data[:4] in (DPX_MAGIC_BE, DPX_MAGIC_LE, CINEON_MAGIC)


def _unpack_components(
    raw: bytes,
    *,
    total: int,
    bit_size: int,
    packing: int,
    big_endian: bool,
) -> np.ndarray:
    """Extract ``total`` unsigned integer components from packed DPX raster bytes."""
    u16 = ">u2" if big_endian else "<u2"
    u32 = ">u4" if big_endian else "<u4"

    if bit_size == 8:
        values = np.frombuffer(raw, dtype=np.uint8, count=min(total, len(raw)))
        return values.astype(np.uint32)

    if bit_size == 16:
        available = len(raw) // 2
        values = np.frombuffer(raw, dtype=u16, count=min(total, available))
        return values.astype(np.uint32)

    if bit_size == 32:
        available = len(raw) // 4
        f32 = ">f4" if big_endian else "<f4"
        return np.frombuffer(raw, dtype=f32, count=min(total, available))

    if bit_size == 10 and packing in (1, 2):
        # Three 10-bit components per 32-bit word. Method A pads the two low bits,
        # method B the two high bits.
        words = np.frombuffer(raw, dtype=u32, count=len(raw) // 4)
        shifts = (22, 12, 2) if packing == 1 else (20, 10, 0)
        planes = [(words >> shift) & 0x3FF for shift in shifts]
        interleaved = np.empty(words.size * 3, dtype=np.uint32)
        for index, plane in enumerate(planes):
            interleaved[index::3] = plane
        return interleaved[:total]

    if bit_size == 12 and packing in (1, 2):
        # One 12-bit component per 16-bit word.
        available = len(raw) // 2
        words = np.frombuffer(raw, dtype=u16, count=available).astype(np.uint32)
        values = (words >> 4) if packing == 1 else (words & 0x0FFF)
        return values[:total]

    if bit_size in (10, 12) and packing == 0:
        if not big_endian:
            raise DpxDecodeError(f"Little-endian bit-packed {bit_size}-bit DPX is not supported")
        bits = np.unpackbits(np.frombuffer(raw, dtype=np.uint8))
        needed = total * bit_size
        if bits.size < needed:
            total = bits.size // bit_size
            needed = total * bit_size
        matrix = bits[:needed].reshape(total, bit_size).astype(np.uint32)
        weights = (1 << np.arange(bit_size - 1, -1, -1)).astype(np.uint32)
        return matrix @ weights

    raise DpxDecodeError(f"Unsupported DPX bit size {bit_size} with packing {packing}")


def _cineon_log_to_linear(code_10bit: np.ndarray, ref_black: float, ref_white: float) -> np.ndarray:
    """Convert Cineon printing-density code values to scene-linear.

    ``ref_white`` maps to 1.0 and ``ref_black`` to 0.0, following the standard
    Cineon transfer (0.002 density per code step, 0.6 display gamma).
    """
    scale = _CINEON_DENSITY_PER_CODE / _CINEON_DISPLAY_GAMMA
    black_offset = 10.0 ** ((ref_black - ref_white) * scale)
    linear = (
        np.power(10.0, (code_10bit.astype(np.float32) - ref_white) * scale) - black_offset
    ) / (1.0 - black_offset)
    return np.maximum(linear, 0.0).astype(np.float32)


def decode_dpx(data: bytes) -> DecodedDpx:
    """Decode DPX/Cineon bytes into RGB(A) pixels.

    Args:
        data: Full file contents.

    Returns:
        A :class:`DecodedDpx`. ``is_linear`` tells the caller whether the result
        still needs tone mapping (log/linear source) or is display-ready.

    Raises:
        DpxDecodeError: On a malformed file or an unsupported DPX variant.
    """
    if len(data) < _ELEMENT_OFFSET + _ELEMENT_STRIDE:
        raise DpxDecodeError("File too small to be a DPX")

    magic = data[:4]
    if magic == CINEON_MAGIC:
        raise DpxDecodeError(
            "Cineon (.cin) files use a different header layout and are not "
            "supported; convert to DPX first"
        )
    if magic == DPX_MAGIC_BE:
        big_endian = True
    elif magic == DPX_MAGIC_LE:
        big_endian = False
    else:
        raise DpxDecodeError("Not a DPX file (bad magic)")

    prefix = ">" if big_endian else "<"

    def u16(offset: int) -> int:
        return int(struct.unpack_from(f"{prefix}H", data, offset)[0])

    def u32(offset: int) -> int:
        return int(struct.unpack_from(f"{prefix}I", data, offset)[0])

    image_data_offset = u32(4)
    element_count = u16(_GENERIC_IMAGE_OFFSET + 2)
    width = u32(_GENERIC_IMAGE_OFFSET + 4)
    height = u32(_GENERIC_IMAGE_OFFSET + 8)

    if width <= 0 or height <= 0:
        raise DpxDecodeError(f"Invalid DPX dimensions {width}x{height}")
    if element_count < 1:
        raise DpxDecodeError("DPX declares no image elements")

    descriptor = data[_ELEMENT_OFFSET + 20]
    transfer = data[_ELEMENT_OFFSET + 21]
    colorimetric = data[_ELEMENT_OFFSET + 22]
    bit_size = data[_ELEMENT_OFFSET + 23]
    packing = u16(_ELEMENT_OFFSET + 24)
    encoding = u16(_ELEMENT_OFFSET + 26)
    element_data_offset = u32(_ELEMENT_OFFSET + 28)
    ref_low = u32(_ELEMENT_OFFSET + 4)
    ref_high = u32(_ELEMENT_OFFSET + 12)

    if encoding != 0:
        raise DpxDecodeError(f"RLE-encoded DPX (encoding={encoding}) is not supported")
    if descriptor not in _DESCRIPTORS:
        raise DpxDecodeError(
            f"Unsupported DPX descriptor {descriptor}; supported: {sorted(_DESCRIPTORS)}"
        )

    components, order = _DESCRIPTORS[descriptor]

    # An undefined per-element offset means "use the file's image data offset" — the
    # same all-ones sentinel handled for eol_padding below. Treating it as a literal
    # offset rejected otherwise-valid DPX files (written by tools that fill the
    # element offset with 0xFFFFFFFF instead of 0) with a bogus out-of-range error.
    if element_data_offset == _UNDEFINED_U32:
        element_data_offset = 0
    offset = element_data_offset or image_data_offset
    if offset <= 0 or offset >= len(data):
        raise DpxDecodeError(f"DPX image data offset {offset} is out of range")

    eol_padding = u32(_ELEMENT_OFFSET + 32)
    # 0xFFFFFFFF is the DPX "undefined" sentinel, not a real padding length.
    if eol_padding == _UNDEFINED_U32:
        eol_padding = 0

    total = width * height * components
    if eol_padding:
        # Rows are individually padded; decode row by row so the image does not skew.
        row_components = width * components
        row_bytes = (row_components * bit_size + 7) // 8
        if bit_size == 10 and packing in (1, 2):
            row_bytes = ((row_components + 2) // 3) * 4
        elif bit_size == 12 and packing in (1, 2):
            row_bytes = row_components * 2
        rows = []
        cursor = offset
        for row in range(height):
            chunk = data[cursor : cursor + row_bytes]
            if len(chunk) < row_bytes:
                raise DpxDecodeError(f"Truncated DPX raster at row {row}")
            rows.append(
                _unpack_components(
                    chunk,
                    total=row_components,
                    bit_size=bit_size,
                    packing=packing,
                    big_endian=big_endian,
                )[:row_components]
            )
            cursor += row_bytes + eol_padding
        values = np.concatenate(rows)
    else:
        values = _unpack_components(
            data[offset:],
            total=total,
            bit_size=bit_size,
            packing=packing,
            big_endian=big_endian,
        )

    if values.size < total:
        raise DpxDecodeError(f"Truncated DPX raster: decoded {values.size} of {total} components")

    frame = values[:total].reshape(height, width, components)
    # Reorder to RGB[A] (matters for the ABGR descriptor).
    frame = frame[:, :, list(order)]

    max_code = float((1 << bit_size) - 1) if bit_size != 32 else 1.0
    is_log = transfer in _LOG_TRANSFERS
    is_linear_source = transfer in _LINEAR_TRANSFERS or bit_size == 32

    alpha = None
    if components == 4:
        alpha = (frame[:, :, 3].astype(np.float32) / max_code).clip(0.0, 1.0)
        frame = frame[:, :, :3]
    elif components == 1:
        frame = np.repeat(frame, 3, axis=2)

    if is_log:
        # Normalise to 10-bit code space, which is what the Cineon transfer is
        # defined against, then honour the file's own reference points if sane.
        code_10bit = frame.astype(np.float32) * (1023.0 / max_code)
        ref_black, ref_white = _CINEON_REF_BLACK, _CINEON_REF_WHITE
        if 0 <= ref_low < ref_high <= 1023 and (ref_high - ref_low) >= 64:
            ref_black, ref_white = float(ref_low), float(ref_high)
        rgb = _cineon_log_to_linear(code_10bit, ref_black, ref_white)
        needs_tone_map = True
    else:
        rgb = (frame.astype(np.float32) / max_code) if bit_size != 32 else frame.astype(np.float32)
        needs_tone_map = is_linear_source

    info: dict[str, Any] = {
        "dpx_descriptor": int(descriptor),
        "dpx_bit_size": int(bit_size),
        "dpx_packing": int(packing),
        "dpx_transfer": int(transfer),
        "dpx_colorimetric": int(colorimetric),
        "dpx_element_count": int(element_count),
        "dpx_big_endian": big_endian,
        "dpx_log_encoded": is_log,
    }

    return DecodedDpx(
        rgb=np.ascontiguousarray(rgb, dtype=np.float32),
        alpha=alpha,
        is_linear=needs_tone_map,
        info=info,
    )
