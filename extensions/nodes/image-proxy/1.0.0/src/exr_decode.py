"""OpenEXR decoding — multi-part / AOV aware, with deep-image flattening.

libvips as shipped in the ``pyvips-binary`` wheel has **no OpenEXR loader at all**
(verified: ``openexrload`` is not a registered operation), so EXR is decoded here
with the official ``OpenEXR`` Python bindings instead. Doing it ourselves is also
what makes the hard cases possible — libvips' loader, even when present, exposes
only the default part's RGBA and cannot read deep files:

* **Multi-part / AOV** — a render is rarely one image. This picks the *beauty*
  image out of the parts and channel layers (``RGBA`` / ``RGB`` / ``beauty`` /
  ``composite`` …) and deliberately skips data passes (``Z``, normals, motion
  vectors, cryptomattes) that would otherwise render as psychedelic garbage. A
  data pass is still used as a last resort — a depth-pass proxy beats no proxy.
* **Deep** (``deepscanline`` / ``deeptile``) — every pixel holds a list of
  samples. They are flattened by compositing front-to-back with the ``over``
  operator, which is the only way to get a viewable flat image out of a deep file.

Pixel values are **scene-linear**: the caller is expected to run them through
:mod:`tonemap` before writing an 8-bit rendition.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

__all__ = [
    "EXR_EXTENSIONS",
    "EXR_MAGIC",
    "DecodedExr",
    "DeepBudgetExceededError",
    "ExrDecodeError",
    "decode_exr",
    "is_exr_bytes",
    "read_exr_header_summary",
]

# ``.sxr`` is a stereo EXR — same container, two views.
EXR_EXTENSIONS = frozenset({"exr", "sxr"})

# OpenEXR magic number, 0x76, 0x2f, 0x31, 0x01.
EXR_MAGIC = b"\x76\x2f\x31\x01"

# Channel layers that are DATA, not a viewable image. Rendering a normal or
# motion-vector pass as if it were colour produces a meaningless image, so these
# lose to any real colour layer during beauty selection.
_DATA_LAYERS = frozenset(
    {
        "z",
        "depth",
        "zback",
        "n",
        "normal",
        "normals",
        "p",
        "position",
        "motion",
        "mv",
        "velocity",
        "forward",
        "backward",
        "uv",
        "st",
        "id",
        "ids",
        "objectid",
        "materialid",
        "primid",
        "samplecount",
        "mask",
        "cryptomatte",
        "crypto",
    }
)

# Layer names that positively identify the final composited image.
_BEAUTY_LAYERS = (
    "rgba",
    "rgb",
    "beauty",
    "composite",
    "comp",
    "final",
    "main",
    "default",
    "combined",
    "color",
    "colour",
)

# Deep flattening materialises every sample of the part in memory. These caps turn
# a would-be OOM kill (which surfaces as an opaque Lambda failure) into an explicit,
# actionable error.
DEFAULT_MAX_DEEP_PIXELS = 8_912_896  # ~4K (4096 x 2176)
DEFAULT_MAX_DEEP_SAMPLES = 80_000_000

# Channel base names the bindings fold into one grouped array, and the names a
# separate (un-folded) alpha channel goes by.
_RGB_BASES = frozenset({"R", "G", "B"})
_RGBA_BASES = frozenset({"R", "G", "B", "A"})
_ALPHA_BASES = frozenset({"a", "alpha"})


class ExrDecodeError(RuntimeError):
    """Raised when no viewable image can be decoded from an EXR."""


class DeepBudgetExceededError(ExrDecodeError):
    """Raised when a deep EXR is too large to flatten within the memory budget."""


@dataclass
class DecodedExr:
    """A flat, scene-linear image selected out of an EXR.

    Attributes:
        rgb: ``(H, W, 3)`` scene-linear float32.
        alpha: Optional ``(H, W)`` straight (un-premultiplied) coverage in 0-1.
        info: Technical facts about what was decoded, for the node's output
            metadata (which part/layer was chosen, deep-ness, part inventory).
    """

    rgb: np.ndarray
    alpha: np.ndarray | None = None
    info: dict[str, Any] = field(default_factory=dict)


def _load_openexr() -> Any:
    """Import and return the ``OpenEXR`` module.

    Indirected so unit tests can monkeypatch a fake and run without the native
    library, matching the ``_load_vips`` / ``_load_rawpy`` convention.
    """
    import OpenEXR  # noqa: PLC0415

    return OpenEXR


def is_exr_bytes(data: bytes) -> bool:
    """Return True when ``data`` starts with the OpenEXR magic number."""
    return len(data) >= 4 and data[:4] == EXR_MAGIC


def _layer_base(name: str) -> str:
    """Normalise a grouped-channel key to a comparable layer name.

    The bindings' grouped mode returns keys like ``"RGBA"``, ``"diffuse"`` or
    ``"light1.specular"``; only the trailing element identifies the pass.
    """
    return name.rsplit(".", 1)[-1].strip().lower()


def _channel_count(pixels: np.ndarray) -> int:
    """Number of channels in a grouped channel array (2D array == 1 channel)."""
    if pixels.ndim == 2:
        return 1
    return int(pixels.shape[2])


def _header_channel_names(header: dict[str, Any]) -> list[str]:
    """Raw (ungrouped) channel names from a part header, in header order."""
    names: list[str] = []
    for channel in header.get("channels") or []:
        name = str(getattr(channel, "name", channel))
        if name:
            names.append(name)
    return names


def _grouped_channel_map(header: dict[str, Any]) -> dict[str, int]:
    """Rebuild the bindings' GROUPED channel keys, and their channel counts, from
    the header's ungrouped channel list.

    Needed because ``File(path, header_only=True)`` leaves ``part.channels`` empty —
    and the header is the only thing available before pixels are read. The bindings
    fold a layer's ``R``/``G``/``B`` (plus ``A`` when present) into one array keyed
    by the layer prefix — ``"RGB"``/``"RGBA"`` when there is no prefix — and leave
    every other channel on its own full name. Mirrored here, and pinned by
    ``test_grouped_channel_map_matches_bindings`` against real files.
    """
    names = _header_channel_names(header)
    bases_by_prefix: dict[str, set[str]] = {}
    for name in names:
        prefix, _, base = name.rpartition(".")
        bases_by_prefix.setdefault(prefix, set()).add(base)

    grouped: dict[str, int] = {}
    for name in names:
        prefix, _, base = name.rpartition(".")
        bases = bases_by_prefix[prefix]
        if base in _RGBA_BASES and _RGB_BASES <= bases:
            count = 4 if "A" in bases else 3
            grouped[prefix or ("RGBA" if count == 4 else "RGB")] = count
        else:
            grouped[name] = 1
    return grouped


def _select_layer(parts: list[Any]) -> tuple[int, str] | None:
    """Pick the best ``(part_index, layer_key)`` from part/header metadata alone.

    Selection deliberately reads no pixels: see :func:`decode_exr`.
    """
    best: tuple[int, int, str] | None = None
    for part_index, part in enumerate(parts):
        try:
            grouped = _grouped_channel_map(dict(part.header))
            part_name = part.name() or ""
        except Exception:  # noqa: BLE001 — skip unreadable parts
            continue
        for layer_key, count in grouped.items():
            candidate = (_rank_layer(part_name, layer_key, count), part_index, layer_key)
            if best is None or candidate[:2] < best[:2]:
                best = candidate
    return None if best is None else (best[1], best[2])


def _select_layer_from_pixels(parts: list[Any]) -> tuple[int, str] | None:
    """Fallback selection over already-decoded parts, keyed on real grouped names.

    Used only when the header-derived key is absent from the opened file, so a
    grouping shape this module has not seen degrades to the previous behaviour
    instead of failing to decode.
    """
    best: tuple[int, int, str] | None = None
    for part_index, part in enumerate(parts):
        try:
            channels = part.channels
        except Exception:  # noqa: BLE001 — skip unreadable parts
            continue
        for layer_key, channel in channels.items():
            pixels = channel.pixels
            if pixels is None:
                continue
            count = 1 if pixels.dtype == object else _channel_count(pixels)
            candidate = (
                _rank_layer(part.name() or "", layer_key, count),
                part_index,
                layer_key,
            )
            if best is None or candidate[:2] < best[:2]:
                best = candidate
    return None if best is None else (best[1], best[2])


def _header_dimensions(header: dict[str, Any]) -> tuple[int, int]:
    """``(width, height)`` from a part header's dataWindow.

    ``part.width()`` / ``part.height()`` report 0 when the file was opened
    ``header_only``, so the window is the only usable source there.
    """
    window = header.get("dataWindow")
    if window is None:
        return 0, 0
    x0, y0, x1, y1 = _window_box(window)
    return max(0, x1 - x0 + 1), max(0, y1 - y0 + 1)


def _sibling_alpha(channels: Any, layer_key: str) -> np.ndarray | None:
    """Find a separate alpha channel belonging to the chosen colour layer.

    A layer whose alpha is literally named ``A`` arrives already folded into a
    4-channel array, so nothing is needed. Two real shapes leave alpha on its own
    grouped key, and only the first was handled:

    * a top-level ``A`` shared by AOV layers — ``layer1.R/G/B`` + ``A`` groups to
      ``{"layer1", "A"}``; and
    * a layer-qualified alpha the grouper will not fold in because it is not named
      exactly ``A`` — ``diffuse.R/G/B`` + ``diffuse.alpha`` groups to
      ``{"diffuse", "diffuse.alpha"}``, whose coverage was silently dropped.

    Returns the first valid 2-D candidate, flat ``A`` first.
    """
    candidates = ["A"]
    try:
        keys = list(channels.keys())
    except Exception:  # noqa: BLE001 — a channel map we cannot enumerate
        keys = []
    for key in keys:
        prefix, _, base = key.rpartition(".")
        if prefix == layer_key and base.lower() in _ALPHA_BASES:
            candidates.append(key)

    for key in candidates:
        channel = channels.get(key)
        if channel is None:
            continue
        pixels = channel.pixels
        if pixels is not None and pixels.ndim == 2:
            return np.asarray(pixels, dtype=np.float32)
    return None


def _rank_layer(part_name: str, layer_key: str, channels: int) -> int:
    """Score a (part, layer) candidate for "is this the beauty image?".

    Lower is better. The ordering encodes: an explicitly RGBA/RGB layer beats a
    beauty-named layer, which beats any other colour layer, which beats a
    single-channel luminance pass, which beats a data pass.
    """
    base = _layer_base(layer_key)
    is_data = base in _DATA_LAYERS or base.startswith("cryptomatte")
    part_bonus = -1 if _layer_base(part_name) in _BEAUTY_LAYERS else 0

    if layer_key == "RGBA":
        rank = 0
    elif layer_key == "RGB":
        rank = 10
    elif base in _BEAUTY_LAYERS and channels >= 3:
        rank = 20
    elif channels >= 3 and not is_data:
        rank = 30
    elif base in {"y", "luminance", "luma"}:
        rank = 40
    elif channels == 1 and not is_data:
        rank = 50
    elif channels >= 3:
        rank = 60  # data pass, but at least it is colour-shaped
    else:
        rank = 70  # single-channel data pass — last resort
    return rank + part_bonus


def _window_box(window: Any) -> tuple[int, int, int, int]:
    """Normalise an EXR window attribute to ``(xmin, ymin, xmax, ymax)`` inclusive."""
    lo, hi = window
    return int(lo[0]), int(lo[1]), int(hi[0]), int(hi[1])


def _fit_to_display_window(
    rgb: np.ndarray,
    alpha: np.ndarray | None,
    header: dict[str, Any],
) -> tuple[np.ndarray, np.ndarray | None, bool]:
    """Crop/pad a data-window raster onto the file's display window.

    VFX renders routinely carry overscan (dataWindow larger than displayWindow) or
    a partial render region (smaller). The displayWindow is the authoritative frame,
    so honouring it is what makes the proxy match what a compositor sees. Padding is
    transparent/black.

    Returns ``(rgb, alpha, adjusted)``.
    """
    data_win = header.get("dataWindow")
    disp_win = header.get("displayWindow")
    if data_win is None or disp_win is None:
        return rgb, alpha, False

    dx0, dy0, dx1, dy1 = _window_box(data_win)
    px0, py0, px1, py1 = _window_box(disp_win)
    if (dx0, dy0, dx1, dy1) == (px0, py0, px1, py1):
        return rgb, alpha, False

    out_h, out_w = py1 - py0 + 1, px1 - px0 + 1
    if out_h <= 0 or out_w <= 0:
        return rgb, alpha, False

    # Intersection of the two windows, in absolute pixel coordinates.
    ix0, iy0 = max(dx0, px0), max(dy0, py0)
    ix1, iy1 = min(dx1, px1), min(dy1, py1)

    canvas = np.zeros((out_h, out_w, rgb.shape[2]), dtype=np.float32)
    out_alpha = None if alpha is None else np.zeros((out_h, out_w), dtype=np.float32)

    if ix1 >= ix0 and iy1 >= iy0:
        src = (slice(iy0 - dy0, iy1 - dy0 + 1), slice(ix0 - dx0, ix1 - dx0 + 1))
        dst = (slice(iy0 - py0, iy1 - py0 + 1), slice(ix0 - px0, ix1 - px0 + 1))
        canvas[dst] = rgb[src]
        if out_alpha is not None and alpha is not None:
            out_alpha[dst] = alpha[src]

    return canvas, out_alpha, True


def _as_rgb_alpha(
    pixels: np.ndarray, sibling_alpha: np.ndarray | None
) -> tuple[np.ndarray, np.ndarray | None]:
    """Split a grouped channel array into ``(H, W, 3)`` RGB plus optional alpha."""
    arr = np.asarray(pixels, dtype=np.float32)
    if arr.ndim == 2:
        rgb = np.repeat(arr[:, :, np.newaxis], 3, axis=2)
        return rgb, sibling_alpha
    channels = arr.shape[2]
    if channels >= 4:
        return np.ascontiguousarray(arr[:, :, :3]), np.ascontiguousarray(arr[:, :, 3])
    if channels == 3:
        return arr, sibling_alpha
    if channels == 2:
        # Conventionally a luminance/alpha pair.
        rgb = np.repeat(arr[:, :, :1], 3, axis=2)
        return rgb, np.ascontiguousarray(arr[:, :, 1])
    rgb = np.repeat(arr[:, :, :1], 3, axis=2)
    return rgb, sibling_alpha


def _cell_lengths(obj_array: np.ndarray) -> np.ndarray:
    """Per-pixel sample counts of a deep object array."""
    flat = obj_array.ravel()
    return np.fromiter(
        (0 if cell is None else len(cell) for cell in flat),
        dtype=np.int64,
        count=flat.size,
    )


def flatten_deep(
    samples_obj: np.ndarray,
    depth_obj: np.ndarray | None,
    *,
    max_samples: int = DEFAULT_MAX_DEEP_SAMPLES,
) -> tuple[np.ndarray, np.ndarray]:
    """Composite a deep channel's per-pixel samples into a flat RGBA image.

    Deep samples are stored **premultiplied**, so the correct flattening is a
    front-to-back ``over``: each sample contributes only the light that gets past
    everything in front of it. With ``T_i`` the transmittance accumulated before
    sample ``i``::

        T_i   = prod_{j<i} (1 - a_j)
        rgb   = sum_i  T_i * rgb_i
        alpha = 1 - prod_i (1 - a_i)

    This is computed as a segmented cumulative product in log space so the whole
    image is done in a handful of vectorised passes — a per-pixel Python loop over
    a 4K deep image would take minutes and time the Lambda out.

    Args:
        samples_obj: ``(H, W)`` object array; each cell is ``(n_samples, C)``.
        depth_obj: Optional ``(H, W)`` object array of ``(n_samples,)`` depths, used
            to sort samples front-to-back. Without it, stored order is trusted.
        max_samples: Guard against unbounded memory use.

    Returns:
        ``(rgb, alpha)`` where rgb is ``(H, W, 3)`` scene-linear with **straight**
        (un-premultiplied) colour, and alpha is ``(H, W)`` in 0-1.

    Raises:
        DeepBudgetExceededError: If the total sample count exceeds ``max_samples``.
    """
    height, width = samples_obj.shape
    counts = _cell_lengths(samples_obj)
    total = int(counts.sum())

    rgb_out = np.zeros((height * width, 3), dtype=np.float32)
    alpha_out = np.zeros(height * width, dtype=np.float32)
    if total == 0:
        return rgb_out.reshape(height, width, 3), alpha_out.reshape(height, width)
    if total > max_samples:
        raise DeepBudgetExceededError(
            f"Deep EXR has {total:,} samples, above the {max_samples:,} budget. "
            "Raise max_deep_samples on the node, or pre-flatten the file."
        )

    def _stack(obj_array: np.ndarray, expect_2d: bool) -> np.ndarray:
        cells = [c for c in obj_array.ravel() if c is not None and len(c)]
        stacked = np.concatenate(
            [np.asarray(c, dtype=np.float32) for c in cells],
            axis=0,
        )
        if expect_2d and stacked.ndim == 1:
            stacked = stacked[:, np.newaxis]
        return stacked

    samples = _stack(samples_obj, expect_2d=True)
    pixel_index = np.repeat(np.arange(height * width, dtype=np.int64), counts)

    depths = None
    if depth_obj is not None:
        depth_counts = _cell_lengths(depth_obj)
        # The format requires every channel of a deep part to share sample counts;
        # if a file violates that, sorting would silently mis-pair samples, so the
        # depth channel is ignored rather than trusted.
        if np.array_equal(depth_counts, counts):
            depths = _stack(depth_obj, expect_2d=False).reshape(-1)

    if depths is not None:
        order = np.lexsort((depths, pixel_index))
    else:
        order = np.argsort(pixel_index, kind="stable")
    samples = samples[order]
    pixel_index = pixel_index[order]

    channels = samples.shape[1]
    if channels >= 4:
        sample_alpha = np.clip(samples[:, 3], 0.0, 1.0)
    else:
        # No alpha channel: samples are opaque, so the frontmost one wins.
        sample_alpha = np.ones(samples.shape[0], dtype=np.float32)

    if channels >= 3:
        sample_rgb = samples[:, :3]
    else:
        sample_rgb = np.repeat(samples[:, :1], 3, axis=1)

    # Segment boundaries: pixel_index is sorted, so a change marks a new pixel.
    starts = np.flatnonzero(np.concatenate(([True], pixel_index[1:] != pixel_index[:-1])))
    segment_pixels = pixel_index[starts]

    # log(1 - a), floored so a fully opaque sample does not produce -inf.
    log_transmit = np.log(np.maximum(1.0 - sample_alpha, 1e-6, dtype=np.float32))
    cum_inclusive = np.cumsum(log_transmit)
    cum_exclusive = cum_inclusive - log_transmit
    segment_lengths = np.diff(np.concatenate((starts, [pixel_index.size])))
    base = np.repeat(cum_exclusive[starts], segment_lengths)
    transmittance = np.exp(cum_exclusive - base)

    weighted = sample_rgb * transmittance[:, np.newaxis]
    for channel in range(3):
        rgb_out[:, channel] = np.bincount(
            pixel_index, weights=weighted[:, channel], minlength=height * width
        ).astype(np.float32)

    segment_log_sum = np.add.reduceat(log_transmit, starts)
    alpha_out[segment_pixels] = 1.0 - np.exp(segment_log_sum)

    # Deep colour is premultiplied; WebP wants straight alpha. Fully transparent
    # pixels keep their zeroed RGB (``where`` leaves ``out`` untouched there).
    divisor = alpha_out[:, np.newaxis]
    np.divide(rgb_out, divisor, out=rgb_out, where=divisor > 1e-6)

    return rgb_out.reshape(height, width, 3), alpha_out.reshape(height, width)


def _part_summary(part: Any, openexr: Any) -> dict[str, Any]:
    """One part's inventory, for the node's technical metadata.

    With ``header_only=True`` the bindings leave ``part.channels`` empty, so the
    channel list is taken from the header attribute in that case.
    """
    layers: list[str] = []
    try:
        layers = sorted(part.channels.keys())
    except Exception:  # noqa: BLE001 — inventory is best-effort
        layers = []
    if not layers:
        try:
            header_channels = part.header.get("channels") or []
            layers = sorted(str(getattr(channel, "name", channel)) for channel in header_channels)
        except Exception:  # noqa: BLE001
            layers = []
    return {
        "name": part.name() or "",
        "storage": str(part.type()),
        "width": int(part.width()),
        "height": int(part.height()),
        "layers": layers,
        "deep": _is_deep(part, openexr),
    }


def _is_deep(part: Any, openexr: Any) -> bool:
    """True when the part stores deep (per-pixel sample list) data."""
    storage = part.type()
    deep_types = {
        getattr(openexr, "deepscanline", object()),
        getattr(openexr, "deeptile", object()),
    }
    if storage in deep_types:
        return True
    return "deep" in str(storage).lower()


def read_exr_header_summary(path: str) -> dict[str, Any]:
    """Read only the EXR headers and summarise them (no pixel decode).

    Cheap enough to run on any size of file, so it doubles as the metadata source
    for the ``image-metadata`` node.
    """
    openexr = _load_openexr()
    with openexr.File(path, header_only=True) as exr_file:
        parts = [_part_summary(part, openexr) for part in exr_file.parts]
        first = exr_file.parts[0].header if exr_file.parts else {}
        summary: dict[str, Any] = {
            "part_count": len(parts),
            "parts": parts,
            "multipart": len(parts) > 1,
            "deep": any(p["deep"] for p in parts),
        }
        if "compression" in first:
            summary["compression"] = str(first["compression"])
        for key in ("dataWindow", "displayWindow"):
            if key in first:
                x0, y0, x1, y1 = _window_box(first[key])
                summary[key] = {
                    "x": x0,
                    "y": y0,
                    "width": x1 - x0 + 1,
                    "height": y1 - y0 + 1,
                }
        for key in ("pixelAspectRatio", "screenWindowWidth", "owner", "comments"):
            if key in first:
                summary[key] = first[key]
    return summary


def decode_exr(
    path: str,
    *,
    max_deep_pixels: int = DEFAULT_MAX_DEEP_PIXELS,
    max_deep_samples: int = DEFAULT_MAX_DEEP_SAMPLES,
) -> DecodedExr:
    """Decode the beauty image out of an EXR into scene-linear RGB(A).

    Args:
        path: Local filesystem path (the bindings are file-based, not buffer-based).
        max_deep_pixels: Refuse to flatten a deep part larger than this.
        max_deep_samples: Refuse to flatten more than this many deep samples.

    Returns:
        A :class:`DecodedExr` carrying scene-linear pixels plus selection metadata.

    Raises:
        ExrDecodeError: If no channel layer can be turned into a viewable image.
        DeepBudgetExceededError: If a deep part exceeds the configured budget.
    """
    openexr = _load_openexr()

    # Pass 1 — headers only, no pixels. Score every (part, layer) pair from the
    # header channel list and take the best: this is what makes multi-part/AOV files
    # work, the beauty layer is found wherever it lives. Doing it here rather than on
    # an opened file is what lets the deep budget actually protect anything — the
    # bindings decode EVERY channel of EVERY part eagerly at ``File(path)`` (there is
    # no per-channel read), so a budget checked after that open is checked after the
    # allocation it was meant to refuse.
    with openexr.File(path, header_only=True) as probe:
        probe_parts = list(probe.parts)
        if not probe_parts:
            raise ExrDecodeError("EXR contains no parts")
        selection = _select_layer(probe_parts)
        if selection is None:
            raise ExrDecodeError("EXR contains no readable channel layers")
        probe_part = probe_parts[selection[0]]
        if _is_deep(probe_part, openexr):
            width, height = _header_dimensions(dict(probe_part.header))
            if width * height > max_deep_pixels:
                raise DeepBudgetExceededError(
                    f"Deep EXR is {width}x{height} ({width * height:,} px), above the "
                    f"{max_deep_pixels:,} px budget for deep flattening."
                )

    with openexr.File(path) as exr_file:
        parts = list(exr_file.parts)
        if not parts:
            raise ExrDecodeError("EXR contains no parts")

        inventory = [_part_summary(part, openexr) for part in parts]

        part_index, layer_key = selection
        channels = parts[part_index].channels if part_index < len(parts) else {}
        chosen = channels.get(layer_key) if hasattr(channels, "get") else None
        if chosen is None or chosen.pixels is None:
            # The header-derived key is not in the opened file: an unrecognised
            # grouping shape. Fall back to selecting from the decoded channels.
            fallback = _select_layer_from_pixels(parts)
            if fallback is None:
                raise ExrDecodeError("EXR contains no readable channel layers")
            part_index, layer_key = fallback

        part = parts[part_index]
        channels = part.channels
        pixels = channels[layer_key].pixels
        header = dict(part.header)
        deep = _is_deep(part, openexr)

        info: dict[str, Any] = {
            "exr_part_index": part_index,
            "exr_part_name": part.name() or "",
            "exr_layer": layer_key,
            "exr_multipart": len(parts) > 1,
            "exr_deep": deep,
            "exr_part_count": len(parts),
            "exr_parts": inventory,
        }
        if "compression" in header:
            info["exr_compression"] = str(header["compression"])

        if deep:
            # The budget was already enforced on the header (above); re-check here so
            # the guard still holds if the fallback selection landed on a different,
            # larger deep part.
            height, width = int(part.height()), int(part.width())
            if height * width > max_deep_pixels:
                raise DeepBudgetExceededError(
                    f"Deep EXR is {width}x{height} ({height * width:,} px), above the "
                    f"{max_deep_pixels:,} px budget for deep flattening."
                )
            depth_obj = None
            for depth_key in ("Z", "z", "depth"):
                if depth_key in channels:
                    candidate_depth = channels[depth_key].pixels
                    if candidate_depth is not None and candidate_depth.dtype == object:
                        depth_obj = candidate_depth
                        break
            rgb, alpha = flatten_deep(pixels, depth_obj, max_samples=max_deep_samples)
            info["exr_deep_flattened"] = True
        else:
            rgb, alpha = _as_rgb_alpha(pixels, _sibling_alpha(channels, layer_key))

        rgb, alpha, adjusted = _fit_to_display_window(rgb, alpha, header)
        if adjusted:
            info["exr_display_window_applied"] = True

    return DecodedExr(rgb=rgb, alpha=alpha, info=info)
