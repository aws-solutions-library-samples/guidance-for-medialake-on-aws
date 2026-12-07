#!/usr/bin/env python3
"""Generate the synthetic source images of ``image-to-image@1``.

The test set allows only synthetic or licensed inputs. These are drawn here from geometry alone, with the
standard library, so anyone can regenerate them byte for byte and check them against the
SHA-256 values in ``test-set.yaml``::

    python3 extensions/models/test-sets/image-to-image/1/make_sources.py
"""

from __future__ import annotations

import math
import struct
import zlib
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = H = 512
Pixel = tuple[int, int, int]


def png(width: int, height: int, pixel: Callable[[int, int], Pixel]) -> bytes:
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            rows.extend(pixel(x, y))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data))
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )


def sky_and_hills(x: int, y: int) -> Pixel:
    ridge = H * 0.62 + 40 * math.sin(x / 70) + 20 * math.sin(x / 23)
    if y > ridge:
        return (40, 110 + (y - int(ridge)) // 6, 50)
    t = y / H
    return (int(120 + 100 * t), int(170 + 60 * t), 235)


def red_cube(x: int, y: int) -> Pixel:
    if 150 <= x < 362 and 190 <= y < 402:
        return (200, 30, 30)
    if (
        190 <= x < 402
        and 150 <= y < 190
        and x - 190 <= 402 - x
        and (y - 150) >= (x - 362)
    ):
        return (230, 70, 70)
    floor = 200 if (x // 64 + y // 64) % 2 else 230
    return (floor, floor, floor) if y > 402 else (245, 245, 245)


def circles(x: int, y: int) -> Pixel:
    for cx, cy, r, col in (
        (150, 180, 90, (30, 90, 200)),
        (330, 250, 120, (240, 180, 20)),
        (220, 380, 70, (20, 160, 90)),
    ):
        if (x - cx) ** 2 + (y - cy) ** 2 <= r * r:
            return col
    return (250, 248, 240)


def stripes(x: int, y: int) -> Pixel:
    band = (x + y) // 48 % 4
    return [(220, 60, 60), (240, 200, 60), (60, 160, 220), (90, 200, 120)][band]


def room(x: int, y: int) -> Pixel:
    if y > 360:
        return (140, 100, 60)  # floor
    if 80 <= x < 220 and 120 <= y < 260:
        return (180, 220, 255)  # window
    if 300 <= x < 440 and 250 <= y < 360:
        return (90, 60, 120)  # sofa
    return (230, 220, 200)


SOURCES = {
    "landscape.png": sky_and_hills,
    "cube.png": red_cube,
    "circles.png": circles,
    "stripes.png": stripes,
    "room.png": room,
}


def main() -> None:
    out = HERE / "inputs"
    out.mkdir(exist_ok=True)
    for name, fn in SOURCES.items():
        (out / name).write_bytes(png(W, H, fn))


if __name__ == "__main__":
    main()
