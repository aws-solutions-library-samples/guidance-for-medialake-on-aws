"""A parsed screenplay as OMC-JSON v2.8 — the requests the Entity Service import reads.

The narrative graph is written through ``POST /entities/import/omc`` rather than one
entity call at a time, because that route already owns everything a writer must get
right: identity (an object's id derives from its identifier, so re-parsing a revised
draft converges instead of duplicating), type and contract checks, and a report of what
landed. One path for every producer of story data, whether it is a production system's
export or this parser.

Identity. Every identifier is in :data:`SCOPE` and is anchored on the production the
script belongs to when one is named (else on the script asset), so a second draft of
the same production lands on the same scenes, characters and story places:

* scene — ``{anchor}/scn/{scene number}`` (``ord-{n}`` when the script numbers nothing,
  which a revised draft that inserts a scene will renumber — the reason productions lock
  scene numbers);
* character — ``{anchor}/chr/{slug of the cue}``, extensions (``V.O.``) removed;
* story place — ``{anchor}/nloc/{slug of the heading's place}``, the part before the first
  `` - `` (``LANTERN HOUSE``, not ``LANTERN HOUSE - KITCHEN``): one house, whichever room.

The production itself is named by its Media Lake id in the reserved ``medialake`` scope,
which the import resolves and never mints.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from screenplay_formats import Scene, Screenplay, display_name

SCHEMA_VERSION = "https://movielabs.com/omc/json/schema/v2.8"

#: The naming authority for every identifier this parser writes.
SCOPE = "medialake-screenplay"

#: The import's reserved scope for an existing entity named by id.
MEDIALAKE_SCOPE = "medialake"

#: Per-request ceilings, under the route's (250 objects, 500 links), so a batch never
#: trips them however a scene's cast is shaped.
BATCH_MAX_OBJECTS = 200
BATCH_MAX_LINKS = 400

#: How much of a scene's first action paragraph becomes its synopsis.
SYNOPSIS_CHARACTERS = 500

_NON_SLUG = re.compile(r"[^a-z0-9]+")


def slug(text: str) -> str:
    """A stable identifier fragment: lower case, runs of anything else as one ``-``."""
    value = _NON_SLUG.sub("-", text.lower()).strip("-")
    return value[:120] or "unnamed"


@dataclass(frozen=True)
class SceneIdentity:
    """The identifier values one scene and the things it names are written under."""

    scene: str
    characters: dict[str, str]
    location: str | None


@dataclass
class ImportPlan:
    """The import requests for one screenplay, and every scene's identity."""

    batches: list[list[dict[str, Any]]] = field(default_factory=list)
    identities: dict[int, SceneIdentity] = field(default_factory=dict)


def identifier(value: str, scope: str = SCOPE) -> list[dict[str, str]]:
    return [{"identifierScope": scope, "identifierValue": value}]


def scene_identities(screenplay: Screenplay, *, anchor: str) -> dict[int, SceneIdentity]:
    """Each scene's identifier values, keyed by its ordinal."""
    used: set[str] = set()
    out: dict[int, SceneIdentity] = {}
    for scene in screenplay.scenes:
        base = scene.number or f"ord-{scene.ordinal}"
        # Two scenes numbered alike is an authoring slip; the second keeps its own
        # identity rather than overwriting the first.
        key = base if base not in used else f"{base}~{scene.ordinal}"
        used.add(key)
        out[scene.ordinal] = SceneIdentity(
            scene=f"{anchor}/scn/{key}",
            characters={c: f"{anchor}/chr/{slug(c)}" for c in scene.characters},
            location=f"{anchor}/nloc/{slug(scene.location)}" if scene.location else None,
        )
    return out


def plan_requests(
    screenplay: Screenplay, *, anchor: str, production_entity_id: str | None
) -> ImportPlan:
    """Batch the screenplay into import requests that each fit the route's ceilings.

    A batch carries every character and story place its scenes name, even when an
    earlier batch already did: the import converges on the existing entity, and a
    batch that relied on an earlier one's objects could not be re-posted on its own.
    """
    identities = scene_identities(screenplay, anchor=anchor)
    plan = ImportPlan(identities=identities)
    batch_scenes: list[Scene] = []
    batch_objects: set[str] = set()
    batch_links = 0

    def close() -> None:
        if batch_scenes:
            plan.batches.append(
                _batch(batch_scenes, identities, production_entity_id=production_entity_id)
            )
        batch_scenes.clear()
        batch_objects.clear()

    for scene in screenplay.scenes:
        identity = identities[scene.ordinal]
        named = {identity.scene, *identity.characters.values()}
        if identity.location:
            named.add(identity.location)
        links = len(identity.characters) + (1 if identity.location else 0)
        links += 1 if production_entity_id else 0
        if batch_scenes and (
            len(batch_objects | named) + 1 > BATCH_MAX_OBJECTS
            or batch_links + links > BATCH_MAX_LINKS
        ):
            close()
            batch_links = 0
        batch_scenes.append(scene)
        batch_objects.update(named)
        batch_links += links
    close()
    return plan


def _batch(
    scenes: list[Scene],
    identities: dict[int, SceneIdentity],
    *,
    production_entity_id: str | None,
) -> list[dict[str, Any]]:
    characters: dict[str, str] = {}
    locations: dict[str, str] = {}
    objects: list[dict[str, Any]] = []
    for scene in scenes:
        identity = identities[scene.ordinal]
        characters.update({value: cue for cue, value in identity.characters.items()})
        if identity.location and scene.location:
            locations.setdefault(identity.location, scene.location)
        objects.append(_scene_object(scene, identity))
    if production_entity_id:
        objects.insert(
            0,
            {
                "schemaVersion": SCHEMA_VERSION,
                "entityType": "CreativeWork",
                "identifier": identifier(production_entity_id, MEDIALAKE_SCOPE),
                "Context": [
                    {
                        "entityType": "Context",
                        "contextType": "narrative",
                        "has": {
                            "NarrativeScene": [
                                {"identifier": identifier(identities[s.ordinal].scene)}
                                for s in scenes
                            ]
                        },
                    }
                ],
            },
        )
    objects.extend(
        {
            "schemaVersion": SCHEMA_VERSION,
            "entityType": "Character",
            "identifier": identifier(value),
            "characterName": {"fullName": display_name(cue)},
        }
        for value, cue in characters.items()
    )
    objects.extend(
        {
            "schemaVersion": SCHEMA_VERSION,
            "entityType": "NarrativeLocation",
            "identifier": identifier(value),
            "name": display_name(place),
        }
        for value, place in locations.items()
    )
    return objects


def _scene_object(scene: Scene, identity: SceneIdentity) -> dict[str, Any]:
    obj: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "entityType": "NarrativeScene",
        "identifier": identifier(identity.scene),
        "sceneName": {"fullName": display_name(scene.setting or scene.heading)},
        # ONE string: the heading as written is the fact, and the import reads its
        # INT/EXT and time of day off it.
        "slugline": scene.heading,
    }
    if scene.number:
        obj["sceneNumber"] = scene.number
    if scene.action:
        synopsis = scene.action[0]
        if len(synopsis) > SYNOPSIS_CHARACTERS:
            synopsis = synopsis[: SYNOPSIS_CHARACTERS - 1].rstrip() + "…"
        obj["description"] = synopsis
    features: dict[str, Any] = {}
    if identity.characters:
        features["Character"] = [
            {"identifier": identifier(v)} for v in identity.characters.values()
        ]
    if identity.location:
        features["NarrativeLocation"] = [{"identifier": identifier(identity.location)}]
    if features:
        obj["Context"] = [
            {"entityType": "Context", "contextType": "narrative", "features": features}
        ]
    return obj
