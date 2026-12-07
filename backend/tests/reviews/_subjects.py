"""Test helpers for review subjects.

The old tests named segments by short ids (``"s1"``); a subject is now an
``asset_segment`` ref whose identity is its canonical key. These helpers give every
short id a deterministic time-range extent so the tests keep their shape.
"""

from __future__ import annotations

from domain.models import ReviewSubject

from shared_utilities.refs import parse_ref, ref_key


def _slot(sid: str) -> int:
    digits = "".join(ch for ch in sid if ch.isdigit())
    return int(digits) if digits else sum(ord(ch) for ch in sid)


def ref_dict(sid: str, asset_id: str = "a1") -> dict:
    """The wire ref for a short id: one second starting at ``slot`` seconds."""
    slot = _slot(sid)
    return {
        "kind": "asset_segment",
        "assetId": asset_id,
        "extent": {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": slot, "rate": 1},
                "duration": {"value": 1, "rate": 1},
            },
        },
    }


def key(sid: str, asset_id: str = "a1") -> str:
    return ref_key(parse_ref(ref_dict(sid, asset_id)))


def subject(sid: str, asset_id: str = "a1", label: str | None = None) -> ReviewSubject:
    return ReviewSubject.model_validate(
        {"ref": ref_dict(sid, asset_id), "label": label if label is not None else sid}
    )
