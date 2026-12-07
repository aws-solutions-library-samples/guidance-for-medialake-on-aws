"""The lossless thumbnail path, which this node does NOT take by default.

image-proxy's thumbnails are photographs, where lossless costs about 8x and buys
nothing a grid reader can see, so its default is lossy — the opposite of
document-proxy and model-proxy, whose content compresses better losslessly than the
quantiser manages. See DEFAULT_THUMBNAIL_LOSSLESS in the handler for the measurements.

What is tested here is that the MACHINERY is correct, so a pipeline that opts in
(thumbnails used to judge an asset, not to find it) gets a genuinely lossless encode,
and that opting in cannot leak into the viewing proxy.

Two things are checked, because either alone would miss the real failure:

* the OPTIONS handed to ``webpsave``, since libvips accepts ``Q`` in lossless mode
  and silently disregards it — so a call that sets only ``Q`` and believes itself
  lossless produces a lossy file and no error;
* that the flag reaches EVERY ladder rung and no proxy render, which is a wiring
  property the options alone cannot show.

libvips is container-only (the Dockerfile installs ``pyvips[binary]``), so the
encoder is faked here exactly as the rest of this suite fakes it. The real-bytes
proof that ``lossless=True`` yields a ``VP8L`` stream whose pixels round-trip
unchanged lives in document-proxy's suite, where Pillow — the same libwebp — is the
actual encoder.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

_spec = importlib.util.spec_from_file_location("ip_handler_lossless", _SRC / "handler.py")
assert _spec and _spec.loader
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)


# ---------------------------------------------------------------------------
# Fakes that RECORD the encode options
# ---------------------------------------------------------------------------


class _RecordingImage:
    def __init__(self, width: int, height: int, calls: list[dict[str, Any]]) -> None:
        self.width = width
        self.height = height
        self._calls = calls

    def write_to_buffer(self, suffix: str, **kwargs) -> bytes:
        assert suffix == ".webp"
        self._calls.append(dict(kwargs))
        return b"WEBPDATA"

    def thumbnail_image(self, width: int, **kwargs):  # noqa: ARG002
        return _RecordingImage(width, int(width * 0.75), self._calls)


class _RecordingVips:
    """Stands in for the ``pyvips`` module, capturing every webpsave option set."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        outer = self

        class _Factory:
            @staticmethod
            def thumbnail_buffer(data: bytes, width: int, **kwargs):  # noqa: ARG004
                if kwargs.get("crop"):
                    return _RecordingImage(width, width, outer.calls)
                return _RecordingImage(width, int(width * 0.75), outer.calls)

        self.Image = _Factory


# ---------------------------------------------------------------------------
# The encode options themselves
# ---------------------------------------------------------------------------


def test_the_default_is_lossy_on_this_node() -> None:
    """image-proxy's thumbnails are PHOTOGRAPHS, so its default is the opposite of
    document-proxy's and model-proxy's — and that divergence is deliberate, measured,
    and worth a test that fails if someone "fixes" the inconsistency.

    Lossless costs ~8x here (800px tier: 63KB -> 510KB) and there is no useful middle
    setting: Q82 -> Q100 costs 3.4x while the worst pixel error does not move, because
    it sits on hard edges rather than in the quantiser's average. At grid sizes that
    floor is not visible; the page weight is. On rendered text and flat-shaded
    geometry, lossless is exact AND smaller, which is why the other two default on.
    """
    assert h.DEFAULT_THUMBNAIL_LOSSLESS is False


def test_the_lossless_path_still_works_when_a_pipeline_opts_in() -> None:
    """The default is lossy, not the capability. A pipeline whose thumbnails are used
    to JUDGE an asset must still be able to turn this on."""
    vips = _RecordingVips()
    h._render_webp(vips, b"src", size=400, square=False, quality=82, lossless=True)
    assert vips.calls == [{"strip": True, "lossless": True, "effort": h._LOSSLESS_EFFORT}]


def test_lossless_options_do_not_pass_a_quantiser_quality() -> None:
    """``Q`` is meaningless under lossless and libvips ignores it silently, so
    passing it would leave a reader unable to tell which mode is in force."""
    opts = h._webp_encode_options(82, True)
    assert opts["lossless"] is True
    assert "Q" not in opts
    # Effort must be raised: the libvips default spends little time, and a thumbnail
    # is encoded once and served for the life of the asset.
    assert opts["effort"] == h._LOSSLESS_EFFORT


def test_lossy_options_carry_the_quality_and_no_lossless_flag() -> None:
    assert h._webp_encode_options(82, False) == {"Q": 82}


# ---------------------------------------------------------------------------
# The wiring: which renditions actually get the flag
# ---------------------------------------------------------------------------


def test_a_lossless_tier_asks_webpsave_for_lossless() -> None:
    vips = _RecordingVips()
    h._render_webp(vips, b"src", size=400, square=False, quality=82, lossless=True)
    # `strip=True` is passed alongside in both modes: thumbnails carry no metadata,
    # and the renditions are already converted to sRGB so nothing is lost by it.
    assert vips.calls == [{"strip": True, "lossless": True, "effort": h._LOSSLESS_EFFORT}]


def test_render_webp_defaults_to_lossy_so_the_proxy_is_unaffected() -> None:
    """The proxy calls ``_render_webp`` WITHOUT the flag. A default of lossless would
    silently make every 2048 px proxy enormous."""
    vips = _RecordingVips()
    h._render_webp(vips, b"src", size=2048, square=False, quality=82)
    assert vips.calls == [{"strip": True, "Q": 82}]


def test_render_from_image_defaults_to_lossy_too() -> None:
    """The RAW/EXR path renders the proxy through ``_render_webp_from_image``."""
    calls: list[dict[str, Any]] = []
    image = _RecordingImage(4000, 3000, calls)
    h._render_webp_from_image(image, size=2048, quality=82)
    assert calls == [{"strip": True, "Q": 82}]


def test_every_ladder_tier_is_lossless() -> None:
    """The ladder is what registers as still/thumbnail, so ALL rungs must be
    lossless — not merely the first one the renderer happens to produce."""
    vips = _RecordingVips()
    tiers = h._render_thumbnail_ladder(
        lambda size, q, ll: h._render_webp(
            vips, b"src", size=size, square=False, quality=q, lossless=ll
        ),
        quality=82,
        lossless=True,
    )
    assert len(tiers) == len(h.THUMBNAIL_LADDER)
    assert vips.calls, "no encode happened"
    for opts in vips.calls:
        assert opts.get("lossless") is True
        assert "Q" not in opts


def test_the_ladder_honours_an_explicit_opt_out() -> None:
    """The knob has to work in both directions or it is not a knob."""
    vips = _RecordingVips()
    h._render_thumbnail_ladder(
        lambda size, q, ll: h._render_webp(
            vips, b"src", size=size, square=False, quality=q, lossless=ll
        ),
        quality=70,
        lossless=False,
    )
    assert vips.calls
    for opts in vips.calls:
        assert opts == {"strip": True, "Q": 70}
