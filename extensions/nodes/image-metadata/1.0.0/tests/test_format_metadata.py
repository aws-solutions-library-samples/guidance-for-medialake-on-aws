"""Header-probe tests for the formats libvips in this container cannot open."""

from __future__ import annotations

import io
import json
import struct

import numpy as np
import OpenEXR
import pytest
from PIL import Image

from format_metadata import (
    dpx_metadata,
    exr_metadata,
    jsonable,
    pillow_metadata,
    probe_backend,
    radiance_metadata,
)

EXR_MAGIC_BYTES = b"\x76\x2f\x31\x01" + b"\0" * 12
RADIANCE_HEAD = b"#?RADIANCE\n\0\0\0\0\0"
DPX_HEAD = b"SDPX" + b"\0" * 12

H, W = 5, 7


def const(value: float, dtype=np.float32, shape=(H, W)) -> np.ndarray:
    return np.full(shape, value, dtype=dtype)


class TestProbeBackend:
    @pytest.mark.parametrize(
        ("ext", "head", "expected"),
        [
            ("exr", EXR_MAGIC_BYTES, "exr"),
            ("exr", b"", "exr"),
            ("sxr", b"", "exr"),
            ("hdr", RADIANCE_HEAD, "radiance"),
            ("dpx", DPX_HEAD, "dpx"),
            ("jp2", b"", "pillow"),
            ("jxl", b"", "pillow"),
            ("bmp", b"", "pillow"),
            # Photoshop routes to psd-tools, not Pillow (Pillow cannot open PSB).
            ("psd", b"", "psd"),
            ("psb", b"", "psd"),
            ("jpg", b"", "vips"),
            ("png", b"", "vips"),
            ("tiff", b"", "vips"),
            ("", b"", "vips"),
        ],
    )
    def test_routing(self, ext, head, expected):
        assert probe_backend(ext, head) == expected

    def test_magic_beats_wrong_extension(self):
        assert probe_backend("jpg", EXR_MAGIC_BYTES) == "exr"
        assert probe_backend("png", DPX_HEAD) == "dpx"


class TestJsonable:
    def test_numpy_array_becomes_list(self):
        assert jsonable(np.array([1, 2, 3], dtype=np.int32)) == [1, 2, 3]

    def test_numpy_scalar_becomes_python(self):
        assert jsonable(np.float32(1.5)) == pytest.approx(1.5)

    def test_enum_becomes_name(self):
        assert jsonable(OpenEXR.ZIP_COMPRESSION) == "ZIP_COMPRESSION"

    def test_nested_structures(self):
        value = {"w": (np.array([0, 0], np.int32), np.array([3, 2], np.int32))}
        assert jsonable(value) == {"w": [[0, 0], [3, 2]]}

    def test_bytes_decoded(self):
        assert jsonable(b"hello") == "hello"

    def test_output_is_json_serialisable(self):
        value = {
            "arr": np.zeros((2, 2), np.float32),
            "enum": OpenEXR.NO_COMPRESSION,
            "nested": [np.int64(4), {"x": np.uint8(7)}],
        }
        json.dumps(jsonable(value))  # must not raise


class TestExrMetadata:
    def test_single_part(self, tmp_path):
        path = str(tmp_path / "a.exr")
        with OpenEXR.File({}, {"R": const(0.1), "G": const(0.1), "B": const(0.1)}) as f:
            f.write(path)
        meta = exr_metadata(path)
        tech = meta["technical"]
        assert tech["format"] == "exr"
        assert tech["width"] == W
        assert tech["height"] == H
        assert tech["multipart"] is False
        assert tech["deep"] is False
        assert tech["part_count"] == 1
        assert sorted(tech["channel_names"]) == ["B", "G", "R"]
        assert tech["has_alpha"] is False

    def test_alpha_detected(self, tmp_path):
        path = str(tmp_path / "rgba.exr")
        channels = {
            "R": const(0.1),
            "G": const(0.1),
            "B": const(0.1),
            "A": const(1.0),
        }
        with OpenEXR.File({}, channels) as f:
            f.write(path)
        assert exr_metadata(path)["technical"]["has_alpha"] is True

    def test_half_float_source_probes_cleanly(self):
        """Pixel type is not derivable header-only, but must not break the probe."""
        # (Channel.type() infers the type from the unread pixel array and raises,
        # so `pixel_types` is intentionally omitted rather than forcing a decode.)
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/half.exr"
            channels = {
                "R": const(1.0, np.float16),
                "G": const(1.0, np.float16),
                "B": const(1.0, np.float16),
            }
            with OpenEXR.File({}, channels) as f:
                f.write(path)
            tech = exr_metadata(path)["technical"]
        assert tech["bands"] == 3
        assert sorted(tech["channel_names"]) == ["B", "G", "R"]
        assert "pixel_types" not in tech

    def test_aov_layer_inventory(self, tmp_path):
        """For a render, which AOVs exist is the metadata that matters."""
        path = str(tmp_path / "aov.exr")
        channels = {
            "R": const(0.1),
            "G": const(0.1),
            "B": const(0.1),
            "diffuse.R": const(0.2),
            "diffuse.G": const(0.2),
            "diffuse.B": const(0.2),
            "Z": const(9.0),
        }
        with OpenEXR.File({}, channels) as f:
            f.write(path)
        names = exr_metadata(path)["technical"]["channel_names"]
        assert "diffuse.R" in names
        assert "Z" in names

    def test_multipart_inventory(self, tmp_path):
        path = str(tmp_path / "mp.exr")
        parts = [
            OpenEXR.Part(
                header={"name": "beauty"},
                channels={"R": const(0.1), "G": const(0.1), "B": const(0.1)},
            ),
            OpenEXR.Part(header={"name": "depth"}, channels={"Z": const(3.0)}),
        ]
        with OpenEXR.File(parts) as f:
            f.write(path)
        tech = exr_metadata(path)["technical"]
        assert tech["multipart"] is True
        assert tech["part_count"] == 2
        assert [p["name"] for p in tech["parts"]] == ["beauty", "depth"]

    def test_deep_flagged(self, tmp_path):
        path = str(tmp_path / "deep.exr")
        counts = np.array([[1, 1]])
        chans = {}
        for name, value in (("R", 0.4), ("G", 0.4), ("B", 0.4), ("A", 1.0), ("Z", 2.0)):
            arr = np.empty((1, 2), dtype=object)
            for x in range(2):
                arr[0, x] = np.array([value] * int(counts[0, x]), dtype=np.float32)
            chans[name] = arr
        part = OpenEXR.Part(
            header={
                "name": "deepPart",
                "type": OpenEXR.deepscanline,
                "compression": OpenEXR.ZIPS_COMPRESSION,
            },
            channels=chans,
        )
        with OpenEXR.File([part]) as f:
            f.write(path)
        tech = exr_metadata(path)["technical"]
        assert tech["deep"] is True
        assert tech["parts"][0]["deep"] is True

    def test_overscan_reported(self, tmp_path):
        path = str(tmp_path / "over.exr")
        header = {
            "dataWindow": (np.array([-2, -2], np.int32), np.array([11, 7], np.int32)),
            "displayWindow": (np.array([0, 0], np.int32), np.array([9, 5], np.int32)),
        }
        channels = {
            "R": const(0.5, shape=(10, 14)),
            "G": const(0.5, shape=(10, 14)),
            "B": const(0.5, shape=(10, 14)),
        }
        with OpenEXR.File(header, channels) as f:
            f.write(path)
        tech = exr_metadata(path)["technical"]
        assert tech["overscan"] is True
        # Display window is the authoritative frame size.
        assert tech["width"] == 10
        assert tech["height"] == 6
        assert tech["data_window"]["width"] == 14

    def test_custom_attributes_go_to_descriptive(self, tmp_path):
        path = str(tmp_path / "attrs.exr")
        header = {"owner": "Some Studio", "comments": "shot 010 v003"}
        with OpenEXR.File(header, {"R": const(0.1), "G": const(0.1), "B": const(0.1)}) as f:
            f.write(path)
        attrs = exr_metadata(path)["descriptive"]["exr_attributes"]
        assert attrs["owner"] == "Some Studio"
        assert attrs["comments"] == "shot 010 v003"
        # Structural attributes must not leak into descriptive metadata.
        assert "dataWindow" not in attrs
        assert "channels" not in attrs

    def test_result_is_json_serialisable(self, tmp_path):
        path = str(tmp_path / "json.exr")
        with OpenEXR.File({}, {"R": const(0.1), "G": const(0.1), "B": const(0.1)}) as f:
            f.write(path)
        json.dumps(jsonable(exr_metadata(path)))


def build_radiance(rows: int, cols: int, extra: str = "") -> bytes:
    header = "#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n"
    if extra:
        header += extra + "\n"
    header += f"\n-Y {rows} +X {cols}\n"
    return header.encode("latin-1") + bytes(rows * cols * 4)


class TestRadianceMetadata:
    def test_dimensions_and_flags(self):
        tech = radiance_metadata(build_radiance(12, 20))["technical"]
        assert tech["format"] == "hdr"
        assert tech["width"] == 20
        assert tech["height"] == 12
        assert tech["encoding"] == "rgbe"
        assert tech["scene_linear"] is True
        assert tech["bands"] == 3

    def test_exposure_and_gamma_captured(self):
        meta = radiance_metadata(build_radiance(2, 2, "EXPOSURE=2.5\nGAMMA=2.2"))
        assert meta["technical"]["exposure"] == "2.5"
        assert meta["technical"]["gamma"] == "2.2"
        assert "EXPOSURE" in meta["descriptive"]["radiance_variables"]

    def test_transposed_resolution(self):
        header = "#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n+X 8 -Y 4\n"
        tech = radiance_metadata(header.encode() + bytes(8 * 4 * 4))["technical"]
        assert tech["width"] == 8
        assert tech["height"] == 4

    def test_bad_magic_raises(self):
        with pytest.raises(ValueError, match="bad magic"):
            radiance_metadata(b"nope\n\n-Y 1 +X 1\n")

    def test_missing_blank_line_raises(self):
        with pytest.raises(ValueError, match="blank line"):
            radiance_metadata(b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n")


def build_dpx(
    width: int,
    height: int,
    *,
    descriptor: int = 50,
    bit_size: int = 10,
    transfer: int = 2,
    encoding: int = 0,
    big_endian: bool = True,
    creator: str = "",
    project: str = "",
) -> bytes:
    prefix = ">" if big_endian else "<"
    header = bytearray(b"\0" * 2048)
    header[0:4] = b"SDPX" if big_endian else b"XPDS"
    struct.pack_into(f"{prefix}I", header, 4, 2048)
    struct.pack_into(f"{prefix}H", header, 770, 1)
    struct.pack_into(f"{prefix}I", header, 772, width)
    struct.pack_into(f"{prefix}I", header, 776, height)
    header[780 + 20] = descriptor
    header[780 + 21] = transfer
    header[780 + 23] = bit_size
    struct.pack_into(f"{prefix}H", header, 780 + 26, encoding)
    if creator:
        header[160 : 160 + len(creator)] = creator.encode()
    if project:
        header[260 : 260 + len(project)] = project.encode()
    return bytes(header)


class TestDpxMetadata:
    def test_core_fields(self):
        tech = dpx_metadata(build_dpx(1920, 1080))["technical"]
        assert tech["format"] == "dpx"
        assert tech["width"] == 1920
        assert tech["height"] == 1080
        assert tech["bit_depth"] == 10
        assert tech["components"] == "rgb"
        assert tech["transfer_characteristic"] == "linear"
        assert tech["compression"] == "none"
        assert tech["big_endian"] is True

    def test_log_encoding_flagged(self):
        tech = dpx_metadata(build_dpx(2048, 1556, transfer=1))["technical"]
        assert tech["log_encoded"] is True
        assert tech["transfer_characteristic"] == "printing_density"

    def test_video_transfer_not_log(self):
        assert dpx_metadata(build_dpx(64, 64, transfer=6))["technical"]["log_encoded"] is False

    def test_alpha_descriptor(self):
        assert dpx_metadata(build_dpx(8, 8, descriptor=51))["technical"]["has_alpha"] is True
        assert dpx_metadata(build_dpx(8, 8, descriptor=50))["technical"]["has_alpha"] is False

    def test_rle_reported_as_compression(self):
        assert dpx_metadata(build_dpx(8, 8, encoding=1))["technical"]["compression"] == "rle"

    def test_little_endian(self):
        assert dpx_metadata(build_dpx(8, 8, big_endian=False))["technical"]["big_endian"] is False

    def test_descriptive_ascii_fields(self):
        meta = dpx_metadata(build_dpx(8, 8, creator="Nuke", project="Show 42"))
        header = meta["descriptive"]["dpx_header"]
        assert header["creator"] == "Nuke"
        assert header["project"] == "Show 42"

    def test_unset_ascii_fields_dropped(self):
        header = dpx_metadata(build_dpx(8, 8))["descriptive"]["dpx_header"]
        assert "creator" not in header

    def test_bad_magic_raises(self):
        with pytest.raises(ValueError, match="bad magic"):
            dpx_metadata(b"NOPE" + b"\0" * 3000)

    def test_too_small_raises(self):
        with pytest.raises(ValueError, match="too small"):
            dpx_metadata(b"SDPX")


class TestPillowMetadata:
    @staticmethod
    def _encode(fmt: str, mode: str = "RGB", size=(20, 12)) -> bytes:
        buffer = io.BytesIO()
        Image.new(mode, size, (10, 20, 30) if mode == "RGB" else 128).save(buffer, format=fmt)
        return buffer.getvalue()

    @pytest.mark.parametrize("fmt", ["BMP", "TGA", "PPM", "JPEG2000", "DDS", "SGI"])
    def test_formats_libvips_cannot_open(self, fmt):
        tech = pillow_metadata(self._encode(fmt))["technical"]
        assert tech["width"] == 20
        assert tech["height"] == 12
        assert tech["loader"] == "pillow"
        assert tech["mediaType"] == "image"

    def test_jpeg_xl(self):
        pytest.importorskip("pillow_jxl")
        tech = pillow_metadata(self._encode("JXL"))["technical"]
        assert tech["format"] == "jxl"

    def test_alpha_detected(self):
        buffer = io.BytesIO()
        Image.new("RGBA", (4, 4), (1, 2, 3, 4)).save(buffer, format="PNG")
        assert pillow_metadata(buffer.getvalue())["technical"]["has_alpha"] is True

    def test_palette_transparency_detected(self):
        # A palette image has no alpha BAND — transparency is a palette index
        # declared in image.info, which mode inspection alone cannot see.
        buffer = io.BytesIO()
        Image.new("P", (4, 4)).save(buffer, format="PNG", transparency=0)
        assert pillow_metadata(buffer.getvalue())["technical"]["has_alpha"] is True

    def test_opaque_palette_has_no_alpha(self):
        buffer = io.BytesIO()
        Image.new("P", (4, 4)).save(buffer, format="PNG")
        assert pillow_metadata(buffer.getvalue())["technical"].get("has_alpha", False) is False

    def test_multipage_count(self):
        pages = [Image.new("RGB", (4, 4), (255, 0, 0)), Image.new("RGB", (4, 4), (0, 255, 0))]
        buffer = io.BytesIO()
        pages[0].save(buffer, format="TIFF", save_all=True, append_images=pages[1:])
        assert pillow_metadata(buffer.getvalue())["technical"]["n_pages"] == 2

    def test_exif_extracted(self):
        buffer = io.BytesIO()
        image = Image.new("RGB", (8, 8))
        exif = image.getexif()
        exif[271] = "Canon"  # Make
        image.save(buffer, format="JPEG", exif=exif)
        descriptive = pillow_metadata(buffer.getvalue())["descriptive"]
        assert descriptive["exif"].get("Make") == "Canon"

    def test_garbage_raises(self):
        with pytest.raises(Exception):
            pillow_metadata(b"not an image")

    def test_result_is_json_serialisable(self):
        json.dumps(jsonable(pillow_metadata(self._encode("BMP"))))


def build_photoshop(
    version: int,
    *,
    width: int = 8,
    height: int = 5,
    channels: int = 3,
    depth: int = 8,
    colour_mode: int = 3,
) -> bytes:
    """Minimal layerless Photoshop file. version 1 == PSD, 2 == PSB.

    PSB widens the layer-and-mask information length field from 4 bytes to 8.
    """
    out = bytearray(b"8BPS")
    out += struct.pack(">H", version)
    out += b"\0" * 6
    out += struct.pack(">H", channels)
    out += struct.pack(">I", height)
    out += struct.pack(">I", width)
    out += struct.pack(">H", depth)
    out += struct.pack(">H", colour_mode)
    out += struct.pack(">I", 0)
    out += struct.pack(">I", 0)
    out += struct.pack(">Q" if version == 2 else ">I", 0)
    out += struct.pack(">H", 0)
    for value in (210, 120, 50)[:channels]:
        if depth == 8:
            out += bytes([value]) * (width * height)
        else:
            out += struct.pack(">H", value * 257) * (width * height)
    return bytes(out)


class TestPsdMetadata:
    @pytest.mark.parametrize(("label", "version", "fmt"), [("PSD", 1, "psd"), ("PSB", 2, "psb")])
    def test_both_variants(self, label, version, fmt):
        from format_metadata import psd_metadata

        tech = psd_metadata(build_photoshop(version, width=14, height=9))["technical"]
        assert tech["mediaType"] == "image"
        assert tech["format"] == fmt, label
        assert tech["width"] == 14
        assert tech["height"] == 9
        assert tech["bands"] == 3
        assert tech["bit_depth"] == 8
        assert tech["loader"] == "psd-tools"

    def test_colour_mode_is_a_name_not_a_number(self):
        """ColorMode is an IntEnum; str() gives '3' on Python 3.11+."""
        from format_metadata import psd_metadata

        assert psd_metadata(build_photoshop(1))["technical"]["color_mode"] == "RGB"

    def test_embedded_composite_flagged(self):
        from format_metadata import psd_metadata

        tech = psd_metadata(build_photoshop(1))["technical"]
        assert tech["has_embedded_composite"] is True
        assert tech["layer_count"] == 0

    def test_16_bit_depth_reported(self):
        from format_metadata import psd_metadata

        assert psd_metadata(build_photoshop(2, depth=16))["technical"]["bit_depth"] == 16

    def test_result_is_json_serialisable(self):
        from format_metadata import psd_metadata

        json.dumps(jsonable(psd_metadata(build_photoshop(2))))

    def test_routing_prefers_psd_backend(self):
        assert probe_backend("psd", b"") == "psd"
        assert probe_backend("psb", b"") == "psd"
        # 8BPS magic wins over a wrong extension.
        assert probe_backend("png", b"8BPS\x00\x02") == "psd"

    def test_psd_not_claimed_by_the_pillow_only_list(self):
        """Pillow cannot open PSB, so these must route to psd-tools instead."""
        from format_metadata import PILLOW_ONLY_EXTENSIONS

        assert "psd" not in PILLOW_ONLY_EXTENSIONS
        assert "psb" not in PILLOW_ONLY_EXTENSIONS
