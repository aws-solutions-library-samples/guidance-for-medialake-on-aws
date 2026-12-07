"""Select the four-axis `classification` contract subset from the classifier output.

The classifier already emits the three-axis shape
`{mediaType, format, grouping, groupKey?}` plus content-derived diagnostics. The Asset
Service decision rule (`POST /assets`) accepts exactly `{mediaType, format, grouping,
groupKey?}` where `mediaType` is the CLOSED set
video|audio|image|caption|document|project|model|archive|other. This helper drops the
diagnostic fields and returns just that contract subset. Pure — no I/O.
"""

from __future__ import annotations

from typing import Any


def to_classification(classifier_result: dict[str, Any]) -> dict[str, Any]:
    """Return the `{mediaType, format, grouping, groupKey?}` contract subset."""
    c = classifier_result or {}
    out: dict[str, Any] = {
        "mediaType": c.get("mediaType", "other"),
        "format": c.get("format"),
        "grouping": c.get("grouping", "standalone"),
    }
    group_key = c.get("groupKey")
    if group_key:
        out["groupKey"] = group_key
    return out
