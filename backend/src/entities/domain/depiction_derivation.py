"""Derived depictions — a real place stood in for a story place because a scene says so.

The narrative plane's join is ``production-location —depicts→ narrative-location``
Hand-made, it says "this street stood in for that
house". The OMC production model (``omc-narrative-package``) records the same fact without
anyone saying it outright:

    production-scene —uses-location→ production-location   (or —uses-object→ production-set)
    production-scene —represents→ narrative-scene —set-in→ narrative-location
    production-scene —scheduled-on→ shoot-day {shootDate}

so the platform DERIVES the depiction: one ``depicts`` edge per (place, narrative
location) pair that at least one production scene connects, scoped from the narrative
scenes' interior/exterior and dated by their shoot days.

A *place* is either of the real things a scene is shot in: a ``production-location`` it
``uses-location``, or a ``production-set`` it ``uses-object`` (OMC ``ProductionSet``,
package 1.1.0 — a set built on a stage stands in for the story place exactly as a street
does). Props and costumes are ``uses-object`` targets too, but they are
not places; what they stand in for is never inferred, because no scene link says which
story object a prop was. A general ``location`` is never a place here: it is not a
depicter, so an edge it held is retired on the next event about its pair.

This module is the pure half: given what the graph says about the production scenes at
one place, what the derived edge for one pair must carry. Reading the graph and writing
the edge are ``workers/derive_depictions``'s job.

"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from domain.edge_metadata import is_iso_date

#: The contracts whose edges the derivation reads. A change to any of them can change a
#: derived depiction; nothing else can (apart from the entity fields below). Only the
#: production-set targets of ``uses-object`` count; the worker drops the rest.
TRIGGER_RELATIONSHIP_TYPES: frozenset[str] = frozenset(
    {"uses-location", "uses-object", "represents", "set-in", "scheduled-on"}
)

#: The places a derived depiction starts from, each with the scene link that puts a
#: production scene there. The pair stamp follows the place's own type
#: (``production-set → narrative-location`` is a ``depiction`` like a production
#: location's).
SCENE_LINK_BY_PLACE_TYPE: dict[str, str] = {
    "production-location": "uses-location",
    "production-set": "uses-object",
}

#: The entity types whose OWN fields feed a derived edge: a production scene's
#: ``sceneHeader`` (the description), a narrative scene's ``intExt`` (the scope), a shoot
#: day's ``shootDate`` (the period).
TRIGGER_ENTITY_TYPES: frozenset[str] = frozenset(
    {"production-scene", "narrative-scene", "shoot-day"}
)

#: Who a derived edge was written by. Load-bearing, not a label: the reconciler deletes
#: only edges carrying it, so a hand-made depiction that happens to share a derived
#: edge's identity is never removed by the derivation.
DERIVED_BY = "system:derive-depictions"

#: ``intExt`` → ``depictionScope``. The vocabulary on both sides is closed (catalog
#: ``_INT_EXT`` and the seeded ``depictionScope`` enum), so this is total.
SCOPE_BY_INT_EXT: dict[str, str] = {
    "INT": "interior",
    "EXT": "exterior",
    "INT-EXT": "full",
    "EST": "establishing",
}

#: How many scene headers a derived description names before it summarises the rest.
_DESCRIPTION_HEADERS = 3


@dataclass(frozen=True)
class SceneShooting:
    """What one production scene contributes to the depictions at its locations."""

    production_scene_id: str
    #: The places the scene is shot in: its ``uses-location`` production locations and the
    #: production sets it ``uses-object``.
    location_ids: frozenset[str]
    narrative_location_ids: frozenset[str]
    #: The narrative scene's ``intExt``, when the scene represents one that declares it.
    int_ext: str | None = None
    #: ISO dates (``YYYY-MM-DD``) of the shoot days the scene is scheduled on.
    shoot_dates: tuple[str, ...] = ()
    scene_header: str | None = None


def derived_depiction(
    location_id: str, narrative_location_id: str, shootings: Iterable[SceneShooting]
) -> dict[str, str] | None:
    """The edge metadata the derived ``depicts`` for one pair must carry, or ``None``.

    ``None`` means no production scene connects the pair any more, so a derived edge for
    it must not exist. Otherwise:

    * ``depictionScope`` — the one scope every contributing scene agrees on; ``full`` when
      they disagree (the place stood in for the inside AND the outside); absent when no
      contributing scene states an ``intExt``.
    * ``startDate`` / ``endDate`` — the earliest and latest shoot date across them; both
      absent when none is scheduled yet. They are part of the edge's identity, so a moved
      shoot day yields a NEW edge and the reconciler retires the old one.
    * ``description`` — the scene headers, so the card says which scenes were shot there.

    ``depictionType`` is not set here: the Entity Service stamps it from the endpoint pair
    (``production-location`` or ``production-set`` → ``narrative-location`` ⇒
    ``depiction``) like on every other link.
    """
    contributing = sorted(
        (
            s
            for s in shootings
            if location_id in s.location_ids and narrative_location_id in s.narrative_location_ids
        ),
        key=lambda s: s.production_scene_id,
    )
    if not contributing:
        return None

    metadata: dict[str, str] = {}
    scopes = {SCOPE_BY_INT_EXT[s.int_ext] for s in contributing if s.int_ext in SCOPE_BY_INT_EXT}
    if len(scopes) == 1:
        metadata["depictionScope"] = next(iter(scopes))
    elif scopes:
        metadata["depictionScope"] = "full"

    # Only ISO dates: a shoot day whose `date` is free text ("Day 1") would otherwise become
    # an edge period the contract refuses (and that no timeline can place).
    dates = sorted(d for s in contributing for d in s.shoot_dates if d and is_iso_date(d))
    if dates:
        metadata["startDate"] = dates[0]
        metadata["endDate"] = dates[-1]

    headers = sorted(
        {s.scene_header.strip() for s in contributing if (s.scene_header or "").strip()}
    )
    if headers:
        shown = headers[:_DESCRIPTION_HEADERS]
        rest = len(headers) - len(shown)
        metadata["description"] = "; ".join(shown) + (f" (+{rest} more)" if rest else "")
    return metadata


def pairs_of(shooting: SceneShooting) -> set[tuple[str, str]]:
    """Every (place, narrative-location) pair a production scene connects."""
    return {
        (location_id, narrative_location_id)
        for location_id in shooting.location_ids
        for narrative_location_id in shooting.narrative_location_ids
    }
