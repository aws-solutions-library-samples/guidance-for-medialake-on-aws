"""The one shape of "is a newer version available, and what do I do about it".

Every resource that has a version and a notion of "newer" — a pipeline created
from a template, a system node on a canvas, a schema, a prompt, an entity view,
a connector — answers the *same* user-facing question:

    You are on version X. A newer one (Y) is available. It may be breaking.
    Here is how to act on it.

This module owns the **shape** of that answer, not the **computation** and not
the **remedy mechanism**. Those differ per resource and stay in each domain:

* templates lineage decides "newest" with tenant visibility/targeting;
* the node catalog decides it with the latest published node version;
* schemas/prompts decide it with published-version SemVer.

So this is deliberately a **value object**, not a service. A domain computes an
:class:`UpdateAvailability` and embeds it under its resource's ``status`` answer
as ``status.updateAvailability``. Consumers render it through one shared UI and
never denormalise an ``update_available`` flag into their own store — the
owning domain answers, live, every time.

WHY THE STATE FIELD IS ``state`` AND NOT ``status``
---------------------------------------------------
The object hangs off a resource's ``status``. Naming its own discriminator
``status`` would produce ``status.updateAvailability.status`` — a stutter that
reads as an error. ``state`` is the one word that is not already taken by the
container.

INVARIANTS (enforced by tests, not merely types)
-------------------------------------------------
* ``state == UPDATE_AVAILABLE`` iff ``latest_version`` is set. No nudge without
  a target to nudge toward.
* ``state == SOURCE_UNAVAILABLE`` carries **no** version facts and no remedy —
  "there is something newer" is exactly the disclosure a browse-governed source
  refused. ``source_state`` names *why* only to the degree the holder is owed.
* ``state == NO_LINEAGE`` carries no version facts and no remedy.
* ``remedy`` is present only when there is an action worth taking. A route to an
  action is itself a claim that the action is worth taking.

Lives in the shared middleware layer (attached to every Lambda by
``PythonLambdaConstruct``), the same distribution channel as
``shared_utilities.cost`` — so adopting it in a new domain needs no wiring.

"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import model_validator

from shared_utilities.models import BaseResponse

__all__ = [
    "RemedyKind",
    "SourceState",
    "UpdateAvailability",
    "UpdateAvailabilityRemedy",
    "UpdateAvailabilityState",
    "compute_pinned_version_availability",
]


class UpdateAvailabilityState(StrEnum):
    """The closed, shared vocabulary. Resource-specific facts (e.g. a node's
    deprecation) are carried as *fields*, never as new states, so the enum stays
    closed and any surface can render a field it does not know as nothing."""

    #: Running the newest version this caller may see — the calm answer.
    CURRENT = "current"
    #: A newer eligible version is visible — the only state that nudges.
    UPDATE_AVAILABLE = "update_available"
    #: Not created from a source, or provenance was never recorded.
    NO_LINEAGE = "no_lineage"
    #: The source no longer resolves for this caller (deleted, unpublished,
    #: hidden, deprecated, or excluded by targeting).
    SOURCE_UNAVAILABLE = "source_unavailable"


class SourceState(StrEnum):
    """Why a ``SOURCE_UNAVAILABLE`` source stopped resolving — as much as may be
    said. ``deprecated`` is a lifecycle fact about content the caller already
    holds ("stop building on this"); ``unavailable`` collapses every other
    reason, because naming them would disclose exactly what browse refused."""

    DEPRECATED = "deprecated"
    UNAVAILABLE = "unavailable"


class RemedyKind(StrEnum):
    """*How* an update lands, per resource family. The value is a
    discriminator the frontend switches on to choose the click-through/action;
    it never encodes the computation."""

    #: Preview a diff, reconcile tenant edits, patch + optionally deploy.
    #: Pipelines/prompts/schemas imported from a template; entity views.
    TEMPLATE_UPDATE = "template_update"
    #: Bump a node instance's pinned version on the canvas, then deploy.
    NODE_VERSION_BUMP = "node_version_bump"
    #: Mint a new immutable published version. Standalone schemas/prompts.
    NEW_VERSION = "new_version"
    #: Upgrade the connector build (rollback available separately).
    CONNECTOR_UPGRADE = "connector_upgrade"


class UpdateAvailabilityRemedy(BaseResponse):
    """The route to the action, present only when there is one to take.

    Discriminated by :attr:`kind`. Fields are optional and populated per kind;
    a consumer reads only the fields its ``kind`` defines. Kept permissive
    (``extra="ignore"`` via :class:`BaseResponse`) so a new remedy kind can add
    fields without breaking existing readers.
    """

    kind: RemedyKind
    #: ``TEMPLATE_UPDATE`` — the import job the update hangs off (holds the
    #: variables the base reconstruction needs). The route to the diff+deploy UI.
    source_job_id: str | None = None
    #: ``NODE_VERSION_BUMP`` / ``NEW_VERSION`` — the version to move to when it
    #: differs from ``latest_version`` (e.g. the newest non-deprecated).
    suggested_version: str | None = None
    #: ``NODE_VERSION_BUMP`` — a catalog-supplied field transform for a breaking
    #: bump (rename/add/remove/convert), when the catalog offers one. Opaque here.
    migration: dict[str, Any] | None = None


class UpdateAvailability(BaseResponse):
    """One resource's update-availability answer. Computed live, never stored.

    Embedded under a resource's status as ``status.updateAvailability`` and
    rendered by the shared ``UpdateAvailabilityChip``. Serialises camelCase via
    :class:`BaseResponse`.
    """

    state: UpdateAvailabilityState
    #: What the resource is on. Omitted when unknowable (no lineage / unavailable).
    current_version: str | None = None
    #: Newest eligible version — present only with ``UPDATE_AVAILABLE``.
    latest_version: str | None = None
    #: Major bump / migration needed. Advisory; the remedy carries the how.
    has_breaking_changes: bool | None = None
    #: The source/node is retired but the resource keeps running.
    deprecated: bool | None = None
    deprecation_message: str | None = None
    #: Only with ``SOURCE_UNAVAILABLE`` — why, to the degree owed.
    source_state: SourceState | None = None
    #: Present only when actionable.
    remedy: UpdateAvailabilityRemedy | None = None

    @classmethod
    def current(cls, *, current_version: str | None = None) -> UpdateAvailability:
        """The calm answer: nothing newer to see."""
        return cls(state=UpdateAvailabilityState.CURRENT, current_version=current_version)

    @classmethod
    def no_lineage(cls) -> UpdateAvailability:
        """No source, or provenance never recorded. No version facts."""
        return cls(state=UpdateAvailabilityState.NO_LINEAGE)

    @classmethod
    def source_unavailable(cls, source_state: SourceState) -> UpdateAvailability:
        """The source no longer resolves. Carries only *why*, never versions."""
        return cls(
            state=UpdateAvailabilityState.SOURCE_UNAVAILABLE,
            source_state=source_state,
        )

    @model_validator(mode="after")
    def _enforce_invariants(self) -> UpdateAvailability:
        """The invariants the whole contract rests on.

        Raised as ``ValueError`` at construction so a domain that produces an
        incoherent answer fails at the boundary it owns, not on some consumer's
        screen where "there is a newer version" would be an unbacked claim.
        """
        if self.state == UpdateAvailabilityState.UPDATE_AVAILABLE:
            if not self.latest_version:
                raise ValueError("update_available requires latest_version")
        else:
            # No non-current state may carry a newer-version claim.
            if self.latest_version:
                raise ValueError(f"{self.state} must not carry latest_version")

        if self.state == UpdateAvailabilityState.SOURCE_UNAVAILABLE:
            if self.current_version:
                raise ValueError("source_unavailable must not carry current_version")
            if self.remedy is not None:
                raise ValueError("source_unavailable must not carry a remedy")
        else:
            # source_state names why a source is unavailable; nothing else has one.
            if self.source_state is not None:
                raise ValueError(f"{self.state} must not carry source_state")

        if self.state == UpdateAvailabilityState.NO_LINEAGE:  # noqa: SIM102 — one block per state, deliberately
            if self.current_version or self.remedy is not None:
                raise ValueError("no_lineage must carry no version facts or remedy")

        return self


def _semver(text: str) -> tuple[int, int, int] | None:
    """MAJOR.MINOR.PATCH → tuple, or None when unparseable (conservative)."""
    parts = (text or "").split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return (int(parts[0]), int(parts[1]), int(parts[2]))


def compute_pinned_version_availability(
    *,
    pinned_version: str,
    latest_version: str,
    remedy_kind: RemedyKind = RemedyKind.NEW_VERSION,
) -> UpdateAvailability:
    """Update-availability for a resource that PINS one version and can lag a latest.

    The common shape behind agents' pinned skills, and any standalone
    published-version resource (prompts, schemas) a consumer pins: a strictly
    newer ``latest_version`` is an ``update_available`` with a ``new_version``
    (or caller-chosen) remedy; anything else — equal, older, or unparseable — is
    the calm ``current`` answer. Breaking = MAJOR change.

    One implementation so agents/prompts/schemas cannot disagree about what
    "behind" or "breaking" means. Domains that need a *different* notion of
    newer (e.g. templates' tenant-visibility governance) do NOT use this — they
    have their own compute, which is the whole point of the per-domain rule.
    """
    lo, hi = _semver(pinned_version), _semver(latest_version)
    if lo is None or hi is None or hi <= lo:
        return UpdateAvailability.current(current_version=pinned_version or None)
    return UpdateAvailability(
        state=UpdateAvailabilityState.UPDATE_AVAILABLE,
        current_version=pinned_version,
        latest_version=latest_version,
        has_breaking_changes=lo[0] != hi[0],
        remedy=UpdateAvailabilityRemedy(kind=remedy_kind, suggested_version=latest_version),
    )
