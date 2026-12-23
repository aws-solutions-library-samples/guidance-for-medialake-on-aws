"""Prompt version update availability — is a binding behind the newest major?

Prompts publish **semantic** versions and bindings reference a **range**
(``^2``), a **label** or an exact version. A range follows its major, so the
only thing a binding can fall behind is a newer MAJOR; a label or exact version can
also fall behind within its own major, which is reported too. The remedy is
``new_version``: publishing is additive and the old one keeps working, so the
caller re-points when ready.

Prompts imported FROM a template answer through the templates update-availability
endpoint (template lineage). This is the STANDALONE-version axis, orthogonal to that.

Pure Python, no AWS imports.
"""

from __future__ import annotations

from domain.versions import SemVer, parse_range

from shared_utilities.update_availability import (
    RemedyKind,
    UpdateAvailability,
    UpdateAvailabilityRemedy,
    UpdateAvailabilityState,
)

__all__ = ["compute_prompt_update_availability"]


def compute_prompt_update_availability(
    *,
    range_: str | None = None,
    label: str | None = None,
    pinned_version: str | None = None,
    labels: dict[str, str] | None = None,
    latest_version: str | None = None,
) -> UpdateAvailability:
    """``update_available`` when the reference resolves below the newest version.

    A range is behind only when a newer major exists (``has_breaking_changes`` true).
    A label or exact version is behind when any newer version exists; the flag says
    whether that newer version crosses a major.
    """
    if latest_version is None:
        return UpdateAvailability.current(current_version=pinned_version)
    latest = SemVer.parse(latest_version)

    if range_ is not None:
        major = parse_range(range_)
        if latest.major <= major:
            return UpdateAvailability.current(current_version=range_)
        return _behind(current=range_, latest=latest, breaking=True)

    current: str | None = pinned_version
    if label is not None and labels is not None:
        current = labels.get(label)
    if current is None:
        return UpdateAvailability.current(current_version=label or pinned_version)
    pinned = SemVer.parse(current)
    if latest <= pinned:
        return UpdateAvailability.current(current_version=current)
    return _behind(current=current, latest=latest, breaking=latest.major != pinned.major)


def _behind(*, current: str, latest: SemVer, breaking: bool) -> UpdateAvailability:
    return UpdateAvailability(
        state=UpdateAvailabilityState.UPDATE_AVAILABLE,
        current_version=current,
        latest_version=str(latest),
        has_breaking_changes=breaking,
        remedy=UpdateAvailabilityRemedy(
            kind=RemedyKind.NEW_VERSION,
            suggested_version=str(latest),
        ),
    )
