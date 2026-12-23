"""Closed vocabularies for the block model.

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
  data describes (the asset, one of its representations, an entity...), and for ``representation`` that the
  fields are read out of a file rather than authored.

Neither appears in a sort key.
"""

from __future__ import annotations

import re
from enum import StrEnum

__all__ = [
    "BlockStatus",
    "GOVERNED_PLANE_SCOPES",
    "ONTOLOGY_NAMESPACE_PATTERN",
    "ONTOLOGY_SCOPES",
    "Origin",
    "Plane",
    "Rung",
    "Scope",
    "VersionStatus",
    "WriteMode",
]


class Plane(StrEnum):
    """Where a block's instance data physically lives. Intrinsic and immutable.

    ``asset`` rows are keyed by namespace and carry no span; ``segment`` rows
    carry a ``timerange`` the platform injects and
    a granularity policy that decides which documents exist at all.
    """

    ASSET = "asset"
    SEGMENT = "segment"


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

    Entities, collections and relationships use the identical block machinery as
    assets; this enum says which family a block serves, not a
    separate model.

    ``representation`` describes one rendition of an asset (its master, a proxy, a still),
    not the asset itself: its values are read out of that file, so a representation block's
    fields compile under the per-representation path. Which media types it shows for is the
    block's ``applies_to``.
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
    """A version row's lifecycle: ``draft -> active -> (superseded | deprecated -> archived)``.

    The **action** is ``publish``; the resulting **state** is ``active``.
    ``draft`` is editable and not resolvable; ``active`` is the live, immutable row of its
    major and accepts instance writes; ``deprecated`` withdraws the major from new use while
    its live row still resolves; ``archived`` is terminal.

    ``superseded`` means "a newer row of this major exists": a minor or patch published and
    this row is history. It is never resolved. A newer *major* supersedes nothing, because
    the older major stays live for its own users.
    """

    DRAFT = "draft"
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    DEPRECATED = "deprecated"
    ARCHIVED = "archived"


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
