"""Duplicate-review resolution rules — pure validation, no I/O.

A human resolves a quarantined ``link_and_review`` candidate into one deterministic, final
outcome. Only a *promotion* (confirm-link / keep-independent) makes an Asset real and
indexed; a within-connector *merge* adds a Location to the already-real canonical; a
*discard* releases the held identity guards so a future re-ingest is not suppressed.

Guardrail (defense-in-depth): a within-connector merge is **never** available
for a cross-connector candidate — not even manually.
"""

from __future__ import annotations

from enum import StrEnum


class ResolutionAction(StrEnum):
    CONFIRM_LINK = "confirm_link"  # promote as a real Asset + DUPLICATE_OF -> canonical
    KEEP_INDEPENDENT = "keep_independent"  # promote as a standalone Asset
    WITHIN_CONNECTOR_MERGE = "within_connector_merge"  # add a Location to the canonical Component
    DISCARD = "discard"  # release LOCPTR/HASHCLAIM so a re-ingest is not suppressed


#: Actions that mint/attach and therefore need the original registration snapshot.
_PROMOTING_ACTIONS = frozenset(
    {
        ResolutionAction.CONFIRM_LINK,
        ResolutionAction.KEEP_INDEPENDENT,
        ResolutionAction.WITHIN_CONNECTOR_MERGE,
    }
)


class ResolutionError(ValueError):
    """A resolution request is invalid (unknown action, wrong scope, or not resolvable)."""


def parse_action(value: str | None) -> ResolutionAction:
    """Parse a wire action string into a ResolutionAction, or raise ResolutionError."""
    try:
        return ResolutionAction(value)
    except ValueError as exc:
        valid = ", ".join(a.value for a in ResolutionAction)
        raise ResolutionError(
            f"unknown resolution action '{value}'; expected one of: {valid}"
        ) from exc


def validate_resolution(
    action: ResolutionAction,
    *,
    scope: str,
    candidate_status: str,
    has_request_snapshot: bool,
) -> None:
    """Validate a resolution against the candidate's scope + state. Raises ResolutionError.

    - Only a ``pending`` candidate can be resolved (idempotency / no double-resolution).
    - A within-connector merge is forbidden for a ``cross_connector`` candidate (the cross-connector guardrail).
    - A promoting/merging action requires the original registration snapshot to reconstruct
      the object; a discard does not.
    """
    if candidate_status != "pending":
        raise ResolutionError(
            f"candidate is not pending (status='{candidate_status}'); already resolved"
        )
    if action == ResolutionAction.WITHIN_CONNECTOR_MERGE and scope != "same_connector":
        raise ResolutionError(
            "within-connector merge is never available for a cross-connector candidate"
        )
    if action in _PROMOTING_ACTIONS and not has_request_snapshot:
        raise ResolutionError(
            "cannot promote this candidate — the original registration snapshot is missing"
        )
