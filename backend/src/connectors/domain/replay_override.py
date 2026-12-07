"""Connector modify-replay override vocabulary — pure, no I/O.

An operator can correct a correctable-payload failure before replaying it: a
Classification three-axis override (mediaType x format x grouping) and/or a Dedup
override, within server-enforced bounds. The original event is preserved for
audit; the override is embedded into the replayed event under ``_overrides`` so the
Worker's re-ingest feeds it into ``POST /assets`` instead of (or on top of)
re-classification.

**This module owns only the connector vocabulary.** The mechanism — bounded
validation, the ``_overrides`` envelope, non-mutating application, restricted merge
— lives in ``shared_utilities.replay_override`` so the platform failed-message API
can offer modify-and-replay for every domain, not just connectors. The closed
vocabularies below are asset-domain knowledge and deliberately do *not* live in a
platform-wide layer.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.replay_override import (
    OVERRIDES_KEY,
    FieldSpec,
    OverrideError,
    OverrideSpec,
    apply_overrides_to_event,
    merge_fields,
)
from shared_utilities.replay_override import (
    validate_overrides as _validate_overrides,
)

__all__ = [
    "ALLOWED_DEDUP_STRATEGIES",
    "ALLOWED_GROUPINGS",
    "ALLOWED_MEDIA_TYPES",
    "CLASSIFICATION_AXES",
    "OVERRIDES_KEY",
    "OverrideError",
    "apply_overrides_to_event",
    "merge_classification",
    "validate_overrides",
]

# Closed vocabularies the override must respect (mirrors the classifier's three-axis contract).
ALLOWED_MEDIA_TYPES = frozenset(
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
ALLOWED_GROUPINGS = frozenset(
    {
        "standalone",
        "package_root",
        "package_member",
        "sequence_member",
        "stream_segment",
        "companion",
    }
)
# Same-connector dedup strategies (cross-connector merge is downgraded server-side).
ALLOWED_DEDUP_STRATEGIES = frozenset(
    {"merge", "link_auto_accept", "link_and_review", "independent_copy", "prevent"}
)

#: The classification axes an override may set. ``format`` and ``groupKey`` are open
#: strings — a format nobody has catalogued yet is a real case; an unrecognised
#: mediaType is not.
CLASSIFICATION_AXES: tuple[str, ...] = ("mediaType", "format", "grouping", "groupKey")

_CLASSIFICATION_SPEC = OverrideSpec(
    name="classification",
    fields=(
        FieldSpec("mediaType", allowed=ALLOWED_MEDIA_TYPES),
        FieldSpec("format"),
        FieldSpec("grouping", allowed=ALLOWED_GROUPINGS),
        FieldSpec("groupKey"),
    ),
)

_DEDUP_SPEC = OverrideSpec(
    name="dedup",
    fields=(FieldSpec("strategy", allowed=ALLOWED_DEDUP_STRATEGIES, required=True),),
)

CONNECTOR_OVERRIDE_SPECS: tuple[OverrideSpec, ...] = (_CLASSIFICATION_SPEC, _DEDUP_SPEC)


def validate_overrides(
    classification: dict[str, Any] | None = None,
    dedup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate + normalize a connector modify-replay override.

    At least one of ``classification`` / ``dedup`` must be provided.
    ``format``/``groupKey`` are open strings; ``mediaType``/``grouping``/
    ``dedup.strategy`` must be in the closed vocabularies above.

    Raises:
        OverrideError: When an override is outside the allowed bounds.
    """
    return _validate_overrides(
        CONNECTOR_OVERRIDE_SPECS,
        {"classification": classification, "dedup": dedup},
    )


def merge_classification(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    """Apply a classification override on top of a base classification (Worker-side helper)."""
    return merge_fields(base, override, CLASSIFICATION_AXES)
