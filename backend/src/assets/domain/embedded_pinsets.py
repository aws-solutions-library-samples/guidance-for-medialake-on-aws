"""Key-field pin-sets for embedded standards.

Each standard's ★ key fields — the handful of paths the Embedded tab's cards
surface out of potentially tens of thousands. Platform defaults live here as
DATA ("Schema-declared per standard, tenant-overridable";
moving authoring to the Schema service is the flagged follow-up — the resolve
seam below is what that migration replaces).

Paths use the flat field-index grammar from ``embedded_service.flatten_standard``
(dot-joined, list indices as segments). Unknown pinned paths are ignored
gracefully at extraction time (sparse ``keyFields``).

Pure Python — no AWS imports.
"""

from __future__ import annotations

# Platform-default ★ pin-sets per standard. Data, not engine: adding/changing
# a pin is an edit here (or a tenant override), never a code-path change.
PLATFORM_PIN_SETS: dict[str, tuple[str, ...]] = {
    # Paths match the source-media-info producer's flattened payload
    # (buildTechnicalInfo: lowercase snake_case groups; ``video`` one object since
    # source-media-info 2.0.0, ``audio`` and ``text`` lists).
    "mediainfo": (
        "general.format",
        "general.duration_seconds",
        "general.file_size_bytes",
        "video.format",
        "video.width",
        "video.height",
        "audio.0.format",
    ),
    # The image pipeline's libvips probe block (update-asset-metadata
    # embedStandard="technical").
    "technical": (
        "width",
        "height",
        "format",
        "interpretation",
        "n_pages",
        "mediaType",
    ),
    "exif": (
        "Image.Make",
        "Image.Model",
        "Photo.DateTimeOriginal",
        "Photo.FNumber",
        "Photo.ExposureTime",
        "Photo.ISOSpeedRatings",
    ),
    "makernotes": (
        "Lens.ID",
        "LensID",
        "LensModel",
        "FocusMode",
        "InternalSerialNumber",
    ),
    "iptc": (
        "Caption",
        "Headline",
        "Byline",
        "Keywords",
        "Credit",
    ),
    "xmp": (
        "dc.creator",
        "dc.description",
        "dc.rights",
        "photoshop.Credit",
    ),
    "id3": (
        "TIT2",
        "TPE1",
        "TALB",
        "TDRC",
    ),
    # Bounded document summaries emitted for managed transcript and caption
    # representation versions. Full cues, sentences, and words remain in essence files.
    "transcription": (
        "schema",
        "document_kind",
        "language",
        "language_confidence",
        "duration_seconds",
        "cue_count",
        "sentence_count",
        "word_count",
        "speaker_count",
        "has_word_timings",
        "has_speaker_labels",
        "confidence_coverage",
        "confidence_method",
        "source_representation_id",
        "speech_representation_id",
        "sibling_representation_id",
        "sha256",
    ),
}


def resolve_pin_set(
    standard: str, tenant_overrides: dict[str, list[str]] | None = None
) -> tuple[str, ...]:
    """The effective ★ pin-set for one standard.

    A tenant override for the standard WINS wholesale (it is the tenant's
    declaration of what matters — not merged with defaults); otherwise the
    platform default applies. Unknown standards resolve to an empty set
    (no ★ row, honest).
    """
    if tenant_overrides and standard in tenant_overrides:
        return tuple(tenant_overrides[standard])
    return PLATFORM_PIN_SETS.get(standard, ())
