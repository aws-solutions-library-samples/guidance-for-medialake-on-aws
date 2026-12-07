"""Agent skill update availability — is a pinned skill behind its latest published
version? Pure Python, no AWS imports.

An agent assigns skills with a selector: ``TRACK_LATEST`` always runs the
newest published version, so it can never lag; ``PINNED`` holds one exact version
and *can* fall behind the skill's ``current_version`` as the skill author
publishes. This maps that lag onto the shared :class:`UpdateAvailability` answer,
with ``remedy.kind = new_version`` — the remedy for a pinned skill is to re-pin it
to a newer published version (no reconcile, no template).

Only ``PINNED`` assignments are considered here. A ``TRACK_LATEST`` assignment is
current by construction, and reporting it would nudge toward an action
(re-pinning) the tenant deliberately opted out of.
"""

from __future__ import annotations

from shared_utilities.update_availability import (
    RemedyKind,
    UpdateAvailability,
    compute_pinned_version_availability,
)

__all__ = ["compute_skill_update_availability"]


def compute_skill_update_availability(
    *,
    selector: str,
    pinned_version: str | None,
    current_version: str,
) -> UpdateAvailability:
    """One skill assignment's update-availability answer.

    Args:
        selector: the assignment selector (``track_latest`` / ``pinned``).
        pinned_version: the exact version pinned, for a ``pinned`` selector.
        current_version: the skill registry's newest published version.

    Returns:
        ``update_available`` (new_version remedy) when a pinned assignment is
        strictly behind the skill's current version; ``current`` otherwise —
        including every ``track_latest`` assignment, which cannot lag.
    """
    if str(selector).lower() != "pinned" or not pinned_version:
        return UpdateAvailability.current(current_version=pinned_version or current_version)
    return compute_pinned_version_availability(
        pinned_version=pinned_version,
        latest_version=current_version,
        remedy_kind=RemedyKind.NEW_VERSION,
    )
