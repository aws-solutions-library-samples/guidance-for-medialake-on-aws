"""The thumbnail is encoded losslessly; the 2048 px preview is not.

Pillow is the real encoder here, so this is the one place the guarantee can be
checked on actual bytes rather than on the arguments passed. It matters that it is
checked somewhere: under ``lossless=True`` Pillow's ``quality`` argument changes
meaning from fidelity to compression EFFORT, so passing the lossy default of 82
there would quietly ask for a cheaper search instead of a better image — and produce
a valid file either way.

A document thumbnail is rendered text and line art, which is where a lossy quantiser
is most obviously wrong: it rings around glyph edges, exactly where legibility lives.
On that content lossless WebP is also SMALLER than quality-82 lossy, so the usual
size objection does not apply — one of the assertions below pins that, because it is
the fact that makes this choice free here and it should not be quietly lost.

Ground truth is the WebP container's own image chunk: ``VP8L`` is lossless, ``VP8 ``
is lossy.
"""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

_spec = importlib.util.spec_from_file_location("dp_handler_lossless", _SRC / "handler.py")
assert _spec and _spec.loader
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)

Image = pytest.importorskip("PIL.Image", reason="Pillow is the encoder under test")


def webp_mode(data: bytes) -> str:
    """``"lossless"`` / ``"lossy"``, read from the WebP container itself."""
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP", "not a WebP file"
    fourcc = data[12:16]
    if fourcc in (b"VP8L", b"VP8 "):
        return "lossless" if fourcc == b"VP8L" else "lossy"
    if fourcc == b"VP8X":  # extended container — walk to the image chunk
        i = 12
        while i + 8 <= len(data):
            cid = data[i : i + 4]
            size = int.from_bytes(data[i + 4 : i + 8], "little")
            if cid in (b"VP8L", b"VP8 "):
                return "lossless" if cid == b"VP8L" else "lossy"
            i += 8 + size + (size & 1)
    return f"unknown({fourcc!r})"


def _page(width: int = 512, height: int = 512):
    """A rendered page: white ground, hard-edged dark strokes — text-like."""
    from PIL import ImageDraw

    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    for row in range(12, height - 12, 14):
        draw.line([10, row, width - 10, row], fill=(20, 20, 20), width=2)
        draw.rectangle([10, row - 8, 10 + (row * 7 % (width - 40)), row - 3], fill=(60, 60, 60))
    return img


def _encode(img, *, lossless: bool) -> bytes:
    buf = io.BytesIO()
    if lossless:
        img.save(buf, format="WEBP", lossless=True, method=h._LOSSLESS_METHOD)
    else:
        img.save(buf, format="WEBP", quality=h.DEFAULT_QUALITY)
    return buf.getvalue()


def test_the_default_is_lossless() -> None:
    assert h.DEFAULT_THUMBNAIL_LOSSLESS is True


def test_a_lossless_encode_is_a_VP8L_stream() -> None:
    assert webp_mode(_encode(_page(), lossless=True)) == "lossless"


def test_a_lossy_encode_is_a_VP8_stream() -> None:
    """The control: without the flag the same content is lossy, so the assertion
    above is detecting the flag rather than a property of the content."""
    assert webp_mode(_encode(_page(), lossless=False)) == "lossy"


def test_a_lossless_encode_round_trips_the_exact_pixels() -> None:
    src = _page()
    decoded = Image.open(io.BytesIO(_encode(src, lossless=True))).convert("RGB")
    assert decoded.size == src.size
    assert list(decoded.get_flattened_data()) == list(src.get_flattened_data())


def test_a_lossy_encode_does_not_round_trip() -> None:
    """Names what is actually being avoided: on this content the quantiser changes
    pixels, and those changes land on glyph edges."""
    src = _page()
    decoded = Image.open(io.BytesIO(_encode(src, lossless=False))).convert("RGB")
    assert list(decoded.get_flattened_data()) != list(src.get_flattened_data())


def test_lossless_is_not_larger_on_rendered_text() -> None:
    """The size objection to lossless does not apply to this node's content.

    Rendered pages are mostly flat white with hard strokes, which lossless WebP
    compresses better than the quantiser does. If this ever flips, the trade-off
    changed and the default deserves rethinking rather than silently costing storage.
    """
    src = _page()
    assert len(_encode(src, lossless=True)) < len(_encode(src, lossless=False))


def test_the_renderer_defaults_to_a_lossless_thumbnail() -> None:
    """The signature default matters: ``_render_renditions`` is called from one place
    today, and a future caller that forgets the kwarg must still get lossless."""
    import inspect

    sig = inspect.signature(h._render_renditions)
    assert sig.parameters["thumbnail_lossless"].default is h.DEFAULT_THUMBNAIL_LOSSLESS
