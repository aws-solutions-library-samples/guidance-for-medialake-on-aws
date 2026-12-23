"""The closed set of asset media types, shared by the assets and schema services.

The assets service owns the ``MediaType`` enum (``assets/domain/models.py``). The schema
service validates a block's ``applies_to`` against the same values, and a domain may not import
another domain's code, so the values live here too. A parity test in the assets suite keeps the
two lists equal.
"""

from __future__ import annotations

__all__ = ["MEDIA_TYPE_VALUES"]

#: The media types an asset can carry (``asset_type``). Closed.
MEDIA_TYPE_VALUES: frozenset[str] = frozenset(
    {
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
)
