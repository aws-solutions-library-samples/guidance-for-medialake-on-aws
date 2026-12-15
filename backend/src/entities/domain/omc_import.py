"""OMC-JSON v2.8 → the entity graph: an import PLAN, computed without I/O.

MovieLabs' Ontology for Media Creation has a JSON serialisation (OMC-JSON) that
production systems export: one array of objects per class (``allCharacters.json``,
``allNarrativeScenes.json`` …), each object saying what it is (``entityType``), how
other systems know it (``identifier[]``), and how it relates to other objects through
``Context`` blocks and ``Depiction`` objects. This module turns such a payload into the
entities and typed links the Entity Service would write. ``routes/omc_import.py``
resolves the plan against what the tenant already holds and executes it.

Pure on purpose: every mapping decision is testable without a table, and the one thing
that needs the tenant — "does this identifier already name an entity?" — is a lookup
the route makes once, in a batch, rather than a read scattered through the mapping.

How an object becomes an entity
-------------------------------

- **Identity is the identifier, not the name.** Every identifier an occurrence lists
  names the same thing, so occurrences are unioned by identifier and one group is one
  entity. The mint key is ``omc:{scope}:{value}`` of the group's FIRST identifier, in
  the order the exporting system wrote them; the entity id is derived from it, so a
  re-import converges on the entity the first import minted instead of duplicating it.
- **Fields come from the top-level occurrence**, else from the first embedded one that
  carries fields. A bare reference (``{"identifier": [...]}``) contributes none.
- **What gets minted:** every top-level object of a mapped class, and every embedded
  object of a mapped class that is an endpoint of a mapped relationship. An embedded
  object nothing links to (a creative work's contributor list) is not minted: it would
  be an entity with no edge saying why it exists.
- **An existing entity is named by its id** under the reserved ``medialake`` scope
  (:data:`MEDIALAKE_SCOPE`), so a payload can attach to what a curator already made —
  a screenplay's scenes to the feature they belong to.

How a relationship becomes a link
---------------------------------

``CONTEXT_RULES`` names each (holder class, Context key, referenced class) this import
understands and the contract it lands on, in the contract's own direction. OMC states
most relationships from both ends (``features`` on the scene, ``featuresIn`` on the
character); both ends produce the same link, and it is written once. A ``Depiction``
becomes ``depicts`` from the depicter to the depicted. Everything else in the payload is
COUNTED in ``unmapped`` rather than dropped silently, so the report says what this
version did not import.

"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

#: The stamp every 2.x export carries. The property names this mapping reads are stable
#: across the 2.x line, so a newer minor is imported as-is; anything else is imported
#: with a problem recorded, because a payload with an unexpected stamp is usually still
#: OMC-shaped and refusing it would help nobody.
SCHEMA_VERSION_PREFIX = "https://movielabs.com/omc/json/schema/v2."

#: The namespace of every mint key this import derives (``omc:{scope}:{value}``).
MINT_KEY_PREFIX = "omc"

#: The reserved identifier scope that names an EXISTING Media Lake entity by its id
#: (``{"identifierScope": "medialake", "identifierValue": "entity-…"}``). It is how a
#: payload attaches to something already in the tenant — a screenplay's scenes to the
#: feature a curator created by hand — and it is resolved, never minted: an id that
#: names nothing is refused rather than turned into a new entity with that label.
MEDIALAKE_SCOPE = "medialake"

#: ``POST /entities``'s ``mintKey`` ceiling. An identifier too long to fit is refused,
#: never truncated: two truncated keys could converge two different things.
MAX_MINT_KEY_LENGTH = 512

#: ``POST /entities``'s ``name`` ceiling.
MAX_NAME_LENGTH = 500

#: How deep embedded objects are followed. OMC nests one or two levels in practice
#: (a scene's Context naming characters, a character's Depiction naming a person); the
#: bound only exists so a pathological payload cannot recurse without end.
MAX_DEPTH = 6

#: The OMC classes that become entities, and the entity type each becomes. A
#: ``ProductionLocation`` becomes a ``production-location`` — the production's record of a
#: real place, carrying the address and coordinates of the utility ``Location`` it wraps
#:; never a general ``location``, which OMC-JSON has no class
#: for. A ``Participant`` becomes a ``person`` only when it is one (see
#: :func:`omc_class_of`).
ENTITY_TYPE_FOR_OMC: dict[str, str] = {
    "CreativeWork": "feature",
    "NarrativeScene": "narrative-scene",
    "ProductionScene": "production-scene",
    "NarrativeLocation": "narrative-location",
    "ProductionLocation": "production-location",
    "Character": "character",
    "Participant": "person",
    # Tier 2 (omc-narrative-package 1.1.0). OMC-JSON 2.8 has no
    # ProductionObject, Costume or ProductionSet class — it describes a physical prop or
    # costume as an ``Asset`` by ``functionalType`` — so only the narrative side imports.
    "NarrativeObject": "narrative-object",
    "NarrativeWardrobe": "narrative-wardrobe",
}

#: The contract a ``Depiction`` lands on.
DEPICTS = "depicts"


@dataclass(frozen=True)
class ContextRule:
    """How one OMC Context relationship lands on a contract."""

    relationship_type: str
    #: Whether the object HOLDING the Context is the contract's source. OMC states most
    #: relationships from both ends, and both ends must land on the same link.
    holder_is_source: bool


#: ``(holder class, Context key, referenced class) → contract``. The keys are the ones
#: the MovieLabs example productions use, each with the inverse OMC states it under.
CONTEXT_RULES: dict[tuple[str, str, str], ContextRule] = {
    ("NarrativeScene", "features", "Character"): ContextRule("features-character", True),
    ("Character", "featuresIn", "NarrativeScene"): ContextRule("features-character", False),
    ("NarrativeScene", "features", "NarrativeLocation"): ContextRule("set-in", True),
    ("NarrativeLocation", "featuresIn", "NarrativeScene"): ContextRule("set-in", False),
    ("CreativeWork", "has", "NarrativeScene"): ContextRule("part-of-production", False),
    ("ProductionScene", "for", "NarrativeScene"): ContextRule("represents", True),
    ("ProductionScene", "represents", "NarrativeScene"): ContextRule("represents", True),
    ("ProductionScene", "uses", "ProductionLocation"): ContextRule("uses-location", True),
    ("ProductionLocation", "usedIn", "ProductionScene"): ContextRule("uses-location", False),
    # Tier 2. A scene's objects and wardrobe, and what a character needs: OMC-JSON writes a
    # character's wardrobe and props under the same `needs` / `neededBy` keys, and they land
    # on the two contracts OMC-RDF keeps apart (`isWardrobeFor`, "is needed by character").
    ("NarrativeScene", "features", "NarrativeObject"): ContextRule("features-object", True),
    ("NarrativeObject", "featuresIn", "NarrativeScene"): ContextRule("features-object", False),
    ("NarrativeScene", "features", "NarrativeWardrobe"): ContextRule("features-wardrobe", True),
    ("NarrativeWardrobe", "featuresIn", "NarrativeScene"): ContextRule("features-wardrobe", False),
    ("NarrativeWardrobe", "neededBy", "Character"): ContextRule("wardrobe-for", True),
    ("Character", "needs", "NarrativeWardrobe"): ContextRule("wardrobe-for", False),
    ("NarrativeObject", "neededBy", "Character"): ContextRule("needed-by", True),
    ("Character", "needs", "NarrativeObject"): ContextRule("needed-by", False),
}

#: Classes a Depiction is OF — an embedded Depiction on one of these names its depicter.
_DEPICTED_CLASSES = frozenset(
    {"Character", "NarrativeLocation", "NarrativeProp", "NarrativeObject", "NarrativeWardrobe"}
)

#: Classes a Depiction is BY — an embedded Depiction on one of these names what it
#: depicts. ``Participant/<kind>`` (an organisation, a service) counts too.
_DEPICTER_CLASSES = frozenset(
    {"Participant", "ProductionLocation", "ProductionSet", "ProductionProp"}
)

#: Context keys that describe the Context itself rather than relate anything.
_CONTEXT_META_KEYS = frozenset(
    {
        "schemaVersion",
        "entityType",
        "identifier",
        "contextType",
        "name",
        "description",
        "customData",
    }
)

#: The keys a bare reference is made of. An embedded object with any other key carries
#: fields of its own (``Context`` and ``Depiction`` relate it; they describe nothing).
_REFERENCE_KEYS = frozenset({"schemaVersion", "entityType", "identifier", "Context", "Depiction"})

#: A creative work's title of this type is what the production called it before
#: release; any other title is preferred as the entity's name.
_WORKING_TITLE = "working"

#: Heading spellings → the catalog's ``intExt`` vocabulary (schema ``catalog._INT_EXT``).
#: Keys are upper-cased with whitespace and full stops removed, so ``Int./Ext.`` is
#: ``INT/EXT``.
_INT_EXT_SPELLINGS: dict[str, str] = {
    "INT": "INT",
    "INTERIOR": "INT",
    "EXT": "EXT",
    "EXTERIOR": "EXT",
    "INT/EXT": "INT-EXT",
    "EXT/INT": "INT-EXT",
    "INT-EXT": "INT-EXT",
    "EXT-INT": "INT-EXT",
    "I/E": "INT-EXT",
    "E/I": "INT-EXT",
    "EST": "EST",
    "ESTABLISHING": "EST",
}

#: The catalog's ``timeOfDay`` vocabulary (schema ``catalog._TIME_OF_DAY``) and the
#: spellings that mean one of its values. Anything else is left unset with a warning:
#: the facet is closed, and a guess would put a scene in the wrong bucket.
_TIME_OF_DAY: tuple[str, ...] = (
    "DAY",
    "NIGHT",
    "DAWN",
    "DUSK",
    "MORNING",
    "EVENING",
    "CONTINUOUS",
    "LATER",
)
_TIME_OF_DAY_SPELLINGS: dict[str, str] = {
    **{value: value for value in _TIME_OF_DAY},
    "CONT": "CONTINUOUS",
    "CONTINUOUS ACTION": "CONTINUOUS",
    "MOMENTS LATER": "LATER",
    "SUNRISE": "DAWN",
    "SUNSET": "DUSK",
}

#: The Context/slugline entry titles OMC uses for a heading's two closed parts.
_INT_EXT_TITLES = frozenset({"INT/EXT", "INTEXT", "INT-EXT", "INTERIOR/EXTERIOR"})
_TIME_TITLES = frozenset({"TIME", "TIMEOFDAY", "TIME OF DAY", "TOD"})

#: OMC-JSON ``NarrativeObject.narrativeType`` (its RDF subclass) → the catalog's closed
#: ``objectType`` (schema ``catalog._OBJECT_TYPES``). Total over OMC-JSON 2.8's enum.
_OBJECT_TYPE_BY_NARRATIVE_TYPE: dict[str, str] = {
    "narrativeObject": "object",
    "narrativeProp": "prop",
    "narrativeSetDressing": "set-dressing",
    "narrativeVehicle": "vehicle",
    "narrativeGreenery": "greenery",
}

#: What an unstated ``narrativeType`` means: OMC-JSON's declared default.
_DEFAULT_NARRATIVE_OBJECT_TYPE = "narrativeObject"

#: ``P[nD]T[nH][nM][nS]`` — the ISO 8601 durations OMC's ``approximateLength`` carries.
_DURATION = re.compile(
    r"^P(?:(?P<days>\d+(?:\.\d+)?)D)?"
    r"(?:T(?:(?P<hours>\d+(?:\.\d+)?)H)?(?:(?P<minutes>\d+(?:\.\d+)?)M)?"
    r"(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?$"
)

#: A scene heading written as one line (``INT. LANTERN HOUSE - KITCHEN - DAY``): the
#: INT/EXT token, then the rest. A slugline arrives this way from a screenplay parse,
#: where the heading as written is the fact and its parts are derived from it.
_HEADING = re.compile(
    r"^\s*(?P<int_ext>INT\.?\s*/\s*EXT|EXT\.?\s*/\s*INT|I\s*/\s*E|INT|EXT|EST)\b\.?\s*(?P<rest>.*)$",
    re.IGNORECASE,
)

#: The separator between a heading's setting and its time of day (`` - `` or an en dash).
_HEADING_PARTS = re.compile(r"\s+[-–]\s+")

#: An ISO 3166-1 alpha-2 code, which is what OMC's ``address.country`` holds.
_COUNTRY_CODE = re.compile(r"^[A-Za-z]{2}$")

#: ``(identifierScope, identifierValue)``.
Identifier = tuple[str, str]


def mint_key_for(identifier: Identifier) -> str:
    """The ``POST /entities`` mint key one OMC identifier derives."""
    scope, value = identifier
    return f"{MINT_KEY_PREFIX}:{scope}:{value}"


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Problem:
    """Something in the payload that could not be read as written."""

    path: str
    message: str


@dataclass(frozen=True)
class PlannedEntity:
    """One entity the payload describes, ready for ``POST /entities``."""

    key: Identifier
    identifiers: tuple[Identifier, ...]
    omc_class: str
    entity_type_id: str
    name: str
    aliases: tuple[str, ...]
    external_ids: dict[str, str]
    metadata: dict[str, Any]
    #: Where its fields were read from (a payload path).
    source_path: str
    warnings: tuple[str, ...] = ()

    @property
    def mint_key(self) -> str:
        return mint_key_for(self.key)


@dataclass(frozen=True)
class PlannedReference:
    """A link endpoint the payload names but does not describe.

    Resolved against the tenant by its identifiers; an earlier import (or a later one)
    is how such a thing comes to exist.
    """

    key: Identifier
    identifiers: tuple[Identifier, ...]
    omc_class: str | None


@dataclass(frozen=True)
class PlannedLink:
    """One typed link, endpoints named by group key (an entity's or a reference's)."""

    relationship_type: str
    source: Identifier
    target: Identifier
    metadata: dict[str, Any]
    #: Where the relationship was stated (the first statement, when OMC states both ends).
    path: str
    #: A Depiction's own ``depictionType``. Not written — the contract stamps it from the
    #: endpoint pair — but compared, so a payload that disagrees is reported.
    omc_depiction_type: str | None = None


@dataclass(frozen=True)
class SkippedLink:
    """A relationship the payload states that this import cannot write, and why."""

    relationship_type: str
    source: Identifier
    target: Identifier
    path: str
    reason: str


@dataclass
class ImportPlan:
    """Everything one payload would write, before the tenant is consulted."""

    objects: int
    entities: list[PlannedEntity] = field(default_factory=list)
    references: list[PlannedReference] = field(default_factory=list)
    links: list[PlannedLink] = field(default_factory=list)
    skipped_links: list[SkippedLink] = field(default_factory=list)
    #: ``what → count``: top-level classes (``NarrativeStyling``) and Context
    #: relationships (``NarrativeScene.features.SpecialAction``) not imported.
    unmapped: dict[str, int] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)


def plan_import(objects: list[Any]) -> ImportPlan:
    """Plan the import of one OMC-JSON payload (its top-level objects, in order)."""
    planner = _Planner()
    for index, obj in enumerate(objects):
        planner.top_level(obj, f"[{index}]")
    return planner.finish(len(objects))


# ---------------------------------------------------------------------------
# Reading the payload
# ---------------------------------------------------------------------------


@dataclass
class _Occurrence:
    """One place in the payload where an object appears."""

    identifiers: list[Identifier]
    omc_class: str | None
    #: The object, when this occurrence describes it rather than merely refers to it.
    body: dict[str, Any] | None
    top_level: bool
    path: str


@dataclass
class _Assertion:
    """One stated relationship, endpoints named by any identifier of their group."""

    relationship_type: str
    source: Identifier
    target: Identifier
    metadata: dict[str, Any]
    path: str
    omc_depiction_type: str | None = None


@dataclass
class _Group:
    """Every occurrence of one thing, however many identifiers name it."""

    identifiers: list[Identifier] = field(default_factory=list)
    occurrences: list[_Occurrence] = field(default_factory=list)

    @property
    def top_level(self) -> bool:
        return any(o.top_level for o in self.occurrences)

    @property
    def body_occurrence(self) -> _Occurrence | None:
        described = [o for o in self.occurrences if o.body is not None]
        top = [o for o in described if o.top_level]
        return (top or described or [None])[0]

    @property
    def key(self) -> Identifier:
        source = self.body_occurrence or self.occurrences[0]
        return source.identifiers[0]

    def classes(self) -> list[str]:
        """The classes the describing occurrences declare, top-level first, distinct."""
        described = sorted(
            (o for o in self.occurrences if o.body is not None and o.omc_class),
            key=lambda o: not o.top_level,
        )
        named = [o.omc_class for o in described] or [
            o.omc_class for o in self.occurrences if o.omc_class
        ]
        return list(dict.fromkeys(c for c in named if c))


class _Identities:
    """Union-find over identifiers: every identifier one occurrence lists is one thing."""

    def __init__(self) -> None:
        self._parent: dict[Identifier, Identifier] = {}

    def add(self, identifiers: list[Identifier]) -> None:
        for identifier in identifiers:
            self._parent.setdefault(identifier, identifier)
        for first, second in zip(identifiers, identifiers[1:], strict=False):
            self._union(first, second)

    def find(self, identifier: Identifier) -> Identifier:
        root = identifier
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[identifier] != root:  # path compression
            self._parent[identifier], identifier = root, self._parent[identifier]
        return root

    def _union(self, first: Identifier, second: Identifier) -> None:
        a, b = self.find(first), self.find(second)
        if a != b:
            self._parent[b] = a


class _Planner:
    def __init__(self) -> None:
        self._occurrences: list[_Occurrence] = []
        self._assertions: list[_Assertion] = []
        self._identities = _Identities()
        self._unmapped: dict[str, int] = {}
        self._problems: list[Problem] = []
        self._versions_reported: set[str] = set()

    # --- walking -----------------------------------------------------------

    def top_level(self, obj: Any, path: str) -> None:
        if not isinstance(obj, dict):
            self._problem(path, "is not an OMC object — skipped")
            return
        self._check_schema_version(obj, path)
        declared = _text(obj.get("entityType"))
        if declared is None:
            self._problem(path, "has no entityType — skipped")
            return
        if declared == "Depiction":
            self._depiction(obj, holder=None, holder_class=None, path=path, depth=0)
            return
        if declared == "Context":
            # A free-standing Context relates things without saying whose context it
            # is; every mapped relationship is read from the object that holds it.
            self._count("Context")
            return
        self._walk(obj, path=path, top_level=True, inferred=None, depth=0)

    def _walk(
        self, obj: Any, *, path: str, top_level: bool, inferred: str | None, depth: int
    ) -> Identifier | None:
        """Record one occurrence and everything it relates; return its first identifier."""
        if not isinstance(obj, dict):
            self._problem(path, "is not an OMC object — skipped")
            return None
        if depth > MAX_DEPTH:
            self._problem(path, f"is nested more than {MAX_DEPTH} levels deep — not read")
            return None
        omc_class = omc_class_of(obj, inferred)
        identifiers = _identifiers(obj)
        if not identifiers:
            self._problem(
                path,
                f"{omc_class or 'object'} has no identifier, so a re-import could not "
                "find what this one wrote — skipped",
            )
            return None
        described = top_level or any(key not in _REFERENCE_KEYS for key in obj)
        self._occurrences.append(
            _Occurrence(identifiers, omc_class, obj if described else None, top_level, path)
        )
        self._identities.add(identifiers)
        holder = identifiers[0]
        for index, context in enumerate(_as_list(obj.get("Context"))):
            self._context(
                context,
                holder=holder,
                holder_class=omc_class,
                path=f"{path}.Context[{index}]",
                depth=depth,
            )
        for index, depiction in enumerate(_as_list(obj.get("Depiction"))):
            self._depiction(
                depiction,
                holder=holder,
                holder_class=omc_class,
                path=f"{path}.Depiction[{index}]",
                depth=depth + 1,
            )
        return holder

    def _context(
        self, context: Any, *, holder: Identifier, holder_class: str | None, path: str, depth: int
    ) -> None:
        if not isinstance(context, dict):
            self._problem(path, "is not a Context object — skipped")
            return
        for key, value in context.items():
            if key in _CONTEXT_META_KEYS or not isinstance(value, dict):
                continue
            for ref_class, refs in value.items():
                for index, ref in enumerate(_as_list(refs)):
                    ref_path = f"{path}.{key}.{ref_class}[{index}]"
                    ref_key = self._walk(
                        ref, path=ref_path, top_level=False, inferred=ref_class, depth=depth + 1
                    )
                    if ref_key is None:
                        continue
                    rule = CONTEXT_RULES.get((holder_class or "", key, ref_class))
                    if rule is None:
                        self._count(f"{holder_class}.{key}.{ref_class}")
                        continue
                    source, target = (
                        (holder, ref_key) if rule.holder_is_source else (ref_key, holder)
                    )
                    self._assertions.append(
                        _Assertion(rule.relationship_type, source, target, {}, ref_path)
                    )

    def _depiction(
        self,
        depiction: Any,
        *,
        holder: Identifier | None,
        holder_class: str | None,
        path: str,
        depth: int,
    ) -> None:
        if not isinstance(depiction, dict):
            self._problem(path, "is not a Depiction object — skipped")
            return
        depicters = self._depiction_refs(depiction.get("Depicter"), f"{path}.Depicter", depth)
        depicted = self._depiction_refs(depiction.get("Depicts"), f"{path}.Depicts", depth)
        # An embedded Depiction leaves out the end that holds it.
        if holder is not None and not depicted and holder_class in _DEPICTED_CLASSES:
            depicted = [holder]
        if holder is not None and not depicters and _is_depicter_class(holder_class):
            depicters = [holder]
        if not depicters or not depicted:
            self._problem(path, "does not name both a depicter and what it depicts — skipped")
            return
        metadata: dict[str, Any] = {}
        description = _text(depiction.get("description"))
        if description:
            metadata["description"] = description
        depiction_type = _text(depiction.get("depictionType"))
        for source in depicters:
            for target in depicted:
                self._assertions.append(
                    _Assertion(DEPICTS, source, target, dict(metadata), path, depiction_type)
                )

    def _depiction_refs(self, value: Any, path: str, depth: int) -> list[Identifier]:
        keys: list[Identifier] = []
        for index, (inferred, ref) in enumerate(_typed_refs(value)):
            key = self._walk(
                ref, path=f"{path}[{index}]", top_level=False, inferred=inferred, depth=depth + 1
            )
            if key is not None:
                keys.append(key)
        return keys

    # --- planning ----------------------------------------------------------

    def finish(self, object_count: int) -> ImportPlan:
        # The same list, so problems found while planning land in the plan too.
        plan = ImportPlan(objects=object_count, problems=self._problems)
        groups = self._groups()

        def group(identifier: Identifier) -> _Group:
            return groups[self._identities.find(identifier)]

        for item in groups.values():
            classes = item.classes()
            if len(classes) > 1:
                where = item.body_occurrence or item.occurrences[0]
                self._problem(
                    where.path,
                    f"identifier {_label(item.key)} names a {classes[0]} and a "
                    f"{classes[1]}; imported as the {classes[0]}",
                )

        endpoints: set[Identifier] = set()
        planned: dict[tuple[str, Identifier, Identifier], PlannedLink] = {}
        for assertion in self._assertions:
            source, target = group(assertion.source), group(assertion.target)
            if source is target:
                self._problem(assertion.path, "relates an object to itself — skipped")
                continue
            unimported = [
                cls
                for cls in (_class_of(source), _class_of(target))
                if cls is not None and cls not in ENTITY_TYPE_FOR_OMC
            ]
            if unimported:
                plan.skipped_links.append(
                    SkippedLink(
                        assertion.relationship_type,
                        source.key,
                        target.key,
                        assertion.path,
                        f"one end is a {unimported[0]}, which this import does not create",
                    )
                )
                continue
            identity = (assertion.relationship_type, source.key, target.key)
            existing = planned.get(identity)
            if existing is not None:
                # The other end's statement of the same link. Adopt what it adds (a
                # Depiction's description) without letting it overwrite the first.
                merged = {**assertion.metadata, **existing.metadata}
                if merged != existing.metadata:
                    planned[identity] = PlannedLink(
                        existing.relationship_type,
                        existing.source,
                        existing.target,
                        merged,
                        existing.path,
                        existing.omc_depiction_type or assertion.omc_depiction_type,
                    )
                continue
            planned[identity] = PlannedLink(
                assertion.relationship_type,
                source.key,
                target.key,
                dict(assertion.metadata),
                assertion.path,
                assertion.omc_depiction_type,
            )
            endpoints.update((source.key, target.key))

        minted: set[Identifier] = set()
        refused: set[Identifier] = set()
        for item in groups.values():
            omc_class = _class_of(item)
            if omc_class not in ENTITY_TYPE_FOR_OMC:
                if item.top_level:
                    self._count(omc_class or "unknown")
                continue
            occurrence = item.body_occurrence
            if occurrence is None or not (item.top_level or item.key in endpoints):
                continue
            entity = self._entity(item, omc_class, occurrence)
            if entity is None:
                refused.add(item.key)
                continue
            plan.entities.append(entity)
            minted.add(entity.key)

        for link in planned.values():
            if link.source in refused or link.target in refused:
                plan.skipped_links.append(
                    SkippedLink(
                        link.relationship_type,
                        link.source,
                        link.target,
                        link.path,
                        "one end could not be imported (see problems)",
                    )
                )
                continue
            plan.links.append(link)

        linked = {key for link in plan.links for key in (link.source, link.target)}
        for item in groups.values():
            if item.key in linked and item.key not in minted:
                plan.references.append(
                    PlannedReference(item.key, tuple(item.identifiers), _class_of(item))
                )

        plan.unmapped = dict(self._unmapped)
        return plan

    def _groups(self) -> dict[Identifier, _Group]:
        """Occurrences grouped by identity, in the order each thing first appears."""
        groups: dict[Identifier, _Group] = {}
        for occurrence in self._occurrences:
            root = self._identities.find(occurrence.identifiers[0])
            item = groups.setdefault(root, _Group())
            item.occurrences.append(occurrence)
        for item in groups.values():
            ordered = [item.key] + [i for o in item.occurrences for i in o.identifiers]
            item.identifiers = list(dict.fromkeys(ordered))
        return groups

    def _entity(
        self, item: _Group, omc_class: str, occurrence: _Occurrence
    ) -> PlannedEntity | None:
        key = item.key
        if len(mint_key_for(key)) > MAX_MINT_KEY_LENGTH:
            self._problem(
                occurrence.path,
                f"identifier {_label(key)} is longer than a mint key may be "
                f"({MAX_MINT_KEY_LENGTH} characters) — skipped",
            )
            return None
        mapped = _MAPPERS[omc_class](occurrence.body or {})
        warnings = list(mapped.warnings)
        name = mapped.name
        if not name:
            name = f"{omc_class} {key[1]}"
            warnings.append("has no name of its own; named after its identifier")
        if len(name) > MAX_NAME_LENGTH:
            name = name[:MAX_NAME_LENGTH].rstrip()
            warnings.append(f"name shortened to {MAX_NAME_LENGTH} characters")
        external_ids: dict[str, str] = {}
        for scope, value in item.identifiers:
            # One value per scope: ``externalIds`` is keyed by scope. A second value in
            # the same scope is still an identifier the import resolves by.
            external_ids.setdefault(scope, value)
        aliases = tuple(a for a in dict.fromkeys(mapped.aliases) if a and a != name)
        return PlannedEntity(
            key=key,
            identifiers=tuple(item.identifiers),
            omc_class=omc_class,
            entity_type_id=ENTITY_TYPE_FOR_OMC[omc_class],
            name=name,
            aliases=aliases,
            external_ids=external_ids,
            metadata=mapped.metadata,
            source_path=occurrence.path,
            warnings=tuple(warnings),
        )

    # --- bookkeeping -------------------------------------------------------

    def _check_schema_version(self, obj: dict[str, Any], path: str) -> None:
        version = obj.get("schemaVersion")
        if version is None:
            return
        text = version if isinstance(version, str) else repr(version)
        if text.startswith(SCHEMA_VERSION_PREFIX) or text in self._versions_reported:
            return
        self._versions_reported.add(text)
        self._problem(path, f"schemaVersion {text!r} is not OMC-JSON 2.x; read as 2.8")

    def _count(self, what: str) -> None:
        self._unmapped[what] = self._unmapped.get(what, 0) + 1

    def _problem(self, path: str, message: str) -> None:
        self._problems.append(Problem(path, message))


def _class_of(item: _Group) -> str | None:
    classes = item.classes()
    return classes[0] if classes else None


def _label(identifier: Identifier) -> str:
    return f"{identifier[0]}:{identifier[1]}"


# ---------------------------------------------------------------------------
# Field mapping, one function per class
# ---------------------------------------------------------------------------


@dataclass
class _Mapped:
    name: str | None
    aliases: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def put(self, key: str, value: Any) -> None:
        if value is not None and value != "":
            self.metadata[key] = value


def _map_creative_work(body: dict[str, Any]) -> _Mapped:
    titles = [
        (name, (_text(title.get("titleType")) or "").lower())
        for title in _as_list(body.get("creativeWorkTitle"))
        if isinstance(title, dict) and (name := _text(title.get("titleName")))
    ]
    preferred = next((name for name, kind in titles if kind != _WORKING_TITLE), None)
    name = preferred or (titles[0][0] if titles else _text(body.get("name")))
    mapped = _Mapped(name, aliases=[title for title, _kind in titles])
    mapped.put("synopsis", _text(body.get("description")))
    length = body.get("approximateLength")
    minutes = _minutes(length)
    if length is not None and minutes is None:
        mapped.warnings.append(f"approximateLength {length!r} is not an ISO 8601 duration")
    mapped.put("runtimeMinutes", minutes)
    return mapped


def _map_narrative_scene(body: dict[str, Any]) -> _Mapped:
    scene_name = body.get("sceneName")
    full = _full_name(scene_name)
    number = _text(body.get("sceneNumber"))
    mapped = _Mapped(
        full or (f"Scene {number}" if number else None), aliases=_alt_names(scene_name)
    )
    mapped.put("sceneNumber", number)
    mapped.put("sceneName", full)
    mapped.put("synopsis", _text(body.get("description")))
    int_ext, time_of_day, slugline = _heading_parts(body.get("slugline"))
    mapped.put("slugline", slugline)
    if int_ext is not None:
        value = _INT_EXT_SPELLINGS.get(re.sub(r"[\s.]", "", int_ext.upper()))
        if value is None:
            mapped.warnings.append(
                f"INT/EXT {int_ext!r} is not one of INT, EXT, INT-EXT, EST — left unset"
            )
        mapped.put("intExt", value)
    if time_of_day is not None:
        value = _TIME_OF_DAY_SPELLINGS.get(" ".join(time_of_day.upper().split()))
        if value is None:
            mapped.warnings.append(
                f"time of day {time_of_day!r} is not one of {', '.join(_TIME_OF_DAY)} — left unset"
            )
        mapped.put("timeOfDay", value)
    return mapped


def _map_production_scene(body: dict[str, Any]) -> _Mapped:
    scene_name = body.get("sceneName")
    full = _full_name(scene_name)
    header = _text(body.get("sceneHeader"))
    number = _text(body.get("sceneNumber"))
    name = (
        _text(body.get("name"))
        or full
        or header
        or (f"Production scene {number}" if number else None)
    )
    mapped = _Mapped(name, aliases=[*_alt_names(scene_name), *([full] if full else [])])
    mapped.put("sceneHeader", header)
    mapped.put("sceneNumber", number)
    mapped.put("sceneDescriptor", _text(body.get("sceneDescriptor")))
    mapped.put("sceneName", full)
    mapped.put("description", _text(body.get("description")))
    return mapped


def _map_narrative_location(body: dict[str, Any]) -> _Mapped:
    # OMC's Narrative Location name is "the name as given in the Script", which is what
    # ``scriptName`` keeps; ``name`` starts as the same text and is the one a curator
    # renames to the catalogue's canonical label.
    name = _text(body.get("name"))
    mapped = _Mapped(name)
    mapped.put("scriptName", name)
    mapped.put("description", _text(body.get("description")))
    return mapped


def _map_character(body: dict[str, Any]) -> _Mapped:
    character_name = body.get("characterName")
    mapped = _Mapped(
        _full_name(character_name) or _text(body.get("name")), aliases=_alt_names(character_name)
    )
    mapped.put("description", _text(body.get("description")))
    profile = body.get("profile")
    physical = profile.get("physicalCharacteristics") if isinstance(profile, dict) else None
    if isinstance(physical, dict):
        mapped.put("species", _text(physical.get("species")))
    return mapped


def _map_production_location(body: dict[str, Any]) -> _Mapped:
    place = body.get("Location") if isinstance(body.get("Location"), dict) else {}
    address = place.get("address") if isinstance(place.get("address"), dict) else {}
    street = _text(address.get("street"))
    locality = _text(address.get("locality"))
    region = _text(address.get("region"))
    postal_code = _text(address.get("postalCode"))
    country = _text(address.get("country"))
    mapped = _Mapped(_text(body.get("name")) or _text(place.get("name")) or street)
    mapped.put("description", _text(body.get("description")))
    mapped.put("locationType", _text(body.get("locationType")))
    mapped.put(
        "address",
        ", ".join(part for part in (street, locality, region, postal_code, country) if part),
    )
    mapped.put("locality", locality)
    mapped.put("region", region)
    mapped.put("postalCode", postal_code)
    if country and _COUNTRY_CODE.match(country):
        mapped.put("countryCode", country.upper())
    else:
        mapped.put("country", country)
    point, warning = _geo_point(place.get("coordinates"))
    if warning:
        mapped.warnings.append(warning)
    mapped.put("coordinates", point)
    return mapped


def _map_participant(body: dict[str, Any]) -> _Mapped:
    structural = body.get("ParticipantSC")
    person_name = structural.get("personName") if isinstance(structural, dict) else None
    mapped = _Mapped(_text(body.get("name")) or _full_name(person_name))
    mapped.put("description", _text(body.get("description")))
    return mapped


def _map_narrative_object(body: dict[str, Any]) -> _Mapped:
    mapped = _Mapped(_text(body.get("name")))
    mapped.put("description", _text(body.get("description")))
    kind = _text(body.get("narrativeType")) or _DEFAULT_NARRATIVE_OBJECT_TYPE
    object_type = _OBJECT_TYPE_BY_NARRATIVE_TYPE.get(kind)
    if object_type is None:
        mapped.warnings.append(
            f"narrativeType {kind!r} is not one of "
            f"{', '.join(_OBJECT_TYPE_BY_NARRATIVE_TYPE)} — objectType left unset"
        )
    mapped.put("objectType", object_type)
    # OMC types quantity as a string or a number; the catalog field is an integer, so a
    # count written as text ("12") is read and anything else ("a dozen") is reported.
    quantity = body.get("quantity")
    count = _whole_number(quantity)
    if count is None and _text(quantity) is not None:
        mapped.warnings.append(f"quantity {quantity!r} is not a whole number — left unset")
    mapped.put("quantity", count)
    mapped.put("size", _text(body.get("size")))
    return mapped


def _map_narrative_wardrobe(body: dict[str, Any]) -> _Mapped:
    mapped = _Mapped(_text(body.get("name")))
    mapped.put("description", _text(body.get("description")))
    return mapped


_MAPPERS = {
    "CreativeWork": _map_creative_work,
    "NarrativeScene": _map_narrative_scene,
    "ProductionScene": _map_production_scene,
    "NarrativeLocation": _map_narrative_location,
    "ProductionLocation": _map_production_location,
    "Character": _map_character,
    "Participant": _map_participant,
    "NarrativeObject": _map_narrative_object,
    "NarrativeWardrobe": _map_narrative_wardrobe,
}


# ---------------------------------------------------------------------------
# Value readers
# ---------------------------------------------------------------------------


def omc_class_of(obj: dict[str, Any], inferred: str | None) -> str | None:
    """The object's OMC class: its own ``entityType``, else the key it was found under.

    A Participant that declares itself something other than a person (an organisation,
    a service) is reported as ``Participant/<kind>`` so it is never minted as a person.
    """
    declared = _text(obj.get("entityType")) or inferred
    if declared == "Participant":
        structural = obj.get("ParticipantSC")
        kind = _text(structural.get("entityType")) if isinstance(structural, dict) else None
        if kind and kind.lower() != "person":
            return f"Participant/{kind}"
    return declared


def _is_depicter_class(omc_class: str | None) -> bool:
    return bool(omc_class) and (
        omc_class in _DEPICTER_CLASSES or omc_class.startswith("Participant/")
    )


def _identifiers(obj: dict[str, Any]) -> list[Identifier]:
    out: list[Identifier] = []
    for raw in _as_list(obj.get("identifier")):
        if not isinstance(raw, dict):
            continue
        scope = _text(raw.get("identifierScope"))
        value = _text(raw.get("identifierValue"))
        if scope and value and (scope, value) not in out:
            out.append((scope, value))
    return out


def _typed_refs(value: Any) -> Iterator[tuple[str | None, Any]]:
    """References in a Depicter/Depicts slot, with the class each was found under.

    OMC writes the slot as a bare reference, a list of them, or a Context-style
    ``{Class: [refs]}`` map; all three are read.
    """
    if isinstance(value, list):
        for item in value:
            yield from _typed_refs(item)
    elif isinstance(value, dict):
        if "identifier" in value:
            yield _text(value.get("entityType")), value
        else:
            for omc_class, refs in value.items():
                for ref in _as_list(refs):
                    yield omc_class, ref


def _heading_parts(raw: Any) -> tuple[str | None, str | None, str | None]:
    """``(INT/EXT text, time-of-day text, heading as written)`` from a slugline.

    OMC-JSON writes the slugline as titled parts (``[{title: "INT/EXT", text: "EXT"},
    {title: "time", text: "DAY"}]``); the heading as written is then those texts in
    order — what the export said, not a heading reconstructed in a format it never used.
    A slugline given as ONE string (a screenplay parse) is the heading as written, and
    its INT/EXT token and trailing time of day are read off it; a last part that is not
    a time of day stays part of the setting.
    """
    if isinstance(raw, str):
        text = raw.strip() or None
        if text is None:
            return None, None, None
        match = _HEADING.match(text)
        if match is None:
            return None, None, text
        parts = _HEADING_PARTS.split(match.group("rest").strip())
        # A parenthetical qualifies the time (``DAY (FLASHBACK)``) without changing it.
        last = re.sub(r"\([^)]*\)", " ", parts[-1]).strip() if len(parts) > 1 else ""
        time_of_day = last if " ".join(last.upper().split()) in _TIME_OF_DAY_SPELLINGS else None
        return match.group("int_ext"), time_of_day, text
    entries = [entry for entry in _as_list(raw) if isinstance(entry, dict)]

    def part(titles: frozenset[str]) -> str | None:
        for entry in entries:
            title = (_text(entry.get("title")) or "").upper()
            if title in titles or title.replace(" ", "") in titles:
                return _text(entry.get("text"))
        return None

    texts = [text for entry in entries if (text := _text(entry.get("text")))]
    return part(_INT_EXT_TITLES), part(_TIME_TITLES), (" - ".join(texts) or None)


def _minutes(raw: Any) -> int | None:
    """Whole minutes, rounded half up, from an ISO 8601 duration; ``None`` if not one."""
    text = _text(raw)
    if not text:
        return None
    match = _DURATION.match(text.upper())
    if match is None or not any(match.groupdict().values()):
        return None
    parts = {name: float(value) if value else 0.0 for name, value in match.groupdict().items()}
    seconds = (
        parts["days"] * 86400 + parts["hours"] * 3600 + parts["minutes"] * 60 + parts["seconds"]
    )
    if seconds <= 0:
        return None
    return max(1, math.floor(seconds / 60 + 0.5))


def _geo_point(coordinates: Any) -> tuple[dict[str, float] | None, str | None]:
    """The stored ``geoPoint`` (``{lat, lon}``) from OMC ``coordinates``, or a warning."""
    if not isinstance(coordinates, dict):
        return None, None
    raw_lat, raw_lon = coordinates.get("latitude"), coordinates.get("longitude")
    if raw_lat is None and raw_lon is None:
        return None, None
    lat, lon = _number(raw_lat), _number(raw_lon)
    if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return None, f"coordinates ({raw_lat!r}, {raw_lon!r}) are not a WGS-84 point — left unset"
    return {"lat": lat, "lon": lon}, None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _whole_number(value: Any) -> int | None:
    """A non-negative whole number from a number or its text (``12``, ``"12"``, ``12.0``)."""
    number = _number(value)
    if number is None or number < 0 or not number.is_integer():
        return None
    return int(number)


def _full_name(value: Any) -> str | None:
    """A display name from an OMC ``Name`` (``fullName``, else given + family names)."""
    if isinstance(value, str):
        return _text(value)
    if not isinstance(value, dict):
        return None
    full = _text(value.get("fullName"))
    if full:
        return full
    parts = [_text(value.get(key)) for key in ("firstGivenName", "secondGivenName", "familyName")]
    joined = " ".join(part for part in parts if part)
    return joined or None


def _alt_names(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return []
    return [name for raw in _as_list(value.get("altName")) if (name := _text(raw))]


def _text(value: Any) -> str | None:
    """A non-empty stripped string, from a string or a number; else ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return str(int(value)) if float(value).is_integer() else str(value)
    return None


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]
