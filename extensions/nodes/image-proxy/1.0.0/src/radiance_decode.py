"""Radiance HDR (RGBE) decoding — the other HDR format nothing in the stack reads.

Neither libvips (no ``radload`` in the pyvips-binary wheel) nor Pillow can open a
Radiance ``.hdr``, so it is decoded here. The format is small and fully specified:
an ASCII header, a resolution line, then RGBE pixels either flat (4 bytes each) or
"new-style" RLE where each scanline stores its four components as separate
run-length-encoded planes.

RGBE packs a shared exponent, so decoding yields **scene-linear** float values that
must go through :mod:`tonemap` like EXR does.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

__all__ = [
    "RADIANCE_EXTENSIONS",
    "RADIANCE_MAGIC",
    "DecodedRadiance",
    "RadianceDecodeError",
    "decode_radiance",
    "is_radiance_bytes",
]

# ``.pic`` is ambiguous (Softimage PIC, QuickDraw PICT), so it is only ever
# accepted after the magic bytes confirm Radiance.
RADIANCE_EXTENSIONS = frozenset({"hdr", "rgbe", "pic"})

RADIANCE_MAGIC = (b"#?RADIANCE", b"#?RGBE")

_MAX_HEADER_BYTES = 16384


class RadianceDecodeError(RuntimeError):
    """Raised when a Radiance HDR file cannot be decoded."""


@dataclass
class DecodedRadiance:
    """Scene-linear RGB decoded from a Radiance file."""

    rgb: np.ndarray
    info: dict[str, Any] = field(default_factory=dict)


def is_radiance_bytes(data: bytes) -> bool:
    """Return True when ``data`` begins with a Radiance signature."""
    return any(data.startswith(magic) for magic in RADIANCE_MAGIC)


def _parse_header(data: bytes) -> tuple[dict[str, str], int]:
    """Parse the ASCII header, returning ``(variables, offset_of_resolution_line)``."""
    end = data.find(b"\n\n", 0, _MAX_HEADER_BYTES)
    if end == -1:
        # Some writers use \r\n; fall back to scanning for a blank line.
        end = data.find(b"\r\n\r\n", 0, _MAX_HEADER_BYTES)
        if end == -1:
            raise RadianceDecodeError("Radiance header has no terminating blank line")
        header_bytes, offset = data[:end], end + 4
    else:
        header_bytes, offset = data[:end], end + 2

    variables: dict[str, str] = {}
    for raw_line in header_bytes.split(b"\n"):
        line = raw_line.strip().decode("latin-1")
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, _, value = line.partition("=")
            variables[key.strip().upper()] = value.strip()
    return variables, offset


def _parse_resolution(line: str) -> tuple[int, int, bool, bool, bool]:
    """Parse a resolution line such as ``-Y 512 +X 768``.

    The first axis listed is the **outer** (slowest-varying) storage dimension, so
    ``+X 3 -Y 2`` is stored column-major and needs transposing into image order.

    Returns ``(stored_outer, stored_inner, flip_vertical, flip_horizontal,
    transposed)`` — the first two describe the on-disk layout, not the final image.
    """
    tokens = line.split()
    if len(tokens) != 4:
        raise RadianceDecodeError(f"Unsupported Radiance resolution line: {line!r}")

    axis_1, size_1, axis_2, size_2 = tokens
    try:
        size_1_i, size_2_i = int(size_1), int(size_2)
    except ValueError as exc:
        raise RadianceDecodeError(f"Non-numeric Radiance resolution line: {line!r}") from exc

    # The overwhelmingly common form is "-Y height +X width": rows stored
    # top-to-bottom, columns left-to-right, already in image order.
    if axis_1 in ("-Y", "+Y") and axis_2 in ("+X", "-X"):
        return size_1_i, size_2_i, axis_1 == "+Y", axis_2 == "-X", False
    # Column-major: outer loop over X, inner over Y.
    if axis_1 in ("-X", "+X") and axis_2 in ("+Y", "-Y"):
        return size_1_i, size_2_i, axis_2 == "+Y", axis_1 == "-X", True
    raise RadianceDecodeError(f"Unsupported Radiance resolution line: {line!r}")


def _decode_rle_scanline(data: bytes, pos: int, width: int) -> tuple[np.ndarray, int]:
    """Decode one new-style RLE scanline into a ``(4, width)`` uint8 array."""
    out = np.empty((4, width), dtype=np.uint8)
    for component in range(4):
        filled = 0
        while filled < width:
            if pos >= len(data):
                raise RadianceDecodeError("Truncated Radiance RLE scanline")
            count = data[pos]
            pos += 1
            if count > 128:
                run = count - 128
                if pos >= len(data):
                    raise RadianceDecodeError("Truncated Radiance RLE run")
                if filled + run > width:
                    raise RadianceDecodeError("Radiance RLE run overruns scanline")
                out[component, filled : filled + run] = data[pos]
                pos += 1
                filled += run
            else:
                if count == 0:
                    raise RadianceDecodeError("Zero-length Radiance RLE literal")
                if filled + count > width:
                    raise RadianceDecodeError("Radiance RLE literal overruns scanline")
                chunk = data[pos : pos + count]
                if len(chunk) < count:
                    raise RadianceDecodeError("Truncated Radiance RLE literal")
                out[component, filled : filled + count] = np.frombuffer(chunk, dtype=np.uint8)
                pos += count
                filled += count
    return out, pos


def _decode_old_rle(data: bytes, pos: int, rows: int, cols: int) -> np.ndarray:
    """Decode pre-1991 "old-style" Radiance RLE.

    A pixel whose RGB is exactly ``(1, 1, 1)`` is a run marker rather than a colour:
    its exponent byte carries how many times to repeat the previous pixel.
    Consecutive markers extend the count by another 8 bits each time, so long runs
    can be expressed. This variant is essentially extinct, but decoding it is
    cheaper than mis-rendering it.
    """
    total = rows * cols
    out = np.zeros((total, 4), dtype=np.uint8)
    written = 0
    shift = 0
    previous = np.zeros(4, dtype=np.uint8)

    while written < total:
        if pos + 4 > len(data):
            raise RadianceDecodeError(
                f"Truncated old-style Radiance RLE: {written} of {total} pixels"
            )
        pixel = np.frombuffer(data, dtype=np.uint8, count=4, offset=pos)
        pos += 4
        if pixel[0] == 1 and pixel[1] == 1 and pixel[2] == 1:
            count = int(pixel[3]) << shift
            if count <= 0 or written + count > total:
                count = min(max(count, 0), total - written)
            out[written : written + count] = previous
            written += count
            shift += 8
        else:
            out[written] = pixel
            previous = pixel
            written += 1
            shift = 0

    return out.reshape(rows, cols, 4)


def _rgbe_to_linear(rgbe: np.ndarray) -> np.ndarray:
    """Convert an ``(H, W, 4)`` RGBE array to ``(H, W, 3)`` scene-linear float32.

    A zero exponent means the pixel is exactly black; otherwise the shared
    exponent scales the 8-bit mantissas by ``2 ** (e - 136)`` (128 bias + 8 bits
    of mantissa).
    """
    mantissa = rgbe[:, :, :3].astype(np.float32)
    exponent = rgbe[:, :, 3].astype(np.int32)
    scale = np.ldexp(np.float32(1.0), exponent - 136).astype(np.float32)
    scale[exponent == 0] = 0.0
    return mantissa * scale[:, :, np.newaxis]


def decode_radiance(data: bytes) -> DecodedRadiance:
    """Decode Radiance HDR bytes into scene-linear RGB.

    Args:
        data: Full file contents.

    Returns:
        A :class:`DecodedRadiance` with ``(H, W, 3)`` scene-linear float32 pixels.

    Raises:
        RadianceDecodeError: On a malformed file or an unsupported (old-style RLE)
            variant.
    """
    if not is_radiance_bytes(data):
        raise RadianceDecodeError("Not a Radiance HDR file (bad magic)")

    variables, offset = _parse_header(data)

    newline = data.find(b"\n", offset)
    if newline == -1:
        raise RadianceDecodeError("Radiance file has no resolution line")
    rows, cols, flip_v, flip_h, transposed = _parse_resolution(
        data[offset:newline].strip().decode("latin-1")
    )
    if rows <= 0 or cols <= 0:
        raise RadianceDecodeError(f"Invalid Radiance dimensions {cols}x{rows}")

    pos = newline + 1

    # New-style RLE is signalled per scanline by 0x02 0x02 followed by the scanline
    # length as a big-endian 16-bit value. It is only legal for lengths 8..32767.
    use_rle = (
        8 <= cols < 32768
        and pos + 4 <= len(data)
        and data[pos] == 2
        and data[pos + 1] == 2
        and ((data[pos + 2] << 8) | data[pos + 3]) == cols
    )

    if use_rle:
        rgbe = np.zeros((rows, cols, 4), dtype=np.uint8)
        for row in range(rows):
            if pos + 4 > len(data):
                raise RadianceDecodeError(f"Truncated Radiance data at row {row}")
            if not (
                data[pos] == 2
                and data[pos + 1] == 2
                and ((data[pos + 2] << 8) | data[pos + 3]) == cols
            ):
                raise RadianceDecodeError(f"Radiance row {row} has an invalid new-style RLE marker")
            pos += 4
            planes, pos = _decode_rle_scanline(data, pos, cols)
            rgbe[row] = planes.T
    else:
        expected = rows * cols * 4
        available = len(data) - pos
        if available >= expected:
            # Exactly (or more than) one uncompressed pixel per cell: flat data.
            # Byte count is the unambiguous discriminator against old-style RLE,
            # which is always shorter — sniffing for the (1,1,1,count) run marker
            # would false-positive on legitimately dark pixels.
            rgbe = (
                np.frombuffer(data, dtype=np.uint8, count=expected, offset=pos)
                .reshape(rows, cols, 4)
                .copy()
            )
        else:
            rgbe = _decode_old_rle(data, pos, rows, cols)

    rgb = _rgbe_to_linear(rgbe)

    # EXPOSURE is cumulative: the stored values were multiplied by it, so dividing
    # recovers absolute radiance.
    exposure = variables.get("EXPOSURE")
    applied_exposure = None
    if exposure:
        try:
            factor = float(exposure)
            if factor > 0:
                rgb = rgb / np.float32(factor)
                applied_exposure = factor
        except ValueError:
            pass

    # Storage order -> image order (Y, X), then apply any axis inversions.
    if transposed:
        rgb = np.swapaxes(rgb, 0, 1)
    if flip_v:
        rgb = rgb[::-1]
    if flip_h:
        rgb = rgb[:, ::-1]

    info: dict[str, Any] = {
        "radiance_format": variables.get("FORMAT", ""),
        "radiance_rle": use_rle,
    }
    if applied_exposure is not None:
        info["radiance_exposure"] = applied_exposure
    if "GAMMA" in variables:
        info["radiance_gamma"] = variables["GAMMA"]
    return DecodedRadiance(rgb=np.ascontiguousarray(rgb, dtype=np.float32), info=info)
