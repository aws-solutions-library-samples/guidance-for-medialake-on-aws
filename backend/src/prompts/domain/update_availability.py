"""Prompt version update availability — is a pinned prompt version behind the
prompt's latest published version? Pure Python, no AWS imports.

A prompt publishes **integer** versions and moves a ``latest`` alias
(``domain.errors`` PROMPTS-008/010) — ``latest_published_version`` is an int, not
a SemVer string. A consumer that pinned an exact numbered version can fall behind
that latest. This maps the lag onto the shared :class:`UpdateAvailability` answer
with ``remedy.kind = new_version``: publishing is additive, so the remedy is
"re-point to the newer published version" and the old one keeps working.

Integer versioning is why prompts do NOT use the shared SemVer
``compute_pinned_version_availability`` — the two version models are different,
which is exactly why each domain owns its compute. A prompt has no MAJOR axis, so
an update is never "breaking" in the SemVer sense (a published version is
immutable and additive); ``has_breaking_changes`` is left unset.

Prompts imported FROM a template answer through the templates
update-availability endpoint (template lineage). This is the STANDALONE-version
axis, orthogonal to that.
"""

from __future__ import annotations

from shared_utilities.update_availability import (
    RemedyKind,
    UpdateAvailability,
    UpdateAvailabilityRemedy,
    UpdateAvailabilityState,
)

__all__ = ["compute_prompt_update_availability"]


def compute_prompt_update_availability(
    *,
    pinned_version: int | None,
    latest_version: int | None,
) -> UpdateAvailability:
    """``update_available`` (new_version) when the pinned prompt version is a
    strictly lower integer than the latest published one; ``current`` otherwise.

    ``None`` for either operand (a prompt with no published version, or a
    consumer that pinned nothing) resolves to ``current`` — there is nothing to
    nudge toward, which is the calm answer.
    """
    if pinned_version is None or latest_version is None or latest_version <= pinned_version:
        return UpdateAvailability.current(
            current_version=str(pinned_version) if pinned_version is not None else None
        )
    return UpdateAvailability(
        state=UpdateAvailabilityState.UPDATE_AVAILABLE,
        current_version=str(pinned_version),
        latest_version=str(latest_version),
        remedy=UpdateAvailabilityRemedy(
            kind=RemedyKind.NEW_VERSION,
            suggested_version=str(latest_version),
        ),
    )
