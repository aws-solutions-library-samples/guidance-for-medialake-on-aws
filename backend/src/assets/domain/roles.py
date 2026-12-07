"""Component roles — the closed slot vocabulary, keyed by representation structure.

A role names **what a component is for inside its representation**, which is a
different question from ``kind`` (what essence it carries) and ``format`` (how it is
encoded). ``kind="audio"`` says it is audio; ``role="audio.dialogue"`` says it is
*the dialogue slot*.

::

    role := <slot>[.<discriminator>]

``<slot>`` is closed and its legal values depend on the representation's
``structure`` — ``video`` is meaningless on a ``single_file`` and the model should
say so rather than storing it. ``<discriminator>`` is free-form and only needs to be
unique within one ``(representation, slot)``: ``audio.dialogue``, ``audio.music``,
``subtitle.en``, ``variant.1080p``.

That split is the pressure valve. Nearly every new requirement is a discriminator,
which needs no change here at all; adding a *slot* is a deliberate edit to
:data:`SLOTS_BY_STRUCTURE` with a test. The vocabulary stays closed enough to
validate and open enough to use.

The role is also the component's identity
-----------------------------------------
:func:`component_id_for` derives the component id from ``(representation_id, role)``,
which makes adding a component an upsert and makes a retry a no-op. See that
function for why identity must NOT include the content hash.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from domain.representation import RepresentationStructure

_SEPARATOR = "."
_DISCRIMINATOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


class ComponentSlot(StrEnum):
    """The closed first level of a role."""

    #: The only component of a single-file representation.
    PRIMARY = "primary"
    #: The playlist / CPL / package descriptor that fronts the other components.
    MANIFEST = "manifest"
    VIDEO = "video"
    AUDIO = "audio"
    SUBTITLE = "subtitle"
    #: Non-essence payload travelling inside the package (timed metadata, ancillary).
    DATA = "data"
    #: The addressing track of a sequence or sheet — cue-to-frame mapping.
    INDEX = "index"
    #: The frame sequence itself, carried as a descriptor rather than enumerated.
    FRAMES = "frames"
    #: One bitrate/resolution ladder rung of a segmented stream.
    VARIANT = "variant"
    #: One sprite sheet of a sprite index.
    SHEET = "sheet"
    #: The project file of an editorial or 3D project representation.
    PROJECT = "project"
    #: A file a project depends on.
    ASSET = "asset"


#: Which slots a structure may carry. A structure absent from this table has no
#: legal components, which is itself a useful thing for validation to be able to say.
SLOTS_BY_STRUCTURE: Mapping[RepresentationStructure, frozenset[ComponentSlot]] = {
    RepresentationStructure.SINGLE_FILE: frozenset({ComponentSlot.PRIMARY}),
    RepresentationStructure.MULTI_TRACK_PACKAGE: frozenset(
        {
            ComponentSlot.MANIFEST,
            ComponentSlot.VIDEO,
            ComponentSlot.AUDIO,
            ComponentSlot.SUBTITLE,
            ComponentSlot.DATA,
        }
    ),
    RepresentationStructure.FRAME_SEQUENCE: frozenset({ComponentSlot.INDEX, ComponentSlot.FRAMES}),
    RepresentationStructure.SEGMENTED_STREAM: frozenset(
        {ComponentSlot.MANIFEST, ComponentSlot.VARIANT}
    ),
    RepresentationStructure.SPRITE_INDEX: frozenset({ComponentSlot.INDEX, ComponentSlot.SHEET}),
    RepresentationStructure.PROJECT: frozenset({ComponentSlot.PROJECT, ComponentSlot.ASSET}),
    # Every rung of a responsive thumbnail ladder is a resolution variant — the same
    # still image at a different long edge. The discriminator carries which one
    # (``variant.400``), so the rungs are distinct components under one
    # representation and a re-run upserts each tier rather than duplicating it.
    RepresentationStructure.IMAGE_SET: frozenset({ComponentSlot.VARIANT}),
}

#: The slot a resolve returns when the caller wants one component and the structure
#: fronts its others behind a descriptor. Ordered: the first slot present wins.
PRIMARY_SLOT_ORDER: Mapping[RepresentationStructure, tuple[ComponentSlot, ...]] = {
    RepresentationStructure.SINGLE_FILE: (ComponentSlot.PRIMARY,),
    RepresentationStructure.MULTI_TRACK_PACKAGE: (ComponentSlot.MANIFEST,),
    RepresentationStructure.SEGMENTED_STREAM: (ComponentSlot.MANIFEST,),
    # A filmstrip's consumable entry point is its index track (cue -> frame URI),
    # never the raw frames: handing back a frame is handing back one image out of
    # forty thousand, which no caller asked for.
    RepresentationStructure.FRAME_SEQUENCE: (ComponentSlot.INDEX,),
    RepresentationStructure.SPRITE_INDEX: (ComponentSlot.INDEX,),
    RepresentationStructure.PROJECT: (ComponentSlot.PROJECT,),
    # IMAGE_SET is DELIBERATELY absent. A responsive ladder has no single entry
    # point: the consumer emits every rung as an `img srcset` and the browser picks
    # by slot width and DPR. Naming one tier "the" thumbnail would hand an
    # arbitrary resolution to a caller that asked for the thumbnail, so
    # `primary_role` returns None here and a single-component resolve says
    # "read .components instead" — which is the honest answer.
}


class RoleError(ValueError):
    """A role was malformed, or illegal for its representation's structure."""


@dataclass(frozen=True, slots=True, order=True)
class Role:
    """A parsed ``<slot>[.<discriminator>]``."""

    slot: ComponentSlot
    discriminator: str | None = None

    def __str__(self) -> str:
        if self.discriminator is None:
            return self.slot.value
        return f"{self.slot.value}{_SEPARATOR}{self.discriminator}"

    @classmethod
    def parse(cls, value: str) -> Role:
        """Parse a role, rejecting an unknown slot or a malformed discriminator.

        Splits on the FIRST separator only: the discriminator is one opaque token,
        so ``audio.dialogue.alt`` is rejected rather than quietly read as slot
        ``audio`` with a two-part tail nothing else knows how to compare.
        """
        if not isinstance(value, str) or not value:
            raise RoleError(f"role must be a non-empty string, got {value!r}")
        slot_text, separator, discriminator = value.partition(_SEPARATOR)
        try:
            slot = ComponentSlot(slot_text)
        except ValueError as exc:
            raise RoleError(f"unknown component slot {slot_text!r} in role {value!r}") from exc
        if not separator:
            return cls(slot)
        if not _DISCRIMINATOR_RE.fullmatch(discriminator):
            raise RoleError(
                f"invalid role discriminator {discriminator!r} in {value!r} — "
                "expected one alphanumeric token, optionally with '_' or '-'"
            )
        return cls(slot, discriminator)


def legal_slots(structure: RepresentationStructure | str) -> frozenset[ComponentSlot]:
    """The slots a structure may carry."""
    return SLOTS_BY_STRUCTURE.get(RepresentationStructure(structure), frozenset())


def assert_role_allowed(role: str | Role, structure: RepresentationStructure | str) -> Role:
    """Parse ``role`` and assert it is legal for ``structure``. Returns the parsed role.

    Validated here rather than at the storage layer so the refusal names both the
    role and the structure — "video is not a slot on single_file" is actionable in a
    way that a rejected write is not.
    """
    parsed = role if isinstance(role, Role) else Role.parse(role)
    allowed = legal_slots(structure)
    if parsed.slot not in allowed:
        spelled = ", ".join(sorted(s.value for s in allowed)) or "(none)"
        raise RoleError(
            f"slot {parsed.slot.value!r} is not legal on a "
            f"{RepresentationStructure(structure).value} representation; legal slots: {spelled}"
        )
    return parsed


def primary_role(structure: RepresentationStructure | str, roles: list[Role | str]) -> Role | None:
    """Pick the role a single-component resolve should return, or ``None``.

    ``None`` means the structure fronts multiple components and none of them is the
    descriptor that makes one of them the entry point — the caller must ask for all
    of them instead of being handed an arbitrary one.
    """
    parsed = [r if isinstance(r, Role) else Role.parse(r) for r in roles]
    if not parsed:
        return None
    structure = RepresentationStructure(structure)
    for slot in PRIMARY_SLOT_ORDER.get(structure, ()):
        match = next((r for r in parsed if r.slot is slot), None)
        if match is not None:
            return match
    return None


def component_id_for(representation_id: str, role: str | Role) -> str:
    """Derive a component's id from ``(representation_id, role)``.

    The role IS the slot and the slot IS the identity, so:

    * writing the same role twice targets the same component — an interrupted or
      redelivered node run collapses into one component instead of two;
    * writing a role with *different bytes* replaces that component's essence,
      which is what "regenerate the dialogue stem" means.

    **Identity deliberately excludes the content hash.** Deriving from content
    would mean new bytes for an existing role produce a new id, so a regenerated
    stem would be ADDED beside the stale one rather than replacing it — the exact
    duplication this derivation exists to prevent. The hash is a change detector
    (unchanged hash => the write is a no-op) and never an identifier.

    Derivation is a keyed digest rather than :func:`hash`, which is salted per
    process and would produce a different id on every Lambda cold start.
    """
    parsed = role if isinstance(role, Role) else Role.parse(role)
    if not representation_id:
        raise RoleError("representation_id is required to derive a component id")
    return f"comp-{_digest(f'{representation_id}\n{parsed}')}"


def location_id_for(component_id: str, provider: str, uri: str) -> str:
    """Derive a Location's id from ``(component_id, provider, uri)``.

    A Location's identity is *where the bytes are*, so re-registering the same object
    under the same component re-derives the same id instead of appending a second row
    pointing at the same place. Same reasoning as :func:`component_id_for`: a retry
    must be a no-op, not an append.
    """
    if not component_id:
        raise RoleError("component_id is required to derive a location id")
    return f"loc-{_digest(f'{component_id}\n{provider}\n{uri}')}"


def _digest(material: str) -> str:
    """Eight hex characters of a keyless BLAKE2b over ``material``.

    Eight characters matches the ids this replaces. Collision risk is negligible at
    this scale because the space is per-representation and a representation holds tens
    of components, not millions — the ceiling is structural: time-series essence is
    addressed by a descriptor on one component, never enumerated as components.
    """
    return hashlib.blake2b(material.encode(), digest_size=4).hexdigest()
