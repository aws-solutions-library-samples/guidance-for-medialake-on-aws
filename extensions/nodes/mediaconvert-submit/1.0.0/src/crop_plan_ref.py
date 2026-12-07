"""Render a crop plan from its lane, or from the editor's spans (mediaconvert-submit 2.8.0).

2.8.0: a plan has a name, so the lane is ``reframe.crop.<ratio>.<slug>`` for a named plan
(the slug rule mirrors the Schema Service's ``plan_name_slug``). And a run may carry the
plan's ``spans`` instead of a ``version``: the Reframe editor renders what is on screen,
saved or not. The spans use the lane read's row shape, so both paths share one parser.

2.7.0:

The Reframe editor saves a plan to ``reframe.crop.<ratio>`` and approves a version. A run
then names that version — ``reframe.crop_plan_ref: {aspect_ratio, version}`` — and this
module turns the lane's rows into the ``crop_plan`` framing 2.6.0 already renders. Reading
the lane here, rather than carrying boxes in the trigger payload, means a run renders
exactly the stored version it was given: a newer draft saved after launch changes nothing.

An unedited Inference plan renders with ``smart_crop`` instead: every span
came from Elemental Inference, and MediaConvert's own smart crop follows the subject
within a shot, which a static box per span cannot. Any span set or moved by a person
(``manual`` / ``adjusted``) renders the boxes as drawn.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from reframe import MAX_PLAN_SPANS, normalize_ratio_key, smart_crop_allowed

__all__ = ["CropPlanRef", "crop_lane_namespace", "framing_from_lane_rows", "plan_name_slug"]

_MAX_SLUG = 48

LANE_PREFIX = "reframe.crop."


class CropPlanRef(BaseModel):
    """Which crop plan to render: a lane version, or the plan's spans as the editor has them.

    Exactly one of ``version`` (a saved version of the plan's lane) and ``spans`` (rows in
    the lane read's shape: ``startMs`` and a ``payload`` with the crop fields).
    """

    model_config = ConfigDict(extra="forbid")
    aspect_ratio: str
    #: Free text; empty is the ratio's default plan. Names the lane, and the rendition.
    plan_name: str | None = None
    version: int | None = Field(default=None, ge=1)
    spans: list[dict[str, Any]] | None = Field(
        default=None, min_length=1, max_length=MAX_PLAN_SPANS
    )
    #: Render an all-Inference plan with ``smart_crop`` (the default) or as static boxes.
    smart_crop_when_unedited: bool = True

    @model_validator(mode="after")
    def _one_source(self) -> CropPlanRef:
        if (self.version is None) == (self.spans is None):
            raise ValueError("give exactly one of version (a saved plan) or spans (unsaved)")
        return self


def plan_name_slug(name: str | None) -> str:
    """``"TikTok Hero"`` → ``tiktok-hero``; empty is the default plan (no segment).

    Mirrors the Schema Service's rule, which names the lane: lowercase ASCII letters and
    digits, every other run becomes one ``-``, at most 48 characters.
    """
    text = (name or "").strip()
    if not text:
        return ""
    out: list[str] = []
    for ch in text.lower():
        if ch.isascii() and ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "-":
            out.append("-")
    slug = "".join(out).strip("-")[:_MAX_SLUG].strip("-")
    if not slug:
        raise ValueError("plan name needs at least one letter or digit (a-z, 0-9)")
    return slug


def crop_lane_namespace(aspect_ratio: str, plan_name: str | None = None) -> str:
    """``reframe.crop.<key>`` (``.`` in a preset key becomes ``_``), plus ``.<slug>`` for a
    named plan."""
    base = LANE_PREFIX + normalize_ratio_key(aspect_ratio).replace(".", "_")
    slug = plan_name_slug(plan_name)
    return f"{base}.{slug}" if slug else base


def _int(payload: dict, key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"crop span is missing a whole-number {key!r}")
    return int(value)


def framing_from_lane_rows(
    rows: list[dict[str, Any]],
    *,
    aspect_ratio: str,
    smart_crop_when_unedited: bool = True,
) -> dict[str, Any]:
    """The framing dict for a lane version's rows (``crop_plan`` or ``smart_crop``).

    ``rows`` are the segments read's projection: ``startMs`` (or ``start_ms``) and a
    ``payload`` with the crop fields. Each span's box holds from its start, so the
    plan's ``t_ms`` is the span start. Raises ``ValueError`` on an empty lane, a span
    without a box, or spans drawn on different source sizes.
    """
    if not rows:
        raise ValueError("the crop plan version has no spans")
    ordered = sorted(rows, key=lambda r: int(r.get("startMs", r.get("start_ms", 0)) or 0))
    sources = {str((r.get("payload") or {}).get("cropSource") or "manual") for r in ordered}
    key = normalize_ratio_key(aspect_ratio)
    if smart_crop_when_unedited and sources == {"inference"} and smart_crop_allowed(key):
        return {"kind": "smart_crop"}

    boxes: list[dict[str, int]] = []
    sizes: set[tuple[int, int]] = set()
    for row in ordered:
        payload = row.get("payload") or {}
        boxes.append(
            {
                "t_ms": max(0, int(row.get("startMs", row.get("start_ms", 0)) or 0)),
                "x": _int(payload, "cropX"),
                "y": _int(payload, "cropY"),
                "width": _int(payload, "cropWidth"),
                "height": _int(payload, "cropHeight"),
            }
        )
        sizes.add((_int(payload, "sourceWidth"), _int(payload, "sourceHeight")))
    if len(sizes) != 1:
        raise ValueError("the crop plan's spans were drawn on different source sizes")
    (source_width, source_height) = sizes.pop()
    if sources == {"inference"}:
        source = "inference"
    elif sources == {"manual"}:
        source = "manual"
    else:
        source = "adjusted"
    return {
        "kind": "crop_plan",
        "source": source,
        "aspect_ratio": key,
        "source_width": source_width,
        "source_height": source_height,
        "boxes": boxes,
    }
