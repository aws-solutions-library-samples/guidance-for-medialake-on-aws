"""The review hold on a segment lane — pure decision rules, no I/O.

When a lane version is sent for review, the lane carries a hold naming the review. While
the hold stands, ``production`` moves only when the review approved, and only to the
version the review pinned: an approval of version 3 cannot be spent on a version 4 saved
afterwards. A review that ended without deciding (cancelled, timed out) or no longer
exists releases the hold. A rejected review, or one still deciding, keeps it: content a
reviewer refused must not be published by going around them.

Outside a review, promoting a lane is an ordinary asset edit and this module is not
consulted.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "REVIEW_OPEN_STATES",
    "REVIEW_RELEASED_STATES",
    "HoldVerdict",
    "ReviewPin",
    "decide_repoint",
    "hold_released",
    "validate_new_hold",
]

#: Still deciding: the hold stands.
REVIEW_OPEN_STATES = frozenset({"pending", "in_progress", "changes_requested"})
#: Ended without a decision on the content: the hold no longer applies.
REVIEW_RELEASED_STATES = frozenset({"cancelled", "timed_out"})


@dataclass(frozen=True)
class ReviewPin:
    """What the segment plane needs to know about a review."""

    review_id: str
    status: str
    asset_ids: tuple[str, ...]
    #: namespace → the version the review's subjects pin.
    versions: dict[str, int]


@dataclass(frozen=True)
class HoldVerdict:
    allowed: bool
    #: Clear the hold after the repoint (approved, or released).
    release: bool
    code: str = ""
    message: str = ""


def hold_released(pin: ReviewPin | None) -> bool:
    """Whether a hold no longer applies: its review ended undecided or no longer exists."""
    return pin is None or pin.status in REVIEW_RELEASED_STATES


def decide_repoint(hold: dict, pin: ReviewPin | None, version: int) -> HoldVerdict:
    """Whether a repoint to ``version`` may proceed while ``hold`` stands."""
    review_id = str(hold.get("review_id") or "")
    pinned = int(hold.get("version") or 0)
    if hold_released(pin):
        return HoldVerdict(True, True)
    if pin.status == "approved":
        if version == pinned:
            return HoldVerdict(True, True)
        return HoldVerdict(
            False,
            False,
            "REVIEW_REQUIRED",
            f"review {review_id} approved version {pinned}, not version {version}; approve "
            f"version {pinned}, or send version {version} for review",
        )
    if pin.status in REVIEW_OPEN_STATES:
        return HoldVerdict(
            False,
            False,
            "REVIEW_REQUIRED",
            f"version {pinned} is in review {review_id} ({pin.status.replace('_', ' ')}); "
            "it is published when the review is approved",
        )
    return HoldVerdict(
        False,
        False,
        "REVIEW_REJECTED",
        f"review {review_id} was {pin.status.replace('_', ' ')}; send a new version for review",
    )


def validate_new_hold(pin: ReviewPin | None, *, asset_id: str, namespace: str) -> tuple[int, str]:
    """``(pinned_version, "")`` for a review that may hold this lane, else ``(0, reason)``."""
    if pin is None:
        return 0, "the review does not exist"
    if asset_id not in pin.asset_ids:
        return 0, f"the review is not about asset {asset_id}"
    version = pin.versions.get(namespace)
    if not version:
        return 0, f"the review pins no version of {namespace}"
    if pin.status not in REVIEW_OPEN_STATES:
        return 0, f"the review is already {pin.status.replace('_', ' ')}"
    return version, ""
