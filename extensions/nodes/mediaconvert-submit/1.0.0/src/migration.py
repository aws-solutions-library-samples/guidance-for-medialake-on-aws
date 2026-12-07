"""1.x → 2.0.0 configuration migration for the mediaconvert-submit node.

Implements the ``migration_from`` transform declared in this version's
``node-manifest.json``: a deterministic mapping
from the flat 1.x configuration to the structured 2.0.0 shape:

* flat video fields → ``outputs[0]`` (``proxy_video``)
* ``frame_sequence_enabled: true`` → append a ``frame_sequence`` output
* ``source_mode`` / ``asset_rendition`` → ``input``
* ``acceleration_mode`` / ``dry_run`` carried through unchanged

The transform is total over the 1.x field domain: every valid 1.x config
yields a schema-valid 2.0.0 config (property-tested in
``tests/test_migration.py``). Unknown/1.x-only fields with no 2.0.0
equivalent (interlace/framerate/audio defaults, ``status_update_interval``,
``output_bucket``) are dropped — 2.0.0 always follows source framerate,
always encodes progressive, and derives audio settings per output.

The check-updates machinery surfaces the migrated configuration as a
proposed diff through the standard version-upgrade path; this module is
the single source of truth for what that diff contains. It never
rewrites a pipeline in place.

"""

from __future__ import annotations

from typing import Any

__all__ = [
    "MIGRATION_SOURCE_VERSION_PREFIX",
    "migrate_config_v1_to_v2",
]

#: The transform accepts any 1.x config (the flat shape never changed
#: within the 1.x line).
MIGRATION_SOURCE_VERSION_PREFIX = "1."

# 1.x defaults, mirrored from
# extensions/nodes/mediaconvert-submit/1.0.0/src/config_model.py — used
# when a 1.x config omits an optional field.
_V1_DEFAULTS: dict[str, Any] = {
    "source_mode": "upstream",
    "asset_rendition": "original",
    # NOTE: this is the 1.x *node* default, not a house style. It stays
    # H265 deliberately: the transform's contract is to reproduce what a
    # 1.x pipeline was already doing, and a 1.x config that OMITTED
    # video_codec was encoding H.265. Rewriting it to H264 here would
    # silently change the essence a migrated pipeline produces, which a
    # migration must never do. The H.264 switch is a TEMPLATE-level
    # decision (default-video-pipeline 1.4.0), where it is explicit.
    "video_codec": "H265",
    "quality_mode": "QVBR",
    "qvbr_quality_level": 7,
    "max_resolution_height": 1080,
    "max_bitrate_kbps": 5000,
    "frame_sequence_enabled": True,
    "frame_interval_seconds": 1,
    "frame_format": "JPEG",
    "frame_width": 320,
    "audio_codec": "AAC",
    "audio_channels": 2,
    "audio_bitrate_kbps": 128,
    "audio_sample_rate": 48000,
    "acceleration_mode": "PREFERRED",
    "dry_run": False,
}


def _v1(config: dict[str, Any], key: str) -> Any:
    """Read a 1.x field, falling back to the 1.x default when absent/None."""
    value = config.get(key)
    return _V1_DEFAULTS[key] if value is None else value


def migrate_config_v1_to_v2(config: dict[str, Any]) -> dict[str, Any]:
    """Deterministically convert a 1.x flat config to a 2.0.0 config.

    Args:
        config: A 1.x configuration dict (any subset of the 1.x fields;
            missing fields take the 1.x defaults).

    Returns:
        A 2.0.0 configuration dict valid against the 2.0.0
        ``config_schema`` (``input`` + ``outputs[]`` +
        ``acceleration_mode`` + ``dry_run``).

    Raises:
        TypeError: If ``config`` is not a dict.
    """
    if not isinstance(config, dict):
        msg = f"1.x config must be a dict, got {type(config).__name__}"
        raise TypeError(msg)

    # --- input block ---------------------------------------------------
    input_block: dict[str, Any] = {"source_mode": _v1(config, "source_mode")}
    asset_rendition = _v1(config, "asset_rendition")
    if asset_rendition:
        input_block["asset_rendition"] = asset_rendition

    # --- outputs[0]: the single 1.x proxy video ------------------------
    proxy_output: dict[str, Any] = {
        "kind": "proxy_video",
        "name": "proxy",
        "codec": _v1(config, "video_codec"),
        "rate_control": _v1(config, "quality_mode"),
        "quality_level": _v1(config, "qvbr_quality_level"),
        "max_height": _v1(config, "max_resolution_height"),
        "max_bitrate_kbps": _v1(config, "max_bitrate_kbps"),
        "container": "MP4",
        "audio_codec": _v1(config, "audio_codec"),
        "audio_bitrate_kbps": _v1(config, "audio_bitrate_kbps"),
        "audio_channels": _v1(config, "audio_channels"),
        "audio_sample_rate": _v1(config, "audio_sample_rate"),
    }
    outputs: list[dict[str, Any]] = [proxy_output]

    # --- optional frame_sequence output ---------------------------------
    if bool(_v1(config, "frame_sequence_enabled")):
        outputs.append(
            {
                "kind": "frame_sequence",
                "name": "frames",
                "format": _v1(config, "frame_format"),
                "interval_seconds": _v1(config, "frame_interval_seconds"),
                "width": _v1(config, "frame_width"),
                # Preserve the 1.x fixed frame NameModifier so migrated
                # pipelines produce byte-identical output key shapes.
                "name_modifier": "frame_",
            }
        )

    return {
        "input": input_block,
        "outputs": outputs,
        "acceleration_mode": _v1(config, "acceleration_mode"),
        "dry_run": bool(_v1(config, "dry_run")),
    }
