"""Closed vocabularies for the block/mount/profile model.

Every value set the records draw on lives here, once, as a ``StrEnum``, so a value
is a type rather than a string literal repeated across the compiler, the repository,
the routes and the search plane. The normative source is ``docs/api/schema.yaml``;
``contracts/schema/lifecycle.json`` owns the transition table for the two lifecycle
enums.

Two of these vocabularies are identity, not settings:

* :class:`Plane` is intrinsic to a ``Block`` and immutable. It decides storage shape,
  which index a write lands in, whether a ``granularityPolicy`` is required, and the
  emitted ``document_kind``. A block is asset-plane XOR segment-plane; changing it
  would move every existing row.
* :class:`Scope` is intrinsic to a ``Block`` too. It decides which object the instance
  data describes (the asset, one of its representations, an entity...), which profiles
  may mount the block (:data:`SCOPE_COMPATIBILITY`), and for ``representation`` that the
  fields are read out of a file rather than authored.

Neither appears in a sort key: putting a mount-varying property in identity is what
once made one logical block into several records.
"""

from __future__ import annotations

import re
from enum import StrEnum

__all__ = [
    "Assignment",
    "BlockStatus",
    "Cardinality",
    "GOVERNED_PLANE_SCOPES",
    "ONTOLOGY_NAMESPACE_PATTERN",
    "ONTOLOGY_SCOPES",
    "MOUNTABLE_VERSION_STATUSES",
    "MountKind",
    "Origin",
    "Plane",
    "RESOLVABLE_VERSION_STATUSES",
    "SCOPE_COMPATIBILITY",
    "Rung",
    "Scope",
    "VersionStatus",
    "WriteMode",
]


class Plane(StrEnum):
    """Where a block's instance data physically lives. Intrinsic and immutable.

    ``asset`` rows are keyed by namespace and carry no span; ``segment`` rows
    carry a ``timerange`` the platform injects, a ``mount_path`` and
    a granularity policy that decides which documents exist at all.
    """

    ASSET = "asset"
    SEGMENT = "segment"


class Cardinality(StrEnum):
    """How many instances of a block sit at a mount path.

    A block never declares this: the wrapper differs per mount, so the same
    block is ``one`` at one path and ``many`` at another. A mount that declares
    neither this nor ``required`` is rejected (``SCHEMA-057``) rather than
    defaulted, because silence there is a missing decision.
    """

    ONE = "one"
    MANY = "many"


class MountKind(StrEnum):
    """Whether a mount's path is authored or derived.

    ``path`` mounts carry an absolute path. ``slot`` mounts bind **relatively**
    to a parent block's extension slot and key on
    ``(profileId, parentBlockId, slotName, blockId)``, so one slot mount
    materialises at *every* mount of that parent — which is why its
    absolute path is derived and read-only rather than stored.
    """

    PATH = "path"
    SLOT = "slot"


class Origin(StrEnum):
    """Who owns a record.

    Carried as an **attribute**, never inferred from the storage
    partition: inference breaks for the portable ids introduced here, and
    the enforcement keys on this value.
    """

    SYSTEM = "system"
    TENANT = "tenant"


class Scope(StrEnum):
    """What kind of thing a block's instance data describes.

    Entities, collections and relationships use the identical block / mount / profile
    machinery as assets; this enum says which family a block or profile serves, not a
    separate model.

    ``representation`` describes one rendition of an asset (its master, a proxy, a still),
    not the asset itself: its values are read out of that file, so a representation block
    is mounted on an asset profile and its fields compile under the per-representation
    path. Whether it applies to a given rendition is the mount's ``purposes``.
    """

    ASSET = "asset"
    REPRESENTATION = "representation"
    ENTITY = "entity"
    COLLECTION = "collection"
    RELATIONSHIP = "relationship"


class BlockStatus(StrEnum):
    """The block lineage's governance status, distinct from a version's.

    A ``Block`` archives only once **every** major is archived, which is the
    lineage-level counterpart of ``SCHEMA-049``.
    """

    ACTIVE = "active"
    DEPRECATED = "deprecated"
    ARCHIVED = "archived"


class VersionStatus(StrEnum):
    """A major's own lifecycle: ``draft -> active -> deprecated -> archived``.

    The **action** is ``publish``; the resulting **state** is ``active``.
    ``draft`` is editable and not pinnable; ``active`` is immutable, pinnable
    and resolvable, and accepts instance writes; ``deprecated`` still resolves for existing
    mounts but may not be **newly** mounted; ``archived`` is terminal.

    ``superseded`` is deliberately absent. In the retired model it meant "a newer
    version published within the same major", because minors existed inside a
    major. Here the pinnable unit *is* the major and mounts legitimately pin
    older ones, so a newer major does not supersede an older one — the state
    would be either unreachable or wrong. Auto-advance moves *pins*.
    """

    DRAFT = "draft"
    ACTIVE = "active"
    DEPRECATED = "deprecated"
    ARCHIVED = "archived"


class Assignment(StrEnum):
    """How an axis value or profile reaches an instance.

    ``derived`` is computed by the platform (``mediaType`` from the registered
    bytes); ``asserted`` is stated by a caller or a pipeline. The distinction is
    load-bearing for reclassification: a derived value may be recomputed, an
    asserted one may not be silently overwritten.
    """

    DERIVED = "derived"
    ASSERTED = "asserted"


class Rung(StrEnum):
    """Which physical rung a field sits on in the search plane.

    ``residual`` is stored and invisible; ``flat`` is one mapping entry however
    many keys it holds (``openMap`` → ``flat_object``); ``bound`` is typed and
    fully queryable. ``flat`` forces ``filterable``/``sortable`` false, because
    a range query against a ``flat_object`` compares ASCII and returns silently
    wrong rows. Promotion to ``bound`` adds a typed **sibling** path and
    requires a reindex — it does not retype the slot.
    """

    RESIDUAL = "residual"
    FLAT = "flat"
    BOUND = "bound"


class WriteMode(StrEnum):
    """Instance-metadata write gate, from the block's ``promotionPolicy``.

    Governs INSTANCE metadata versioning only, never the block's own schema
    lifecycle — ``major`` and ``MetaVersion`` are never both "version".
    """

    DIRECT = "direct"
    GATED = "gated"
    REVIEW = "review"


#: The scopes whose blocks ARE ontology types, and whose namespace must therefore carry its
#: family qualifier (``entity.person``, ``relationship.mentions``).
#:
#: Enforced on create. The Entity Service projects these two scopes into its ``ENTITYTYPE#`` /
#: ``RELTYPE#`` catalogs under a BARE id, derived by dropping that qualifier — a vocabulary
#: forced by the previously seeded SYSTEM rows, by the endpoint lists inside a relationship contract,
#: and by what shipped pipeline nodes ask for. If the qualifier were optional the derivation
#: would not be injective: ``people`` and ``entity.people`` both yield ``people`` and would
#: contend for a single catalog row. Asset and collection namespaces are deliberately NOT
#: constrained — they are storage shapes, not types, and are free-form by design.
ONTOLOGY_SCOPES: frozenset[Scope] = frozenset({Scope.ENTITY, Scope.RELATIONSHIP})

#: An ontology block's namespace: its family qualifier, then ONE kebab-case name
#: (``entity.person``, ``relationship.part-of``). One name, not a dotted path, so the bare
#: type id the Entity Service derives by dropping the qualifier is itself a single token;
#: kebab-case so every shipped type and every hand-authored one share one spelling. Reverse
#: labels (``hasPart``) are display strings and are not constrained by this.
ONTOLOGY_NAMESPACE_PATTERN: re.Pattern[str] = re.compile(
    r"^(entity|relationship)\.[a-z0-9]+(-[a-z0-9]+)*$"
)

#: Which ``(scope, plane)`` pairs mint a governed namespace record.
#:
#: A relationship is on the ASSET plane only, like entity and collection. The segment plane
#: means "rows carrying a platform-injected ``timerange`` and a granularity policy"; a
#: relationship observed at several points in time carries an array-of-timecode field on its
#: own block instead of becoming a span, which keeps one relationship one row. A
#: representation block is asset-plane too: it describes a file, never a span of one.
GOVERNED_PLANE_SCOPES: frozenset[tuple[Scope, Plane]] = frozenset(
    {
        (Scope.ASSET, Plane.ASSET),
        (Scope.ASSET, Plane.SEGMENT),
        (Scope.REPRESENTATION, Plane.ASSET),
        (Scope.ENTITY, Plane.ASSET),
        (Scope.COLLECTION, Plane.ASSET),
        (Scope.RELATIONSHIP, Plane.ASSET),
    }
)

#: Statuses a major may be **newly** mounted at. ``deprecated`` is absent by
#: design: that refusal is the entire difference between deprecate and archive.
MOUNTABLE_VERSION_STATUSES: frozenset[VersionStatus] = frozenset({VersionStatus.ACTIVE})

#: Statuses a major still resolves at for mounts that already pin it.
RESOLVABLE_VERSION_STATUSES: frozenset[VersionStatus] = frozenset(
    {VersionStatus.ACTIVE, VersionStatus.DEPRECATED}
)


#: Which block scopes a profile of each scope may mount.
#:
#: An asset profile composes the asset's own blocks and the blocks that describe its
#: renditions; every other family composes only its own scope. Enforced at mount create and
#: update (``SCHEMA-063``) and by the catalog at import, so neither path can author a table
#: the compiler would have to reject.
SCOPE_COMPATIBILITY: dict[Scope, frozenset[Scope]] = {
    Scope.ASSET: frozenset({Scope.ASSET, Scope.REPRESENTATION}),
    Scope.REPRESENTATION: frozenset({Scope.REPRESENTATION}),
    Scope.ENTITY: frozenset({Scope.ENTITY}),
    Scope.COLLECTION: frozenset({Scope.COLLECTION}),
    Scope.RELATIONSHIP: frozenset({Scope.RELATIONSHIP}),
}
