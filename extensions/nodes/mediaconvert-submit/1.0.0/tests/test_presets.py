"""Seed-time validation tests for the shipped system presets.

``web-proxy-720p-h264``, ``archive-4k-hevc``, ``abr-ladder`` (3 rungs:
1080p/720p/480p), ``proxy-plus-frames`` and the rest seed as system presets
bound to this node's major line, each validating against the schema at seed.
``proxy-plus-frames`` and ``proxy-frames-audio-stem`` encode their viewing
proxy as H.264 (8000 kbps cap) so it plays in every browser on every OS.
Preset ``#VERSION#`` records are keyed by (node_id, preset_id, semver) and are
immutable, so a changed config MUST ship a new preset version or the catalog
seeder fails closed on the content mismatch.

Default-pipeline split: the Default Video Pipeline runs TWO MediaConvert
jobs, because ``input.pad_video`` cannot share a job with
a ``frame_sequence`` output. ``proxy-1080p-padded`` and
``frames-1fps-with-carrier`` are those two jobs as presets (the pipeline
binds to them as provenance); ``proxy-plus-frames`` — the single-job shape
the pipeline moved away from — ships ``deprecated: true`` rather than
being deleted, so pipelines carrying it as provenance still resolve. The
body-level parity of the two new presets with the shipped pipeline is
asserted where both files are reachable, in
``backend/tests/templates/test_shipped_bodies_bind_to_shipped_presets.py``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from config_model import MediaConvertSubmitConfigV2  # noqa: E402
from migration import migrate_config_v1_to_v2  # noqa: E402

PRESETS_DIR = Path(__file__).parent.parent / "presets"

EXPECTED_PRESET_IDS = {
    "web-proxy-720p-h264",
    "archive-4k-hevc",
    "abr-ladder",
    "proxy-plus-frames",
    "proxy-frames-audio-stem",
    "proxy-1080p-padded",
    "frames-1fps-with-carrier",
    # Social reframing presets (reframe block, no ladder outputs).
    "social-vertical-9x16",
    "social-pack-9x16-1x1-16x9",
    "social-letterbox-9x16",
}

#: Retired from the picker/library but never deleted (provenance must resolve).
EXPECTED_DEPRECATED = {"proxy-plus-frames"}

#: Every preset binds to the node's current major line. A preset that needs a later
#: minor (an output kind or behaviour added after x.0.0) overrides it here.
EXPECTED_VERSION_RANGES: dict[str, str] = {}
DEFAULT_VERSION_RANGE = ">=1.0.0 <2.0.0"

#: Preset SemVer (the preset's own ``version`` field, distinct from the node version).
#: A preset whose configuration changes must ship under a new version, because
#: ``#VERSION#`` records are immutable; one that has done so is listed here.
EXPECTED_PRESET_VERSIONS: dict[str, str] = {}
DEFAULT_PRESET_VERSION = "1.0.0"


def _load_presets() -> dict[str, dict]:
    presets = {}
    for path in sorted(PRESETS_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        presets[data["preset_id"]] = data
    return presets


@pytest.fixture(scope="module")
def presets() -> dict[str, dict]:
    return _load_presets()


class TestPresetManifests:
    def test_all_expected_presets_present(self, presets):
        assert set(presets.keys()) == EXPECTED_PRESET_IDS

    def test_filenames_match_preset_ids(self):
        for path in PRESETS_DIR.glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            assert path.stem == data["preset_id"]

    def test_required_metadata_fields(self, presets):
        # Seeder schema (preset_seeding.py): ``name`` + ``configuration``;
        # origin=system and node_id are supplied by the seeder itself, never
        # by the co-located preset JSON.
        for preset_id, preset in presets.items():
            assert preset["name"], preset_id
            assert preset["description"], preset_id
            expected_range = EXPECTED_VERSION_RANGES.get(preset_id, DEFAULT_VERSION_RANGE)
            assert preset["node_version_range"] == expected_range, preset_id
            assert isinstance(preset["configuration"], dict), preset_id

    def test_preset_versions_match_expected(self, presets):
        """Each preset carries the SemVer the catalog seeder will record.

        A changed preset config at an unchanged version would fail the
        catalog seeder (immutable ``#VERSION#`` records, fail-closed on
        content mismatch), so the version is load-bearing, not cosmetic.
        """
        for preset_id, preset in presets.items():
            expected = EXPECTED_PRESET_VERSIONS.get(preset_id, DEFAULT_PRESET_VERSION)
            # An absent ``version`` field defaults to 1.0.0 in the seeder's
            # PresetManifest model.
            actual = preset.get("version", DEFAULT_PRESET_VERSION)
            assert actual == expected, preset_id

    def test_every_preset_config_is_schema_valid(self, presets):
        """Each preset's configuration validates against the node's config schema."""
        for preset_id, preset in presets.items():
            try:
                MediaConvertSubmitConfigV2(**preset["configuration"])
            except Exception as exc:  # pragma: no cover - assertion detail
                pytest.fail(f"Preset {preset_id} configuration is invalid: {exc}")

    def test_only_the_retired_presets_are_deprecated(self, presets):
        """Deprecation is a deliberate, enumerated choice — not a flag that
        drifts on or off. Retired presets stay in the tree so pipelines carrying
        them as provenance keep resolving (see the module docstring)."""
        deprecated = {pid for pid, p in presets.items() if p.get("deprecated", False)}
        assert deprecated == EXPECTED_DEPRECATED

    def test_a_retired_preset_says_so_and_names_its_replacement(self, presets):
        retired = presets["proxy-plus-frames"]
        assert retired["description"].startswith("Retired")
        assert "proxy-1080p-padded" in retired["description"]
        assert "frames-1fps-with-carrier" in retired["description"]


class TestPresetShapes:
    def test_padded_proxy_is_single_1080p_h264_with_padding(self, presets):
        config = MediaConvertSubmitConfigV2(**presets["proxy-1080p-padded"]["configuration"])
        assert config.input.pad_video is True
        assert len(config.outputs) == 1
        out = config.outputs[0]
        assert out.kind == "proxy_video"
        assert out.codec == "H264"
        assert out.max_height == 1080
        assert out.max_bitrate_kbps == 8000

    def test_frames_preset_carries_a_carrier_and_no_padding(self, presets):
        """A frame-capture-only job is rejected by MediaConvert, hence the
        throwaway carrier; and padding cannot coexist with frame captures,
        hence `pad_video: false`. Both are the reason this is a separate
        preset (and a separate job) from the padded proxy."""
        config = MediaConvertSubmitConfigV2(**presets["frames-1fps-with-carrier"]["configuration"])
        assert config.input.pad_video is False
        kinds = [o.kind for o in config.outputs]
        assert kinds == ["proxy_video", "frame_sequence"]
        carrier, frames = config.outputs
        assert carrier.max_height == 240
        assert carrier.name_modifier == "_carrier"
        assert frames.format == "JPEG"
        assert frames.interval_seconds == 1
        assert frames.width == 320

    def test_the_two_default_pipeline_presets_do_not_overlap(self, presets):
        """Padding lives ONLY on the proxy job and frame captures ONLY on the
        frames job. If either preset grew the other's output the pair would
        stop being two valid MediaConvert jobs."""
        proxy = MediaConvertSubmitConfigV2(**presets["proxy-1080p-padded"]["configuration"])
        frames = MediaConvertSubmitConfigV2(**presets["frames-1fps-with-carrier"]["configuration"])
        assert not any(o.kind == "frame_sequence" for o in proxy.outputs)
        assert not (
            frames.input.pad_video and any(o.kind == "frame_sequence" for o in frames.outputs)
        )

    def test_web_proxy_is_single_720p_h264(self, presets):
        config = MediaConvertSubmitConfigV2(**presets["web-proxy-720p-h264"]["configuration"])
        assert len(config.outputs) == 1
        out = config.outputs[0]
        assert out.kind == "proxy_video"
        assert out.codec == "H264"
        assert out.max_height == 720
        assert out.max_bitrate_kbps == 2500

    def test_archive_is_single_2160p_hevc(self, presets):
        config = MediaConvertSubmitConfigV2(**presets["archive-4k-hevc"]["configuration"])
        assert len(config.outputs) == 1
        out = config.outputs[0]
        assert out.kind == "proxy_video"
        assert out.codec == "H265"
        assert out.max_height == 2160
        assert out.max_bitrate_kbps == 20000

    def test_abr_ladder_has_three_h264_rungs(self, presets):
        config = MediaConvertSubmitConfigV2(**presets["abr-ladder"]["configuration"])
        assert len(config.outputs) == 3
        heights = [o.max_height for o in config.outputs]
        assert heights == [1080, 720, 480]
        assert all(o.kind == "proxy_video" for o in config.outputs)
        assert all(o.codec == "H264" for o in config.outputs)

    def test_proxy_plus_frames_shape(self, presets):
        config = MediaConvertSubmitConfigV2(**presets["proxy-plus-frames"]["configuration"])
        assert len(config.outputs) == 2
        assert config.outputs[0].kind == "proxy_video"
        assert config.outputs[1].kind == "frame_sequence"

    def test_proxy_plus_frames_is_universal_h264_proxy(self, presets):
        """The viewing proxy is H.264 (universal playback), not H.265.

        An H.265 proxy does not play in Firefox anywhere,
        or in Chrome/Edge on Windows machines without a hardware HEVC
        decode path. The bitrate cap rises to 8000 kbps because H.264
        needs more bits than HEVC for equal quality.
        """
        config = MediaConvertSubmitConfigV2(**presets["proxy-plus-frames"]["configuration"])
        proxy = config.outputs[0]
        assert proxy.codec == "H264"
        assert proxy.max_bitrate_kbps == 8000

    def test_proxy_plus_frames_diverges_from_1x_only_on_codec_and_bitrate(self, presets):
        """Parity: the preset reproduces the migrated 1.x job
        EXCEPT the deliberate codec (H265→H264) and bitrate (5000→8000)
        switch.

        The 1.x migration default is intentionally left at H.265 (a
        migration must not silently re-encode existing pipelines — see
        migration.py), so codec and max_bitrate_kbps are expected to
        differ. Every other proxy field, and the entire frame_sequence
        output, must still match — this guards against an unrelated drift
        sneaking in under cover of the codec change.
        """
        preset_config = MediaConvertSubmitConfigV2(**presets["proxy-plus-frames"]["configuration"])
        migrated = MediaConvertSubmitConfigV2(**migrate_config_v1_to_v2({}))

        preset_proxy = preset_config.outputs[0]
        migrated_proxy = migrated.outputs[0]

        # The deliberate divergence.
        assert preset_proxy.codec == "H264"
        assert migrated_proxy.codec == "H265"
        assert preset_proxy.max_bitrate_kbps == 8000
        assert migrated_proxy.max_bitrate_kbps == 5000

        # Everything else about the proxy still matches the 1.x default.
        for field in (
            "kind",
            "rate_control",
            "quality_level",
            "max_height",
            "container",
            "audio_codec",
            "audio_bitrate_kbps",
            "audio_channels",
            "audio_sample_rate",
        ):
            assert getattr(preset_proxy, field) == getattr(migrated_proxy, field), field

        # The frame sequence is unchanged from the 1.x default.
        preset_frames = preset_config.outputs[1]
        migrated_frames = migrated.outputs[1]
        for field in (
            "kind",
            "format",
            "interval_seconds",
            "width",
            "name_modifier",
        ):
            assert getattr(preset_frames, field) == getattr(migrated_frames, field), field

        assert preset_config.acceleration_mode == migrated.acceleration_mode
        assert preset_config.dry_run == migrated.dry_run
