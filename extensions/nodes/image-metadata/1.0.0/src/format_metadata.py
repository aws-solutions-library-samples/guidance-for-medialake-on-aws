"""Header-only metadata probes for formats libvips in this container cannot open.

The pinned ``pyvips-binary`` wheel ships a lean libvips (verified: no loader for
EXR, JPEG XL, JPEG 2000, Radiance HDR, Netpbm, DPX, or ImageMagick — hence none for
BMP/TGA/PSD/DDS/SGI/PCX/ICO either). Because this node runs FIRST in the default
image pipeline, a source libvips cannot open used to raise and kill the execution
*before* the proxy node ever ran. So the formats are probed here instead.

Everything in this module is **header-only**: an EXR is opened with
``header_only=True`` and Radiance/DPX are parsed from their fixed-size headers, so
cost is independent of image size. Nothing decodes pixels — that is the proxy
node's job.
"""

from __future__ import annotations

import struct
from typing import Any

__all__ = [
    "DPX_EXTENSIONS",
    "DPX_MAGIC_BE",
    "DPX_MAGIC_LE",
    "EXR_EXTENSIONS",
    "EXR_MAGIC",
    "PILLOW_ONLY_EXTENSIONS",
    "PSD_EXTENSIONS",
    "PSD_MAGIC",
    "RADIANCE_EXTENSIONS",
    "RADIANCE_MAGIC",
    "dpx_metadata",
    "exr_metadata",
    "jsonable",
    "pillow_metadata",
    "probe_backend",
    "psd_metadata",
    "radiance_metadata",
]

EXR_MAGIC = b"\x76\x2f\x31\x01"
EXR_EXTENSIONS = frozenset({"exr", "sxr"})

RADIANCE_MAGIC = (b"#?RADIANCE", b"#?RGBE")
RADIANCE_EXTENSIONS = frozenset({"hdr", "rgbe", "pic"})

DPX_MAGIC_BE = b"SDPX"
DPX_MAGIC_LE = b"XPDS"
DPX_EXTENSIONS = frozenset({"dpx"})

# Photoshop: PSD and PSB share the 8BPS signature, differing only in version.
PSD_MAGIC = b"8BPS"
PSD_EXTENSIONS = frozenset({"psd", "psb"})

# Mirrors image-proxy's routing list: formats only Pillow can open here.
PILLOW_ONLY_EXTENSIONS = frozenset(
    {
        "jp2",
        "j2k",
        "j2c",
        "jpc",
        "jpf",
        "jpx",
        "jxl",
        "bmp",
        "dib",
        "ico",
        "cur",
        "pcx",
        "dcx",
        "msp",
        "tga",
        "icb",
        "vda",
        "vst",
        "sgi",
        "rgb",
        "rgba",
        "bw",
        "pbm",
        "pgm",
        "ppm",
        "pnm",
        "pfm",
        # "psd"/"psb" route to psd_metadata (psd-tools) instead — Pillow's PSD
        # reader is version-1 only and cannot open PSB.
        "dds",
        "xbm",
        "xpm",
        "qoi",
        "ras",
        "sun",
        "im",
        "pxr",
        "icns",
        "fits",
        "fit",
        "blp",
        "ftc",
        "ftu",
    }
)

_MAX_RADIANCE_HEADER = 16384

# DPX header offsets (SMPTE 268M) — see dpx_decode in the image-proxy node.
_DPX_GENERIC_IMAGE_OFFSET = 768
_DPX_ELEMENT_OFFSET = 780

_DPX_DESCRIPTORS = {
    1: "red",
    2: "green",
    3: "blue",
    4: "alpha",
    6: "luma",
    50: "rgb",
    51: "rgba",
    52: "abgr",
    100: "cbycry",
    102: "cbycr",
    103: "cbycra",
}

_DPX_TRANSFERS = {
    0: "user_defined",
    1: "printing_density",
    2: "linear",
    3: "logarithmic",
    4: "unspecified_video",
    5: "smpte_274m",
    6: "itu_r709",
    7: "itu_r601_625",
    8: "itu_r601_525",
    9: "ntsc",
    10: "pal",
    11: "z_linear",
    12: "homogeneous",
}


def jsonable(value: Any, _depth: int = 0) -> Any:
    """Convert a probe value into something ``json.dumps`` accepts.

    Header attributes arrive as numpy arrays, numpy scalars, pybind enums and
    binding-specific objects. The node's output is serialised to S3 as JSON, so any
    of those would raise at the boundary rather than in this module — hence a
    defensive, recursive coercion.
    """
    if _depth > 6:
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, dict):
        return {str(k): jsonable(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v, _depth + 1) for v in value]

    # numpy scalars/arrays without importing numpy at module scope.
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        try:
            return jsonable(tolist(), _depth + 1)
        except Exception:  # noqa: BLE001
            return str(value)

    item = getattr(value, "item", None)
    if callable(item):
        try:
            return jsonable(item(), _depth + 1)
        except Exception:  # noqa: BLE001
            return str(value)

    # Enum-like (pybind enums expose .name/.value).
    name = getattr(value, "name", None)
    if isinstance(name, str) and hasattr(value, "value"):
        return name

    return str(value)


def probe_backend(source_ext: str, head: bytes) -> str:
    """Pick the metadata backend. Magic bytes win over the extension."""
    if head[:4] == EXR_MAGIC:
        return "exr"
    if any(head.startswith(magic) for magic in RADIANCE_MAGIC):
        return "radiance"
    if head[:4] in (DPX_MAGIC_BE, DPX_MAGIC_LE):
        return "dpx"
    if head[:4] == PSD_MAGIC:
        return "psd"
    if source_ext in EXR_EXTENSIONS:
        return "exr"
    if source_ext in RADIANCE_EXTENSIONS:
        return "radiance"
    if source_ext in DPX_EXTENSIONS:
        return "dpx"
    if source_ext in PSD_EXTENSIONS:
        return "psd"
    if source_ext in PILLOW_ONLY_EXTENSIONS:
        return "pillow"
    return "vips"


# ---------------------------------------------------------------------------
# EXR
# ---------------------------------------------------------------------------


def _load_openexr() -> Any:
    import OpenEXR  # noqa: PLC0415

    return OpenEXR


def _window_box(window: Any) -> tuple[int, int, int, int]:
    lo, hi = window
    return int(lo[0]), int(lo[1]), int(hi[0]), int(hi[1])


def _window_dict(window: Any) -> dict[str, int]:
    x0, y0, x1, y1 = _window_box(window)
    return {"x": x0, "y": y0, "width": x1 - x0 + 1, "height": y1 - y0 + 1}


def _channel_specs(header: dict[str, Any]) -> list[dict[str, Any]]:
    """Describe each channel. ``header['channels']`` is a list of Channel objects."""
    specs: list[dict[str, Any]] = []
    for channel in header.get("channels") or []:
        entry: dict[str, Any] = {"name": str(getattr(channel, "name", channel))}
        pixel_type = getattr(channel, "type", None)
        if callable(pixel_type):
            try:
                entry["pixel_type"] = jsonable(pixel_type())
            except Exception:  # noqa: BLE001
                pass
        for attr in ("xSampling", "ySampling"):
            if hasattr(channel, attr):
                entry[attr] = jsonable(getattr(channel, attr))
        specs.append(entry)
    return specs


def _is_deep(part: Any, openexr: Any) -> bool:
    storage = part.type()
    deep_types = {
        getattr(openexr, "deepscanline", object()),
        getattr(openexr, "deeptile", object()),
    }
    return storage in deep_types or "deep" in str(storage).lower()


# EXR header attributes that are structural (already surfaced explicitly) rather
# than descriptive; everything else is treated as author/production metadata.
_EXR_STRUCTURAL_KEYS = frozenset(
    {
        "channels",
        "compression",
        "dataWindow",
        "displayWindow",
        "lineOrder",
        "pixelAspectRatio",
        "screenWindowCenter",
        "screenWindowWidth",
        "type",
        "tiles",
        "name",
        "chunkCount",
        "version",
    }
)


def exr_metadata(path: str) -> dict[str, Any]:
    """Read EXR headers only and build ``{technical, descriptive}``.

    Multi-part and deep files are described in full (every part's name, storage,
    size and channel list) because for a render that inventory *is* the useful
    metadata — which AOVs exist matters more than any single dimension.
    """
    openexr = _load_openexr()
    parts_info: list[dict[str, Any]] = []
    descriptive_attrs: dict[str, Any] = {}

    with openexr.File(path, header_only=True) as exr_file:
        parts = list(exr_file.parts)
        if not parts:
            raise ValueError("EXR contains no parts")

        for part in parts:
            header = dict(part.header)
            entry: dict[str, Any] = {
                "name": part.name() or "",
                "storage": jsonable(part.type()),
                "deep": _is_deep(part, openexr),
                "channels": _channel_specs(header),
            }
            if "dataWindow" in header:
                entry["data_window"] = _window_dict(header["dataWindow"])
            if "displayWindow" in header:
                entry["display_window"] = _window_dict(header["displayWindow"])
            if "compression" in header:
                entry["compression"] = jsonable(header["compression"])
            parts_info.append(entry)

            for key, value in header.items():
                if key not in _EXR_STRUCTURAL_KEYS:
                    descriptive_attrs.setdefault(key, jsonable(value))

        first = dict(parts[0].header)

    # The display window is the authoritative frame size; the data window may be
    # larger (overscan) or smaller (a partial render region).
    display = parts_info[0].get("display_window") or parts_info[0].get("data_window") or {}
    channels = parts_info[0]["channels"]
    # Per-channel pixel type is NOT available from a header-only read: the
    # binding's Channel.type() infers it from the (unread) pixel array and raises.
    # Reading pixels just to learn "half vs float" would defeat the point of a
    # header probe, so the key is simply omitted when undeterminable.
    pixel_types = sorted({c["pixel_type"] for c in channels if "pixel_type" in c})

    technical: dict[str, Any] = {
        "mediaType": "image",
        "format": "exr",
        "width": display.get("width"),
        "height": display.get("height"),
        "bands": len(channels),
        "channel_names": [c["name"] for c in channels],
        "pixel_types": pixel_types or None,
        "part_count": len(parts_info),
        "multipart": len(parts_info) > 1,
        "deep": any(p["deep"] for p in parts_info),
        "parts": parts_info,
        "has_alpha": any(c["name"].rsplit(".", 1)[-1] == "A" for c in channels),
    }
    if "compression" in first:
        technical["compression"] = jsonable(first["compression"])
    if "pixelAspectRatio" in first:
        technical["pixel_aspect_ratio"] = jsonable(first["pixelAspectRatio"])
    if "lineOrder" in first:
        technical["line_order"] = jsonable(first["lineOrder"])
    data_window = parts_info[0].get("data_window")
    if data_window and data_window != display:
        technical["data_window"] = data_window
        technical["display_window"] = display
        technical["overscan"] = True

    technical = {k: v for k, v in technical.items() if v is not None}
    return {
        "technical": technical,
        "descriptive": {"exr_attributes": descriptive_attrs},
    }


# ---------------------------------------------------------------------------
# Radiance HDR
# ---------------------------------------------------------------------------


def radiance_metadata(data: bytes) -> dict[str, Any]:
    """Parse a Radiance HDR header (variables + resolution line)."""
    if not any(data.startswith(magic) for magic in RADIANCE_MAGIC):
        raise ValueError("Not a Radiance HDR file (bad magic)")

    end = data.find(b"\n\n", 0, _MAX_RADIANCE_HEADER)
    offset_after = end + 2
    if end == -1:
        end = data.find(b"\r\n\r\n", 0, _MAX_RADIANCE_HEADER)
        if end == -1:
            raise ValueError("Radiance header has no terminating blank line")
        offset_after = end + 4

    variables: dict[str, str] = {}
    for raw_line in data[:end].split(b"\n"):
        line = raw_line.strip().decode("latin-1")
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, _, value = line.partition("=")
            variables[key.strip().upper()] = value.strip()

    newline = data.find(b"\n", offset_after)
    width = height = None
    if newline != -1:
        tokens = data[offset_after:newline].strip().decode("latin-1").split()
        if len(tokens) == 4:
            axis_1, size_1, axis_2, size_2 = tokens
            try:
                if axis_1.endswith("Y"):
                    height, width = int(size_1), int(size_2)
                else:
                    width, height = int(size_1), int(size_2)
            except ValueError:
                width = height = None

    technical: dict[str, Any] = {
        "mediaType": "image",
        "format": "hdr",
        "width": width,
        "height": height,
        "bands": 3,
        "encoding": "rgbe",
        # RGBE is a shared-exponent float encoding: scene-linear, unbounded.
        "scene_linear": True,
        "has_alpha": False,
    }
    if "FORMAT" in variables:
        technical["radiance_format"] = variables["FORMAT"]
    if "EXPOSURE" in variables:
        technical["exposure"] = variables["EXPOSURE"]
    if "GAMMA" in variables:
        technical["gamma"] = variables["GAMMA"]
    technical = {k: v for k, v in technical.items() if v is not None}

    descriptive = {"radiance_variables": {k: v for k, v in variables.items() if k != "FORMAT"}}
    return {"technical": technical, "descriptive": descriptive}


# ---------------------------------------------------------------------------
# DPX
# ---------------------------------------------------------------------------


def _clean_ascii(raw: bytes) -> str | None:
    """Decode a fixed-width DPX ASCII field, dropping the 'unset' fills."""
    text = raw.split(b"\0", 1)[0].decode("latin-1", "replace").strip()
    if not text or set(text) <= {"\xff"} or text.lower() in {"undefined", "unset"}:
        return None
    return text


def dpx_metadata(data: bytes) -> dict[str, Any]:
    """Parse a DPX file information + image information header."""
    if len(data) < _DPX_ELEMENT_OFFSET + 72:
        raise ValueError("File too small to be a DPX")
    magic = data[:4]
    if magic == DPX_MAGIC_BE:
        prefix = ">"
    elif magic == DPX_MAGIC_LE:
        prefix = "<"
    else:
        raise ValueError("Not a DPX file (bad magic)")

    def u16(offset: int) -> int:
        return int(struct.unpack_from(f"{prefix}H", data, offset)[0])

    def u32(offset: int) -> int:
        return int(struct.unpack_from(f"{prefix}I", data, offset)[0])

    element_count = u16(_DPX_GENERIC_IMAGE_OFFSET + 2)
    width = u32(_DPX_GENERIC_IMAGE_OFFSET + 4)
    height = u32(_DPX_GENERIC_IMAGE_OFFSET + 8)
    orientation = u16(_DPX_GENERIC_IMAGE_OFFSET)

    descriptor = data[_DPX_ELEMENT_OFFSET + 20]
    transfer = data[_DPX_ELEMENT_OFFSET + 21]
    colorimetric = data[_DPX_ELEMENT_OFFSET + 22]
    bit_size = data[_DPX_ELEMENT_OFFSET + 23]
    packing = u16(_DPX_ELEMENT_OFFSET + 24)
    encoding = u16(_DPX_ELEMENT_OFFSET + 26)

    descriptor_name = _DPX_DESCRIPTORS.get(descriptor, f"descriptor_{descriptor}")
    transfer_name = _DPX_TRANSFERS.get(transfer, f"transfer_{transfer}")

    technical: dict[str, Any] = {
        "mediaType": "image",
        "format": "dpx",
        "width": width or None,
        "height": height or None,
        "bit_depth": int(bit_size) or None,
        "components": descriptor_name,
        "transfer_characteristic": transfer_name,
        "colorimetric": int(colorimetric),
        "packing": int(packing),
        "compression": "rle" if encoding == 1 else "none",
        "element_count": int(element_count),
        "orientation": int(orientation),
        "big_endian": prefix == ">",
        "has_alpha": descriptor in (51, 52, 103),
        # Log-encoded DPX must be linearised before display; flagged so the proxy
        # node's choice is visible in the metadata.
        "log_encoded": transfer in (1, 3),
    }
    technical = {k: v for k, v in technical.items() if v is not None}

    descriptive: dict[str, Any] = {}
    for label, offset, length in (
        ("file_name", 36, 100),
        ("creation_date", 136, 24),
        ("creator", 160, 100),
        ("project", 260, 200),
        ("copyright", 460, 200),
    ):
        if len(data) >= offset + length:
            text = _clean_ascii(data[offset : offset + length])
            if text:
                descriptive[label] = text

    return {"technical": technical, "descriptive": {"dpx_header": descriptive}}


# ---------------------------------------------------------------------------
# Pillow
# ---------------------------------------------------------------------------


def _load_pillow() -> Any:
    from PIL import Image  # noqa: PLC0415

    try:
        import pillow_jxl  # noqa: F401, PLC0415
    except ImportError:  # pragma: no cover - plugin present in the image
        pass
    return Image


# ---------------------------------------------------------------------------
# Photoshop (PSD / PSB)
# ---------------------------------------------------------------------------


def _load_psd_tools() -> Any:
    import psd_tools  # noqa: PLC0415

    return psd_tools


def _enum_name(value: Any) -> str | None:
    """Readable name for a psd-tools IntEnum (``RGB``), not its number."""
    if value is None:
        return None
    name = getattr(value, "name", None)
    return str(name) if name else str(value)


def psd_metadata(data: bytes) -> dict[str, Any]:
    """Read Photoshop header metadata for PSD and PSB.

    psd-tools is used rather than Pillow because Pillow's PSD reader is version-1
    only and cannot open PSB. Only the header and layer inventory are read — no
    composite is rendered, so this stays cheap.
    """
    psd_tools = _load_psd_tools()
    import io  # noqa: PLC0415

    document = psd_tools.PSDImage.open(io.BytesIO(data))
    version = int(getattr(document, "version", 0) or 0)
    layer_names = []
    try:
        layer_names = [str(layer.name) for layer in document]
    except Exception:  # noqa: BLE001 — layer inventory is best-effort
        layer_names = []

    has_preview = False
    probe = getattr(document, "has_preview", None)
    if callable(probe):
        try:
            has_preview = bool(probe())
        except Exception:  # noqa: BLE001
            has_preview = False

    technical: dict[str, Any] = {
        "mediaType": "image",
        "format": "psb" if version == 2 else "psd",
        "width": int(document.width),
        "height": int(document.height),
        "bands": int(document.channels),
        "bit_depth": int(document.depth),
        # ColorMode is an IntEnum; str() gives the NUMBER on Python 3.11+, so take
        # the name ("RGB", "Grayscale", "CMYK") which is the useful value.
        "color_mode": _enum_name(getattr(document, "color_mode", None)),
        "psd_version": version,
        # "Maximize compatibility" writes a flattened composite; without it the
        # proxy node has to re-render the layer stack instead.
        "has_embedded_composite": has_preview,
        "layer_count": len(document),
        "loader": "psd-tools",
    }
    technical = {k: v for k, v in technical.items() if v is not None}

    descriptive: dict[str, Any] = {}
    if layer_names:
        descriptive["layer_names"] = layer_names
    return {"technical": technical, "descriptive": {"photoshop": descriptive}}


def pillow_metadata(data: bytes) -> dict[str, Any]:
    """Read dimensions/mode/EXIF via Pillow without decoding the full raster."""
    import io  # noqa: PLC0415

    Image = _load_pillow()
    with Image.open(io.BytesIO(data)) as image:
        width, height = image.size
        mode = image.mode
        image_format = image.format or ""
        # PSD reports n_frames == 0 when it carries no layer records, which would
        # surface as the nonsensical "n_pages: 0" for an image that plainly has one.
        frames = max(1, int(getattr(image, "n_frames", 1) or 1))
        bands = len(image.getbands())
        info_dpi = image.info.get("dpi")
        # Captured inside the context manager — image.info is gone after close().
        has_transparency_info = "transparency" in getattr(image, "info", {})

        exif_data: dict[str, Any] = {}
        try:
            raw_exif = image.getexif()
            if raw_exif:
                from PIL.ExifTags import TAGS  # noqa: PLC0415

                for tag_id, value in raw_exif.items():
                    exif_data[str(TAGS.get(tag_id, tag_id))] = jsonable(value)
        except Exception:  # noqa: BLE001 — EXIF is best-effort
            exif_data = {}

    technical: dict[str, Any] = {
        "mediaType": "image",
        "format": (image_format or "").lower() or None,
        "width": width,
        "height": height,
        "bands": bands,
        "mode": mode,
        "n_pages": frames,
        # Modes ending in "A" (RGBA/LA/PA) carry a real alpha band. Palette and
        # greyscale images instead declare a single transparent index/value in
        # info["transparency"] — the previous `"transparency" in mode` test looked
        # for that word inside "P"/"L", so it could never be true and every
        # transparent GIF/PNG-8 reported has_alpha: false.
        "has_alpha": mode.endswith("A") or has_transparency_info,
        "loader": "pillow",
    }
    if isinstance(info_dpi, (tuple, list)) and len(info_dpi) == 2:
        try:
            technical["xdpi"] = round(float(info_dpi[0]))
            technical["ydpi"] = round(float(info_dpi[1]))
        except (TypeError, ValueError):
            pass
    technical = {k: v for k, v in technical.items() if v is not None}

    return {"technical": technical, "descriptive": {"exif": exif_data}}
