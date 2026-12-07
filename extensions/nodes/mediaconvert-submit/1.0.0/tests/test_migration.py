"""Unit + property tests for the 1.x → 2.0.0 migration transform.

Acceptance: applied to any 1.x flat configuration the
transform maps deterministically — flat video fields → ``outputs[0]``
(``proxy_video``); ``frame_sequence_enabled: true`` appends a
``frame_sequence`` output; ``source_mode``/``asset_rendition`` →
``input``; ``acceleration_mode``/``dry_run`` carried — and is
property-tested across the 1.x field domain so every valid 1.x config
yields a schema-valid 2.0.0 config.

The 2.0.0 ``MediaConvertSubmitConfigV2`` Pydantic model mirrors the
manifest ``config_schema`` exactly, so "validates against the model" is
the schema-validity oracle here (no jsonschema dependency needed).
"""

from __future__ import annotations

import itertools
import os
import random
import sys

import pytest

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from config_model import MediaConvertSubmitConfigV2  # noqa: E402
from migration import migrate_config_v1_to_v2  # noqa: E402

# ---------------------------------------------------------------------------
# The full 1.x field domain (mirrors 1.0.0 config_model.py bounds)
# ---------------------------------------------------------------------------

_V1_DOMAIN: dict[str, list] = {
    "source_mode": ["upstream", "asset_service"],
    "asset_rendition": ["original", "mezzanine", "editing_proxy"],
    "video_codec": ["H265", "H264"],
    "quality_mode": ["QVBR", "VBR", "CBR"],
    "qvbr_quality_level": [1, 5, 7, 10],
    "max_resolution_height": [240, 720, 1080, 2160, 4320],
    "max_bitrate_kbps": [500, 2500, 5000, 50000],
    "frame_sequence_enabled": [True, False],
    "frame_interval_seconds": [1, 10, 60],
    "frame_format": ["JPEG", "PNG"],
    "frame_width": [64, 320, 1920],
    "audio_codec": ["AAC", "MP3", "OPUS"],
    "audio_channels": [1, 2, 6, 8],
    "audio_bitrate_kbps": [32, 128, 320],
    "audio_sample_rate": [22050, 48000, 96000],
    "acceleration_mode": ["DISABLED", "ENABLED", "PREFERRED"],
    "dry_run": [True, False],
}


def _random_v1_config(rng: random.Random) -> dict:
    """Draw a random valid 1.x config, omitting a random subset of fields."""
    config = {}
    for field, values in _V1_DOMAIN.items():
        # ~30% of the time omit the field (1.x fields all have defaults).
        if rng.random() < 0.3:
            continue
        config[field] = rng.choice(values)
    return config


# ---------------------------------------------------------------------------
# Representative 1.x configs (unit cases)
# ---------------------------------------------------------------------------


class TestRepresentativeConfigs:
    """Deterministic mapping on representative 1.x configurations."""

    def test_default_video_pipeline_config(self):
        """The default video pipeline's 1.x config maps to proxy + frames."""
        v1 = {
            "source_mode": "upstream",
            "asset_rendition": "original",
            "video_codec": "H265",
            "quality_mode": "QVBR",
            "qvbr_quality_level": 7,
            "max_resolution_height": 1080,
            "max_bitrate_kbps": 5000,
            "frame_sequence_enabled": True,
            "frame_interval_seconds": 1,
            "frame_format": "JPEG",
            "frame_width": 320,
            "acceleration_mode": "PREFERRED",
            "dry_run": False,
        }

        v2 = migrate_config_v1_to_v2(v1)

        assert v2["input"] == {
            "source_mode": "upstream",
            "asset_rendition": "original",
        }
        assert len(v2["outputs"]) == 2

        proxy = v2["outputs"][0]
        assert proxy["kind"] == "proxy_video"
        assert proxy["codec"] == "H265"
        assert proxy["rate_control"] == "QVBR"
        assert proxy["quality_level"] == 7
        assert proxy["max_height"] == 1080
        assert proxy["max_bitrate_kbps"] == 5000
        assert proxy["container"] == "MP4"

        frames = v2["outputs"][1]
        assert frames["kind"] == "frame_sequence"
        assert frames["format"] == "JPEG"
        assert frames["interval_seconds"] == 1
        assert frames["width"] == 320
        # 1.x used a fixed "frame_" NameModifier — preserved for parity.
        assert frames["name_modifier"] == "frame_"

        assert v2["acceleration_mode"] == "PREFERRED"
        assert v2["dry_run"] is False

        # Schema-valid 2.0.0 config.
        MediaConvertSubmitConfigV2(**v2)

    def test_frames_disabled_yields_single_output(self):
        """frame_sequence_enabled: false → exactly one proxy_video output."""
        v1 = {
            "source_mode": "upstream",
            "video_codec": "H264",
            "quality_mode": "CBR",
            "frame_sequence_enabled": False,
        }

        v2 = migrate_config_v1_to_v2(v1)

        assert len(v2["outputs"]) == 1
        assert v2["outputs"][0]["kind"] == "proxy_video"
        assert v2["outputs"][0]["codec"] == "H264"
        assert v2["outputs"][0]["rate_control"] == "CBR"
        MediaConvertSubmitConfigV2(**v2)

    def test_asset_service_source_maps_to_input_block(self):
        """source_mode/asset_rendition move under input."""
        v1 = {
            "source_mode": "asset_service",
            "asset_rendition": "mezzanine",
            "video_codec": "H264",
            "quality_mode": "QVBR",
        }

        v2 = migrate_config_v1_to_v2(v1)

        assert v2["input"]["source_mode"] == "asset_service"
        assert v2["input"]["asset_rendition"] == "mezzanine"
        MediaConvertSubmitConfigV2(**v2)

    def test_empty_config_uses_1x_defaults(self):
        """An empty 1.x config (all defaults) migrates to the default shape."""
        v2 = migrate_config_v1_to_v2({})

        # 1.x defaults: upstream, H265/QVBR@7, 1080p/5000, frames on.
        assert v2["input"]["source_mode"] == "upstream"
        assert len(v2["outputs"]) == 2
        assert v2["outputs"][0]["codec"] == "H265"
        assert v2["outputs"][0]["max_height"] == 1080
        assert v2["outputs"][1]["kind"] == "frame_sequence"
        assert v2["acceleration_mode"] == "PREFERRED"
        assert v2["dry_run"] is False
        MediaConvertSubmitConfigV2(**v2)

    def test_dry_run_and_acceleration_carried(self):
        v1 = {"dry_run": True, "acceleration_mode": "DISABLED"}
        v2 = migrate_config_v1_to_v2(v1)
        assert v2["dry_run"] is True
        assert v2["acceleration_mode"] == "DISABLED"
        MediaConvertSubmitConfigV2(**v2)

    def test_audio_fields_carried_onto_proxy_output(self):
        v1 = {
            "audio_codec": "OPUS",
            "audio_channels": 6,
            "audio_bitrate_kbps": 256,
            "audio_sample_rate": 96000,
        }
        v2 = migrate_config_v1_to_v2(v1)
        proxy = v2["outputs"][0]
        assert proxy["audio_codec"] == "OPUS"
        assert proxy["audio_channels"] == 6
        assert proxy["audio_bitrate_kbps"] == 256
        assert proxy["audio_sample_rate"] == 96000
        MediaConvertSubmitConfigV2(**v2)

    def test_1x_only_fields_are_dropped(self):
        """Fields with no 2.0.0 equivalent do not leak into the output."""
        v1 = {
            "output_bucket": "custom-bucket",
            "interlace_mode": "TOP_FIELD",
            "framerate_mode": "SPECIFIED",
            "framerate_numerator": 30000,
            "framerate_denominator": 1001,
            "status_update_interval": 120,
        }
        v2 = migrate_config_v1_to_v2(v1)

        assert set(v2.keys()) == {"input", "outputs", "acceleration_mode", "dry_run"}
        # additionalProperties: false — the model must accept it strictly.
        MediaConvertSubmitConfigV2(**v2)

    def test_deterministic(self):
        """Same 1.x input always yields the identical 2.0.0 output."""
        v1 = {
            "source_mode": "upstream",
            "video_codec": "H264",
            "frame_sequence_enabled": True,
        }
        assert migrate_config_v1_to_v2(v1) == migrate_config_v1_to_v2(v1)

    def test_non_dict_raises_type_error(self):
        with pytest.raises(TypeError):
            migrate_config_v1_to_v2(["not", "a", "dict"])


# ---------------------------------------------------------------------------
# Property sweep across the 1.x field domain
# ---------------------------------------------------------------------------


class TestMigrationProperties:
    """Every valid 1.x config yields a schema-valid 2.0.0 config."""

    def test_exhaustive_over_categorical_core(self):
        """Exhaustive product over the categorical fields that drive shape."""
        for source_mode, codec, quality_mode, frames_on, frame_format in itertools.product(
            _V1_DOMAIN["source_mode"],
            _V1_DOMAIN["video_codec"],
            _V1_DOMAIN["quality_mode"],
            _V1_DOMAIN["frame_sequence_enabled"],
            _V1_DOMAIN["frame_format"],
        ):
            v1 = {
                "source_mode": source_mode,
                "video_codec": codec,
                "quality_mode": quality_mode,
                "frame_sequence_enabled": frames_on,
                "frame_format": frame_format,
            }
            v2 = migrate_config_v1_to_v2(v1)
            validated = MediaConvertSubmitConfigV2(**v2)

            # Shape invariants.
            expected_outputs = 2 if frames_on else 1
            assert len(validated.outputs) == expected_outputs
            assert validated.outputs[0].kind == "proxy_video"
            assert validated.outputs[0].codec == codec
            assert validated.outputs[0].rate_control == quality_mode
            assert validated.input.source_mode == source_mode
            if frames_on:
                assert validated.outputs[1].kind == "frame_sequence"
                assert validated.outputs[1].format == frame_format

    def test_randomized_sweep_across_full_domain(self):
        """500 seeded random draws over the full 1.x domain all validate."""
        rng = random.Random(20260714)
        for _ in range(500):
            v1 = _random_v1_config(rng)
            v2 = migrate_config_v1_to_v2(v1)

            # schema-valid 2.0.0 config.
            validated = MediaConvertSubmitConfigV2(**v2)

            # outputs[0] is always the proxy carried from the
            # flat video fields (1.x defaults where omitted).
            proxy = validated.outputs[0]
            assert proxy.kind == "proxy_video"
            assert proxy.codec == v1.get("video_codec", "H265")
            assert proxy.rate_control == v1.get("quality_mode", "QVBR")
            assert proxy.quality_level == v1.get("qvbr_quality_level", 7)
            assert proxy.max_height == v1.get("max_resolution_height", 1080)
            assert proxy.max_bitrate_kbps == v1.get("max_bitrate_kbps", 5000)

            # frame output appended iff enabled (default True).
            frames_on = v1.get("frame_sequence_enabled", True)
            assert len(validated.outputs) == (2 if frames_on else 1)

            # input block + carried scalars.
            assert validated.input.source_mode == v1.get("source_mode", "upstream")
            assert validated.acceleration_mode == v1.get("acceleration_mode", "PREFERRED")
            assert validated.dry_run is bool(v1.get("dry_run", False))

            # determinism.
            assert migrate_config_v1_to_v2(v1) == v2
