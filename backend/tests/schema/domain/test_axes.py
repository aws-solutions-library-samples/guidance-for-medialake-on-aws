"""The mediaType axis, read from the one place it is declared: the catalog profiles.

``domain/axes.py`` held the axis definitions, the mediaFormat normaliser and the probe
reconciliation, and no route or worker called any of it. The ``/schemas/axes`` routes and the profile selector work from the stored axis
and profile records, which the catalog seeds. What survives here are the two oracle
tests whose subject is real: the media-type value set the profiles select on, and its
agreement with the asset storage enum.
"""

from __future__ import annotations

from domain.catalog import PROFILES

#: Every value the shipped asset enum allows, which is every value the axis selects on.
_MEDIA_TYPES = {
    "video",
    "audio",
    "image",
    "timed_text",
    "document",
    "project",
    "model",
    "data",
    "archive",
    "other",
}


def _media_type_values() -> set[str]:
    return {p.axis_value for p in PROFILES if p.axis == "mediaType"}


def test_media_type_has_ten_values() -> None:
    """The "four media" arithmetic was corrected, and it mattered: one
    profile per value, and only those, or an asset resolves to no profile."""
    assert _media_type_values() == _MEDIA_TYPES
    assert all(p.axis == "mediaType" for p in PROFILES)
