"""Upload validation tests, focused on formats browsers cannot type.

A browser reports ``File.type === ''`` for EXR, DPX, Radiance HDR, TGA and camera
RAW. Before extension resolution those uploads were rejected outright even though
the image pipeline can process them, so these tests pin that behaviour down.
"""

from __future__ import annotations

import pytest

from uploads.utils.validation import (
    ValidationError,
    resolve_content_type,
    validate_asset_upload,
)

ONE_MB = 1024 * 1024


class TestResolveContentType:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("plate.exr", "image/x-exr"),
            ("stereo.sxr", "image/x-exr"),
            ("scan.dpx", "image/x-dpx"),
            ("probe.hdr", "image/vnd.radiance"),
            ("probe.rgbe", "image/vnd.radiance"),
            ("art.tga", "image/x-tga"),
            ("frame.jp2", "image/jp2"),
            ("photo.jxl", "image/jxl"),
            ("shot.cr3", "image/x-canon-cr3"),
            ("shot.nef", "image/x-nikon-nef"),
            ("shot.rwl", "image/x-leica-rwl"),
            ("depth.pfm", "image/x-portable-floatmap"),
            ("poster.psd", "image/vnd.adobe.photoshop"),
        ],
    )
    def test_empty_type_resolved_from_extension(self, name, expected):
        assert resolve_content_type(name, "") == expected

    def test_psb_resolved(self):
        """Photoshop Big is decodable via psd-tools, so it is accepted."""
        assert resolve_content_type("huge.psb", "") == "image/vnd.adobe.photoshop"

    @pytest.mark.parametrize("generic", ["", "application/octet-stream", "binary/octet-stream"])
    def test_all_generic_types_are_resolved(self, generic):
        assert resolve_content_type("plate.exr", generic) == "image/x-exr"

    def test_case_insensitive_extension(self):
        assert resolve_content_type("PLATE.EXR", "") == "image/x-exr"

    def test_specific_client_type_is_never_overridden(self):
        """The client knows best when it actually reports something."""
        assert resolve_content_type("plate.exr", "image/tiff") == "image/tiff"
        assert resolve_content_type("photo.jpg", "image/jpeg") == "image/jpeg"

    def test_type_is_lowercased(self):
        assert resolve_content_type("photo.jpg", "IMAGE/JPEG") == "image/jpeg"

    def test_unknown_extension_left_alone(self):
        assert resolve_content_type("mystery.zzz", "") == ""
        assert (
            resolve_content_type("mystery.zzz", "application/octet-stream")
            == "application/octet-stream"
        )

    def test_ambiguous_extensions_are_not_resolved(self):
        """Deliberately unclaimed: these collide with non-image uses."""
        for name in ("dump.raw", "old.pic", "scan.cin", "data.rgb", "mask.bw"):
            assert resolve_content_type(name, "") == "", name

    def test_no_extension(self):
        assert resolve_content_type("noextension", "") == ""

    def test_missing_name_tolerated(self):
        assert resolve_content_type(None, "") == ""


class TestValidateAssetUpload:
    @pytest.mark.parametrize(
        "name",
        [
            "plate.exr",
            "scan.dpx",
            "probe.hdr",
            "art.tga",
            "frame.jp2",
            "photo.jxl",
            "shot.cr3",
            "shot.arw",
            "icon.ico",
            "depth.pfm",
        ],
    )
    def test_browser_untyped_media_is_accepted(self, name):
        """Regression guard: these used to be rejected with an empty MIME type."""
        validate_asset_upload(name, "application/octet-stream", ONE_MB)

    def test_ordinary_types_still_accepted(self):
        validate_asset_upload("photo.jpg", "image/jpeg", ONE_MB)
        validate_asset_upload("clip.mp4", "video/mp4", ONE_MB)
        validate_asset_upload("track.wav", "audio/wav", ONE_MB)

    def test_non_media_still_rejected(self):
        with pytest.raises(ValidationError) as exc:
            validate_asset_upload("notes.pdf", "application/pdf", ONE_MB)
        assert exc.value.code == "INVALID_FILE_TYPE"

    def test_unknown_binary_still_rejected(self):
        """Extension resolution must not become a blanket octet-stream allow."""
        with pytest.raises(ValidationError) as exc:
            validate_asset_upload("mystery.zzz", "application/octet-stream", ONE_MB)
        assert exc.value.code == "INVALID_FILE_TYPE"

    def test_ambiguous_extension_still_rejected(self):
        with pytest.raises(ValidationError):
            validate_asset_upload("dump.raw", "application/octet-stream", ONE_MB)

    def test_missing_type_rejected(self):
        with pytest.raises(ValidationError) as exc:
            validate_asset_upload("plate.exr", "", ONE_MB)
        assert exc.value.code == "INVALID_FILE_TYPE"

    def test_missing_name_rejected(self):
        with pytest.raises(ValidationError) as exc:
            validate_asset_upload("", "image/jpeg", ONE_MB)
        assert exc.value.code == "INVALID_FILE_NAME"

    def test_oversize_rejected(self):
        # Derive from the configured ceiling rather than hardcoding a byte count, so
        # this test keeps testing the boundary if MAX_ASSET_SIZE changes.
        from uploads.config import MAX_ASSET_SIZE

        with pytest.raises(ValidationError) as exc:
            validate_asset_upload("plate.exr", "image/x-exr", MAX_ASSET_SIZE + 1)
        assert exc.value.code == "INVALID_FILE_SIZE"

    def test_empty_file_rejected(self):
        with pytest.raises(ValidationError) as exc:
            validate_asset_upload("plate.exr", "image/x-exr", 0)
        assert exc.value.code == "INVALID_FILE_SIZE"

    def test_long_name_rejected(self):
        with pytest.raises(ValidationError) as exc:
            validate_asset_upload("a" * 256 + ".exr", "image/x-exr", ONE_MB)
        assert exc.value.code == "INVALID_FILE_NAME"


class TestParityWithConnectorClassifier:
    """The upload map and the connector's EXTENSION_MAP must agree.

    Otherwise the same file classifies differently depending on whether it was
    uploaded through the UI or discovered in a bucket.
    """

    def test_upload_map_matches_connector_extension_map(self):
        import re
        from pathlib import Path

        from config import EXTENSION_CONTENT_TYPES

        classifier_src = (
            Path(__file__).resolve().parents[3] / "extensions/connectors/s3/1.0.0/src/classifier.py"
        ).read_text()
        connector_map = dict(
            re.findall(r'"\.([a-z0-9]+)":\s*\("image",\s*"([^"]+)"\)', classifier_src)
        )
        assert connector_map, "failed to parse the connector EXTENSION_MAP"

        mismatched = {
            extension: (mime, connector_map[extension])
            for extension, mime in EXTENSION_CONTENT_TYPES.items()
            if extension in connector_map and connector_map[extension] != mime
        }
        assert not mismatched, f"upload/connector MIME disagreement: {mismatched}"
