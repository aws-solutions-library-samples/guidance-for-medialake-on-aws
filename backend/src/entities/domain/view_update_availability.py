"""Source-template currency and the re-adopt decision. Pure.

A tenant view that came from a template has a question the entities domain cannot
answer on its own: *is the thing I imported still what the catalog ships?* Version
lineage, catalog targeting and entry availability all live in the Templates
domain, and the Templates ownership rule keeps them there — a denormalised
``update_available`` flag in this store would have to re-implement targeting to
stay true, and would go stale the first time an availability admin retargets an
entry. So this module owns two things and deliberately not the third:

* **the vocabulary** this domain's surface renders, which is *not* the Templates
  wire vocabulary (see below);
* **the re-adopt decision** — whether an admin may take the update, and when not,
  which single obstacle to name.

It owns no lineage state. :class:`SourceUpdateAvailability` is a value read live through
the gateway seam and never persisted.

## Why the vocabulary is not the wire vocabulary

Templates answers four statuses; this surface renders six. Two divergences, both
load-bearing:

* ``source_unavailable`` splits into :data:`SOURCE_UPDATE_AVAILABILITY_DEPRECATED` and
  :data:`SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE`. The wire carries a ``sourceState``
  discriminator for exactly this: a retired source is a lifecycle fact about
  content the tenant holds ("stop building on this"), while every other reason is
  a visibility decision that must stay undifferentiated. Collapsing them would
  make the deprecated indicator unrenderable — which is the AC.
* :data:`SOURCE_UPDATE_AVAILABILITY_UNKNOWN` has no wire equivalent at all. It is what this
  domain says when the *seam* failed. It exists so an unreachable Templates
  service can never be rendered as ``current ✓`` — never-false-flag, broken in
  the direction that looks reassuring, is the failure mode worth a whole extra
  vocabulary member.

"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "READOPT_REASON_ALREADY_CURRENT",
    "READOPT_REASON_DRAFT_IN_PROGRESS",
    "READOPT_REASON_NO_LINEAGE",
    "READOPT_REASON_SOURCE_DEPRECATED",
    "READOPT_REASON_SOURCE_UNAVAILABLE",
    "READOPT_REASON_UNSUPPORTED_PLANE",
    "READOPT_REASON_UPDATE_AVAILABILITY_UNKNOWN",
    "SOURCE_PLANE_RESOURCE",
    "SOURCE_UPDATE_AVAILABILITY_CURRENT",
    "SOURCE_UPDATE_AVAILABILITY_DEPRECATED",
    "SOURCE_UPDATE_AVAILABILITY_NONE",
    "SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE",
    "SOURCE_UPDATE_AVAILABILITY_UNKNOWN",
    "SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE",
    "SOURCE_UPDATE_AVAILABILITY_VOCABULARY",
    "UNKNOWN_UPDATE_AVAILABILITY",
    "ReAdoptDecision",
    "SourceUpdateAvailability",
    "readopt_decision",
]

# ---------------------------------------------------------------------------
# The closed vocabulary the surface renders
# ---------------------------------------------------------------------------

#: Running the newest release the tenant may see.
SOURCE_UPDATE_AVAILABILITY_CURRENT = "current"
#: A newer eligible release exists — the only value that nudges.
SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE = "update-available"
#: The source was retired by its author. A lifecycle fact about content the tenant
#: holds, and the one reason a withdrawn source is allowed to name.
SOURCE_UPDATE_AVAILABILITY_DEPRECATED = "deprecated"
#: The source no longer resolves and *why* is not this tenant's to know.
SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE = "unavailable"
#: Locally authored — there is no source, so currency is not a question about it.
#: Distinct from :data:`SOURCE_UPDATE_AVAILABILITY_UNKNOWN`: this is a confident answer.
SOURCE_UPDATE_AVAILABILITY_NONE = "none"
#: The seam failed. Not a fact about the source — a fact about this read.
SOURCE_UPDATE_AVAILABILITY_UNKNOWN = "unknown"

#: Ordered by how much the admin needs to act, which is the order the surface's
#: filter chips read in — not alphabetically.
#:
#: The client re-declares this order in TypeScript rather than reading it from a
#: response, and that duplication is accepted: shipping an ordering over the wire
#: would make every response carry a presentation decision, and the only thing that
#: can go wrong is a chip order, which a reader notices immediately. What must NOT
#: be duplicated is the membership — a member missing on either side is a value that
#: renders as nothing, which is why both sides enumerate it exhaustively in a test.
SOURCE_UPDATE_AVAILABILITY_VOCABULARY = (
    SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE,
    SOURCE_UPDATE_AVAILABILITY_DEPRECATED,
    SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE,
    SOURCE_UPDATE_AVAILABILITY_CURRENT,
    SOURCE_UPDATE_AVAILABILITY_NONE,
    SOURCE_UPDATE_AVAILABILITY_UNKNOWN,
)

#: The one Templates plane whose release bodies are readable over the gateway, and
#: the plane every shipped entity-view seed and archetype lives on. A view imported
#: from a package would answer currency fine and diff not at all, which is why the
#: plane is part of the re-adopt decision rather than an assumption inside it.
SOURCE_PLANE_RESOURCE = "resource"


# ---------------------------------------------------------------------------
# The value read through the seam
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceUpdateAvailability:
    """One view's currency answer. Read live, never stored.

    Field presence mirrors the wire's deliberate non-disclosure: an unavailable
    source carries no ``imported_version`` and no ``newest_version``, because
    "there is something newer" is precisely what the browse verb refused to say.
    ``plane``/``entry_id`` survive it, because the tenant's own provenance is
    theirs regardless.
    """

    currency: str
    plane: str | None = None
    entry_id: str | None = None
    imported_version: str | None = None
    newest_version: str | None = None

    @property
    def has_lineage(self) -> bool:
        """Whether a source entry is known at all."""
        return bool(self.entry_id)

    def to_dict(self) -> dict[str, str]:
        """Project onto the response shape, dropping what is not known.

        Absent-not-null for every optional field: a ``null`` ``newestVersion``
        beside an ``update-available`` status would read as "newer, version
        unknown", which is a different and wrong claim.
        """
        data = {"currency": self.currency}
        for key, value in (
            ("plane", self.plane),
            ("entry_id", self.entry_id),
            ("imported_version", self.imported_version),
            ("newest_version", self.newest_version),
        ):
            if value:
                data[key] = value
        return data


#: The answer when the seam failed. A module-level singleton so every failure path
#: returns the identical value rather than each constructing its own.
UNKNOWN_UPDATE_AVAILABILITY = SourceUpdateAvailability(currency=SOURCE_UPDATE_AVAILABILITY_UNKNOWN)


# ---------------------------------------------------------------------------
# The re-adopt decision
# ---------------------------------------------------------------------------

#: Locally authored: there is no release to re-adopt.
READOPT_REASON_NO_LINEAGE = "noLineage"
#: Already on the newest visible release.
READOPT_REASON_ALREADY_CURRENT = "alreadyCurrent"
#: The source was retired. Re-adopting would take a copy of content its author
#: says to stop building on.
READOPT_REASON_SOURCE_DEPRECATED = "sourceDeprecated"
#: The source no longer resolves for this tenant.
READOPT_REASON_SOURCE_UNAVAILABLE = "sourceUnavailable"
#: The seam failed. Refusing is the fail-closed direction: offering re-adopt on an
#: unverified "newer version exists" would import whatever the catalog happens to
#: hold, which is the one outcome the admin did not ask for.
READOPT_REASON_UPDATE_AVAILABILITY_UNKNOWN = "currencyUnknown"
#: An unpublished draft exists. The import engine's create call would collide with
#: it (``ENTITYVIEW-004``), be classified ``already_created``, and then publish the
#: TENANT'S DRAFT as though it were the release — so this is refused rather than
#: risked. The obstacle is removable by the admin: publish or discard.
READOPT_REASON_DRAFT_IN_PROGRESS = "draftInProgress"
#: The source is on a plane whose bodies this seam cannot read, so the update could
#: be imported but never shown first. Offering a blind re-adopt is worse than
#: naming the limit.
READOPT_REASON_UNSUPPORTED_PLANE = "unsupportedSourcePlane"


@dataclass(frozen=True)
class ReAdoptDecision:
    """Whether re-adopt is offered, and if not, the one obstacle to name.

    One reason, not a list: a control that is disabled for three reasons is
    disabled, and an admin can only act on the first thing in their way.
    """

    available: bool
    reason_key: str | None = None
    #: The coordinates the client needs to call the Templates import route. Present
    #: only when available — a disabled control must not ship a usable target.
    plane: str | None = None
    entry_id: str | None = None
    version: str | None = None
    #: Template variable values the client must submit with the import, resolved
    #: from the release body by {@link domain.view_readopt.refine_decision}. The
    #: SAME values the diff was computed with, so the document the admin was shown
    #: is the document the import writes. Empty for a release with no variables.
    variables: dict[str, str] | None = None

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = {"available": self.available}
        if self.reason_key:
            data["reason_key"] = self.reason_key
        for key, value in (
            ("plane", self.plane),
            ("entry_id", self.entry_id),
            ("version", self.version),
        ):
            if value:
                data[key] = value
        # Present whenever the decision is available, INCLUDING as an empty object:
        # the client submits it verbatim, and an absent key would make "this release
        # needs no values" indistinguishable from "nobody told me", which is the
        # distinction that decides whether the import can succeed.
        if self.available:
            data["variables"] = dict(self.variables or {})
        return data


def readopt_decision(currency: SourceUpdateAvailability, *, has_draft: bool) -> ReAdoptDecision:
    """Decide re-adopt for one view.

    **Order is the specification.** Permanent obstacles are named before removable
    ones, so the draft check comes last: telling an admin with a retired source to
    "publish or discard your draft first" sends them to do work that changes
    nothing, and they learn the real answer only afterwards. The draft is the one
    obstacle they can clear and have it matter, so it is the one named last.

    Refusal is the default for every state that is not, affirmatively, "a newer
    readable release exists and nothing is in the way".
    """
    if currency.currency == SOURCE_UPDATE_AVAILABILITY_UNKNOWN:
        return ReAdoptDecision(
            available=False, reason_key=READOPT_REASON_UPDATE_AVAILABILITY_UNKNOWN
        )
    if currency.currency == SOURCE_UPDATE_AVAILABILITY_NONE or not currency.has_lineage:
        return ReAdoptDecision(available=False, reason_key=READOPT_REASON_NO_LINEAGE)
    if currency.currency == SOURCE_UPDATE_AVAILABILITY_DEPRECATED:
        return ReAdoptDecision(available=False, reason_key=READOPT_REASON_SOURCE_DEPRECATED)
    if currency.currency == SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE:
        return ReAdoptDecision(available=False, reason_key=READOPT_REASON_SOURCE_UNAVAILABLE)
    if currency.currency == SOURCE_UPDATE_AVAILABILITY_CURRENT:
        return ReAdoptDecision(available=False, reason_key=READOPT_REASON_ALREADY_CURRENT)
    # Only UPDATE_AVAILABLE reaches here, and only it can carry a target version.
    if currency.plane != SOURCE_PLANE_RESOURCE:
        return ReAdoptDecision(available=False, reason_key=READOPT_REASON_UNSUPPORTED_PLANE)
    if not currency.newest_version:
        # An ``update-available`` with no version to name is damaged data, not an
        # invitation. Fail closed rather than import "the latest, whatever it is".
        return ReAdoptDecision(
            available=False, reason_key=READOPT_REASON_UPDATE_AVAILABILITY_UNKNOWN
        )
    if has_draft:
        return ReAdoptDecision(available=False, reason_key=READOPT_REASON_DRAFT_IN_PROGRESS)
    return ReAdoptDecision(
        available=True,
        plane=currency.plane,
        entry_id=currency.entry_id,
        version=currency.newest_version,
    )
