"""The plan a graph search runs (``POST /search/graph``).

A plan is a small, declarative description of a multi-hop question, so the assistant
states WHAT it wants and the server decides how to read it within bounded cost:

.. code-block:: json

    {
      "entities": [
        {"as": "calloway", "name": "Edmund Calloway", "type": "person"},
        {"as": "ashby", "name": "Warren Ashby", "type": "person"}
      ],
      "hops": [
        {"as": "orgs", "from": "calloway", "relationship": ["affiliated-with"],
         "direction": "out", "toType": "organization"}
      ],
      "assets": {"withAll": ["calloway", "ashby"]},
      "segments": {"withAll": ["calloway", "ashby"], "evidence": ["speaker", "mention"]},
      "groupBy": {"type": "location"},
      "limit": 20
    }

``entities`` name the starting sets (by ``name`` and optional ``type``, or by ``ids``).
``hops`` derive new sets by following relationship types from an earlier set.
``assets`` keeps the assets linked to every set in ``withAll`` (or any in ``withAny``);
``segments`` keeps the moments where those sets co-occur, optionally by evidence kind;
``groupBy`` groups what was found by the entities of a type that co-occur with it (the
locations where both people are). Every step is optional except at least one of
``assets``, ``segments`` and ``hops``: a plan with only hops answers a question about the
entities themselves ("who is Kenji Mori affiliated with").

Parsing is pure and strict: an unknown key, an undefined set alias or a value past a
limit is a :class:`PlanError` naming the field, never a silently smaller query.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

MAX_ENTITY_SETS = 6
MAX_HOPS = 3
MAX_IDS_PER_SET = 50
MAX_RELATIONSHIP_TYPES = 10
DEFAULT_LIMIT = 20
MAX_LIMIT = 50
MAX_SEGMENTS = 200
DEFAULT_SEGMENTS = 50

EVIDENCE_KINDS = ("appearance", "speaker", "mention")
DIRECTIONS = ("out", "in", "any")

_ALIAS = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class PlanError(ValueError):
    """The plan is invalid. ``field`` is the JSON path of the offending value."""

    def __init__(self, message: str, field: str) -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class EntityStep:
    alias: str
    name: str | None = None
    entity_type: str | None = None
    ids: tuple[str, ...] = ()
    #: Also include entities that look like other records of the same one ("Whitcombe" and
    #: "Garrett Whitcombe"). Off by default: they are reported as ``similar`` either way.
    include_similar: bool = False


@dataclass(frozen=True)
class HopStep:
    alias: str
    source: str
    relationships: tuple[str, ...] = ()
    direction: str = "any"
    to_type: str | None = None


@dataclass(frozen=True)
class SetSelection:
    """``withAll`` (intersection) or ``withAny`` (union) of set aliases, or both.

    With both, ``aliases`` is the ``withAll`` list (``require_all`` true) and ``also_any``
    the ``withAny`` list: every ``withAll`` set and at least one ``withAny`` set, such as
    "this person, with either interviewer".
    """

    aliases: tuple[str, ...]
    require_all: bool
    also_any: tuple[str, ...] = ()

    @property
    def every_alias(self) -> tuple[str, ...]:
        return self.aliases + self.also_any


@dataclass(frozen=True)
class SegmentStep:
    selection: SetSelection
    evidence: tuple[str, ...] = EVIDENCE_KINDS
    limit: int = DEFAULT_SEGMENTS


@dataclass(frozen=True)
class GraphPlan:
    entities: tuple[EntityStep, ...]
    hops: tuple[HopStep, ...] = ()
    assets: SetSelection | None = None
    segments: SegmentStep | None = None
    group_by_type: str | None = None
    limit: int = DEFAULT_LIMIT
    aliases: tuple[str, ...] = field(default=())


def _mapping(raw: Any, path: str, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PlanError("must be an object", path)
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise PlanError(f"unknown key(s): {', '.join(unknown)}", f"{path}.{unknown[0]}")
    return raw


def _alias(raw: Any, path: str) -> str:
    if not isinstance(raw, str) or not _ALIAS.match(raw):
        raise PlanError("must be a short name: a letter, then letters, digits, - or _", path)
    return raw


def _slug(raw: Any, path: str) -> str:
    if not isinstance(raw, str) or not _SLUG.match(raw):
        raise PlanError("must be a type id such as person or has-participant", path)
    return raw


def _string_list(raw: Any, path: str, *, maximum: int, item) -> tuple[str, ...]:
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise PlanError("must be a non-empty list", path)
    if len(raw) > maximum:
        raise PlanError(f"at most {maximum} values", path)
    return tuple(dict.fromkeys(item(v, f"{path}[{i}]") for i, v in enumerate(raw)))


def _bounded_int(raw: Any, path: str, *, default: int, maximum: int) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise PlanError("must be a positive integer", path)
    if raw > maximum:
        raise PlanError(f"must be at most {maximum}", path)
    return raw


def _selection(raw: Any, path: str, known: set[str]) -> SetSelection:
    body = _mapping(raw, path, {"withAll", "withAny", "evidence", "limit"})
    if "withAll" not in body and "withAny" not in body:
        raise PlanError("give withAll, withAny or both", path)
    lists: dict[str, tuple[str, ...]] = {}
    for key in ("withAll", "withAny"):
        if key not in body:
            continue
        aliases = _string_list(body[key], f"{path}.{key}", maximum=MAX_ENTITY_SETS, item=_alias)
        for i, alias in enumerate(aliases):
            if alias not in known:
                raise PlanError(
                    f"set {alias!r} is not defined by entities or hops", f"{path}.{key}[{i}]"
                )
        lists[key] = aliases
    if "withAll" in lists and "withAny" in lists:
        both = set(lists["withAll"]) & set(lists["withAny"])
        if both:
            raise PlanError(f"set {sorted(both)[0]!r} is in both withAll and withAny", path)
        return SetSelection(lists["withAll"], True, lists["withAny"])
    if "withAll" in lists:
        return SetSelection(lists["withAll"], True)
    return SetSelection(lists["withAny"], False)


def parse_plan(raw: Any) -> GraphPlan:
    """Validate a request body into a :class:`GraphPlan`."""
    body = _mapping(raw, "$", {"entities", "hops", "assets", "segments", "groupBy", "limit"})

    raw_entities = body.get("entities")
    if not isinstance(raw_entities, list) or not raw_entities:
        raise PlanError("name at least one entity set", "$.entities")
    if len(raw_entities) > MAX_ENTITY_SETS:
        raise PlanError(f"at most {MAX_ENTITY_SETS} entity sets", "$.entities")

    known: list[str] = []

    def define(alias: str, path: str) -> None:
        if alias in known:
            raise PlanError(f"set {alias!r} is defined twice", path)
        known.append(alias)

    entities: list[EntityStep] = []
    for i, item in enumerate(raw_entities):
        path = f"$.entities[{i}]"
        step = _mapping(item, path, {"as", "name", "type", "ids", "includeSimilar"})
        alias = _alias(step.get("as"), f"{path}.as")
        name = step.get("name")
        ids = step.get("ids")
        if (name is None) == (ids is None):
            raise PlanError("give exactly one of name or ids", path)
        if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 200):
            raise PlanError("must be a non-empty name of at most 200 characters", f"{path}.name")
        entity_type = _slug(step["type"], f"{path}.type") if step.get("type") is not None else None
        id_list = (
            _string_list(ids, f"{path}.ids", maximum=MAX_IDS_PER_SET, item=_slug)
            if ids is not None
            else ()
        )
        include_similar = step.get("includeSimilar", False)
        if not isinstance(include_similar, bool):
            raise PlanError("must be true or false", f"{path}.includeSimilar")
        if include_similar and name is None:
            raise PlanError(
                "needs a name: similar names are found from it", f"{path}.includeSimilar"
            )
        define(alias, f"{path}.as")
        entities.append(
            EntityStep(alias, name.strip() if name else None, entity_type, id_list, include_similar)
        )

    raw_hops = body.get("hops") or []
    if not isinstance(raw_hops, list):
        raise PlanError("must be a list", "$.hops")
    if len(raw_hops) > MAX_HOPS:
        raise PlanError(f"at most {MAX_HOPS} hops", "$.hops")
    hops: list[HopStep] = []
    for i, item in enumerate(raw_hops):
        path = f"$.hops[{i}]"
        step = _mapping(item, path, {"as", "from", "relationship", "direction", "toType"})
        alias = _alias(step.get("as"), f"{path}.as")
        source = _alias(step.get("from"), f"{path}.from")
        if source not in known:
            raise PlanError(f"set {source!r} is not defined before this hop", f"{path}.from")
        relationships = (
            _string_list(
                step["relationship"],
                f"{path}.relationship",
                maximum=MAX_RELATIONSHIP_TYPES,
                item=_slug,
            )
            if step.get("relationship") is not None
            else ()
        )
        direction = step.get("direction", "any")
        if direction not in DIRECTIONS:
            raise PlanError(f"must be one of {', '.join(DIRECTIONS)}", f"{path}.direction")
        to_type = (
            _slug(step["toType"], f"{path}.toType") if step.get("toType") is not None else None
        )
        if not relationships and to_type is None:
            raise PlanError("name a relationship or a toType, or the hop reaches everything", path)
        define(alias, f"{path}.as")
        hops.append(HopStep(alias, source, relationships, direction, to_type))

    known_set = set(known)
    assets = None
    if body.get("assets") is not None:
        raw_assets = body["assets"]
        if isinstance(raw_assets, dict) and ({"evidence", "limit"} & set(raw_assets)):
            bad = sorted({"evidence", "limit"} & set(raw_assets))[0]
            raise PlanError(f"unknown key(s): {bad}", f"$.assets.{bad}")
        assets = _selection(raw_assets, "$.assets", known_set)

    segments = None
    if body.get("segments") is not None:
        raw_segments = body["segments"]
        selection = _selection(raw_segments, "$.segments", known_set)
        evidence = (
            _string_list(
                raw_segments["evidence"],
                "$.segments.evidence",
                maximum=len(EVIDENCE_KINDS),
                item=_kind,
            )
            if raw_segments.get("evidence") is not None
            else EVIDENCE_KINDS
        )
        segments = SegmentStep(
            selection,
            evidence,
            _bounded_int(
                raw_segments.get("limit"),
                "$.segments.limit",
                default=DEFAULT_SEGMENTS,
                maximum=MAX_SEGMENTS,
            ),
        )

    if assets is None and segments is None and not hops:
        raise PlanError("ask for assets, segments or both, or follow a hop", "$")

    group_by_type = None
    if body.get("groupBy") is not None:
        group = _mapping(body["groupBy"], "$.groupBy", {"type"})
        group_by_type = _slug(group.get("type"), "$.groupBy.type")

    return GraphPlan(
        entities=tuple(entities),
        hops=tuple(hops),
        assets=assets,
        segments=segments,
        group_by_type=group_by_type,
        limit=_bounded_int(body.get("limit"), "$.limit", default=DEFAULT_LIMIT, maximum=MAX_LIMIT),
        aliases=tuple(known),
    )


def _kind(raw: Any, path: str) -> str:
    if raw not in EVIDENCE_KINDS:
        raise PlanError(f"must be one of {', '.join(EVIDENCE_KINDS)}", path)
    return str(raw)
