"""The six records: ``Field``, ``Block``, ``BlockVersion``, ``Mount``, ``SchemaProfile``, ``Axis``.

Pure Python — no AWS imports. Every one of these replaces part of the single
polymorphic ``SchemaDefinition``/``SchemaVersion``/``NamespaceRecord`` trio, and
the reason there are six is that the old model kept mount-varying properties in
identity: ``(scope, grain, name)`` meant one logical block became several
records, and ``composes[]``, ``schema_bindings``, ``promotion_policy``,
``alias_policy`` and ``levels`` were all untyped ``dict`` with no schema anyone
could check.

What is typed here, and why it matters:

* **Field references are bare ids** (:class:`BlockFieldReference`) — no
  ``FieldVersion`` record and no ``@major`` suffix, because that suffix named an
  entity that does not exist. The wire **name** lives on the reference,
  not on the field, so one field appears under different names in
  different blocks.
* **A referenced field is semantically immutable.** :class:`Field` carries the
  ``immutable`` flag and the ``blockId@major`` tokens that pin it, so the
  freeze is a readable fact rather than a rule enforced only in a route.
* **A published major snapshots its resolved fields** (:attr:`BlockVersion.field_snapshot`)
  — that snapshot is what ``contentHash`` covers and what ``resolve()`` returns.
  Without it, editing a field silently changes an already-published major and
  its hash, and pin-major/resolve-at-read is not a versioning scheme.
* **``namespace`` and ``plane`` are immutable on a block**: the
  namespace is the ``_block`` stamp, the grant vocabulary, the storage key and
  the mapping path; the plane decides which index a write lands in.
* **Profiles and mounts carry a monotonic ``revision``**, because the
  compilation cache key is built from it — the old key could not see a profile
  edit at all.

"""

from __future__ import annotations

from typing import Any

from domain.granularity_policy import GranularityPolicy

# The canonical presentation model — see :mod:`domain.presentation` for the
# merge rationale. Re-exported here because ``Block.presentation`` is this
# module's record and every existing consumer imports it from here.
from domain.presentation import Presentation
from domain.vocabulary import (
    Assignment,
    BlockStatus,
    Cardinality,
    MountKind,
    Origin,
    Plane,
    Rung,
    Scope,
    VersionStatus,
    WriteMode,
)
from pydantic import Field as PydanticField
from pydantic import model_validator

from shared_utilities.models import InternalModel

__all__ = [
    "Axis",
    "EndpointConstraint",
    "RelationshipSpec",
    "Block",
    "BlockConfig",
    "BlockFieldReference",
    "BlockVersion",
    "Capability",
    "CapabilityEntry",
    "Field",
    "Mount",
    "Presentation",
    "PromotionPolicy",
    "SchemaProfile",
    "SEMANTIC_FIELD_ATTRIBUTES",
    "block_major_token",
]

#: The attributes of a :class:`Field` that freeze once a published
#: ``BlockVersion`` references it. Named once, here, because three
#: places need to agree on the list: the update route (which returns
#: ``SCHEMA-041``), the content hash, and the published field snapshot.
#:
#: ``display_name`` and ``description`` are deliberately absent — presentation
#: stays mutable, which is what makes the freeze acceptable in practice.
SEMANTIC_FIELD_ATTRIBUTES: frozenset[str] = frozenset(
    {
        "type",
        "constraints",
        "unit",
        "capability_floor",
    }
)


def block_major_token(namespace: str, major: int) -> str:
    """Build the ``{namespace}@{major}`` token used by the ``_block`` stamp.

    Built from the **immutable** namespace, never ``display_name``, so
    the stamp stays truthful and the capability joins keyed on it cannot break.
    ``$defs`` keys in the compiled artifact use the same token.
    """
    return f"{namespace}@{major}"


# ---------------------------------------------------------------------------
# Relationship contract — carried by a ``scope=relationship`` block version.
# Moved here from the deleted legacy ``models.py``.
# ---------------------------------------------------------------------------


class EndpointConstraint(InternalModel):
    """A discriminator constraint on ONE endpoint of a relationship type.

    Type-level endpoints (``source_types`` / ``target_types``) cannot express
    every legal pairing, because a type is sometimes coarser than the thing being
    constrained. The motivating case is ``portrays``: a human and the character
    they play are both ``person`` under the identity model — kind is a FIELD, not
    an entity type — so ``source_types=["person"], target_types=["person"]`` is
    the tightest a type-level contract can get, and it admits
    ``human_person → human_person``, which is meaningless.

    A constraint narrows an endpoint by the VALUE of one or more governed fields:

    ``{"entity_type_id": "sch-system-entity-person",
       "fields": {"identityKind": ["human_person"]}}``

    ``fields`` maps a schema field name (camelCase, as declared on the endpoint's
    entity-type schema) to the closed list of values that endpoint admits. The
    check the Entity Service performs is therefore **set membership** — never an
    interpretation — which is only safe because the constrained fields are
    closed-vocabulary enums. Constraining an open-valued or free-text field would
    make the contract unenforceable in practice, so
    :func:`domain.relationship.validate_relationship_spec` requires every value
    list to be non-empty and every value to be a plain string.

    ``entity_type_id`` is optional and redundant with ``source_types`` /
    ``target_types`` when both are given; it is accepted because the constraint
    block reads as a self-contained description of the endpoint, and it is
    cross-checked at publish so the two halves cannot disagree.
    """

    entity_type_id: str | None = None
    fields: dict[str, list[str]] = {}


class EndpointPair(InternalModel):
    """One legal ``(source type, target type)`` combination of a relationship type.

    ``source_types`` / ``target_types`` are two independent lists, so a contract that
    admits several types on each side admits their full cross product. That is the
    right default for a homogeneous contract (``mentions``), and the wrong one for a
    contract that means one thing per pairing: ``depicts`` joins a production thing to
    the narrative thing it stands in for — a real ``location`` depicts a
    ``narrative-location``, a ``person`` (or an ``asset``) portrays a ``character`` —
    and the cross product would also admit ``location → character``, which asserts
    nothing (MovieLabs OMC Depiction: ``Depicts``/``Depicter`` are typed per pairing).

    When a contract declares ANY pair, the pairs are the whole truth and a link whose
    ``(source_type, target_type)`` is not listed is refused (SCHEMA-023). Declaring
    none keeps the cross-product behaviour, so existing contracts are unaffected.

    ``edge_values`` are edge-field values the PAIRING itself determines. They are
    stamped onto the edge by the Entity Service at link time, and a client value that
    contradicts one is refused rather than silently overwritten — a ``depicts`` edge
    from a ``location`` is a ``depictionType: depiction`` by definition, and a writer
    claiming otherwise is wrong in a way worth telling it about. Values are strings
    because the fields they target are closed-vocabulary enums.
    """

    source: str
    target: str
    edge_values: dict[str, str] = {}


class RelationshipSpec(InternalModel):
    """The relationship-type contract carried by a ``scope=relationship`` version.

    Defines the typed-edge endpoints, cardinality, reverse traversal label, and
    self-link policy. The Schema Service stores + validates this contract; the
    Entity Service consumes the published version and **enforces** it at link
    time (endpoint compatibility → SCHEMA-023, cardinality → SCHEMA-024).

    ``source_types`` / ``target_types`` are entity-type names (the schema
    ``name`` slug, e.g. ``person``, ``organization``). ``reverse_label`` is the
    inverse traversal label (e.g. ``hasMember`` for ``memberOf``).

    ``endpoint_constraints`` optionally narrows either endpoint by field VALUE
    (see :class:`EndpointConstraint`). Keys are exactly ``source`` and/or
    ``target``; a missing key means that endpoint carries no field constraint,
    which is the common case and the default.
    ``hierarchy`` classifies the type as a hierarchy contract: edges of
    this type form parent/child chains the Entity Service materializes as
    breadcrumb ancestry. **Semantic convention: the TARGET endpoint is the
    parent** — hierarchy edges point UP (``partOf``/``memberOf`` name the
    parent as their target), so walking source→target climbs the tree.
    """

    source_types: list[str] = []
    target_types: list[str] = []
    cardinality: str = "many_to_many"  # one_to_one|one_to_many|many_to_one|many_to_many
    reverse_label: str = ""
    allow_circular: bool = False
    endpoint_constraints: dict[str, EndpointConstraint] = {}
    # Hierarchy-contract classification. Target-is-parent convention —
    # see the class docstring. Rides the publish event's relationship block so
    # the Entity Service's RELTYPE# projection carries it.
    hierarchy: bool = False
    #: The legal type pairings (see :class:`EndpointPair`). Empty = every listed
    #: source type with every listed target type, which is the historical behaviour.
    endpoint_pairs: list[EndpointPair] = []


class Capability(InternalModel):
    """What may be done with a field, intrinsic to ``(block, field)``.

    A mount may **not** tighten these: ``x-medialake-capabilities`` is
    keyed ``(blockId, fieldId)`` and deliberately collapses multiple mounts to
    one entry, so two mounts tightening flags differently would leave one slot
    holding two answers.
    """

    editable: bool = True
    searchable: bool = True
    filterable: bool = False
    sortable: bool = False
    match_strategies: list[str] = PydanticField(default_factory=list)


class CapabilityEntry(Capability):
    """A resolved capability row, as emitted into the capabilities projection.

    Keyed ``(block_id, field_id)`` — one entry however many times the block is
    mounted. ``name`` is the wire name from the block's field reference at the
    resolved major, so a consumer can join the projection to a compiled artifact
    without re-resolving.
    """

    block_id: str
    field_id: str
    name: str
    field_type: str
    rung: Rung = Rung.BOUND

    @model_validator(mode="after")
    def _flat_rung_forces_range_capabilities_off(self) -> CapabilityEntry:
        """The flat rung cannot support filter or sort, whatever was declared.

        A range or sort against a ``flat_object`` compares ASCII and returns
        silently wrong rows, so this is forced rather than validated: an author
        who declared ``filterable`` on a flat field gets a field that is not
        filterable, not a field that lies.
        """
        if self.rung is Rung.FLAT:
            object.__setattr__(self, "filterable", False)
            object.__setattr__(self, "sortable", False)
        return self


class PromotionPolicy(InternalModel):
    """Instance-metadata promotion gate. Never the schema's own lifecycle."""

    write_mode: WriteMode = WriteMode.DIRECT
    confidence_threshold: float | None = None
    require_compliant: bool = False
    #: Four-eyes on promote/rollback: the promoter may not be the writer.
    #:
    #: Defaults ``False`` and is read with a ``False`` default by both consumers, because it
    #: is an **opt-in** control rather than a fail-closed one — a resolver error leaves it off
    #: rather than blocking every promotion. That asymmetry is deliberate and is the one place
    #: the metadata gate does not fail closed; see ``assets/api/routes/manage_metadata.py``
    #: and ``entities/api/routes/versioned_metadata.py``.
    require_distinct_promoter: bool = False


class BlockConfig(InternalModel):
    """Per-block governance of INSTANCE metadata versioning.

    Kept off the :class:`Block` record itself because it is tenant-editable
    operational configuration, while the block is a shared definition — and
    because ``major`` (the schema version) and ``MetaVersion`` (the instance
    value's version) must never both be called "version".

    ``alias_policy`` has **no reader today**. It is carried rather than dropped
    because the instance metadata plane it belongs to is still authoritative
    (see the salvage list in the superseded-document banners), and the original
    acceptance criterion is explicit that it either gains a reader or is
    deleted — so it is recorded here as a decision owed, not as working
    behaviour.
    """

    versioning_enabled: bool = True
    promotion_policy: PromotionPolicy = PydanticField(default_factory=PromotionPolicy)
    alias_policy: str | None = None
    #: Storage revision of this row, bumped by EVERY repository write to it and read as 0
    #: when the attribute is absent. It is what makes ``If-Match`` a conditional write
    #: rather than a compare: the route checks the ETag against what it read, and the
    #: repository conditions the put on this value still being what it read. Never on the
    #: wire (the serializers are key-by-key).
    revision: int = 0


class Field(InternalModel):
    """A field definition, owned independently of any block.

    Semantic attributes freeze once a published ``BlockVersion`` references this
    field — :attr:`immutable` records that, and
    :attr:`referenced_by_published_majors` records *what* pinned it so a refusal
    can name the majors rather than assert one. A semantic change mints a **new
    field id**; it never edits this record.

    Note what is *not* here: no ``name``. The wire name lives on the block's
    field reference, because it is the JSON property, the mapping path,
    the query key and the mention alias — all of which are per-block facts.
    """

    field_id: str
    type: str
    origin: Origin = Origin.TENANT
    owner_tenant_id: str | None = None
    display_name: str = ""
    description: str = ""
    unit: str | None = None
    constraints: dict[str, Any] = PydanticField(default_factory=dict)
    capability_floor: Capability = PydanticField(default_factory=Capability)
    immutable: bool = False
    #: ``blockId@major`` tokens that pin this field.
    referenced_by_published_majors: list[str] = PydanticField(default_factory=list)
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    #: Storage revision of this row, bumped by EVERY repository write to it and read as 0
    #: when the attribute is absent. It is what makes ``If-Match`` a conditional write
    #: rather than a compare: the route checks the ETag against what it read, and the
    #: repository conditions the put on this value still being what it read. Never on the
    #: wire (the serializers are key-by-key).
    revision: int = 0

    @model_validator(mode="after")
    def _tenant_origin_carries_an_owner(self) -> Field:
        """A tenant-owned field must name its owning tenant.

        Enforcement keys on this attribute rather than on the storage
        partition, so leaving it empty would leave the check with nothing to
        read — and partition inference is exactly what breaks for the portable
        ids introduced here.
        """
        if self.origin is Origin.TENANT and not self.owner_tenant_id:
            from domain.errors import SchemaValidationError

            raise SchemaValidationError(
                f"Field {self.field_id!r} has origin=tenant but no ownerTenantId. "
                "Ownership is an attribute, never inferred from the partition.",
                field="ownerTenantId",
            )
        if self.origin is Origin.SYSTEM and self.owner_tenant_id:
            from domain.errors import SchemaValidationError

            raise SchemaValidationError(
                f"Field {self.field_id!r} has origin=system and must not carry an "
                "ownerTenantId — a system field belongs to the platform.",
                field="ownerTenantId",
            )
        return self

    @model_validator(mode="after")
    def _immutable_agrees_with_its_evidence(self) -> Field:
        """``immutable`` and the pinning majors are one fact, stated twice.

        A field pinned by a published major but flagged mutable would let an
        edit through; a field flagged immutable with nothing pinning it would
        refuse edits forever with no way to explain why. Deriving the flag from
        the evidence makes both states unreachable.
        """
        if self.referenced_by_published_majors and not self.immutable:
            object.__setattr__(self, "immutable", True)
        return self

    def semantic_attributes(self) -> dict[str, Any]:
        """The subset of this field that a published major's hash covers."""
        return {
            name: getattr(self, name)
            for name in sorted(SEMANTIC_FIELD_ATTRIBUTES)
            if hasattr(self, name)
        }


class BlockFieldReference(InternalModel):
    """A field included in a block by reference, under a block-local wire name.

     There is no ``major`` on this reference: no ``FieldVersion`` record exists.
    Renaming :attr:`name` is **breaking** and mints a new major,
     because the name is the JSON property, the mapping path and the query key —
     which is what keeps ``field_renamed`` meaningful in the breaking-change
     comparator.
    """

    field_id: str
    name: str
    required: bool = False
    #: Narrow-only, and never capability flags.
    tightenings: dict[str, Any] = PydanticField(default_factory=dict)


class VariantOf(InternalModel):
    """``{block_id, method}``: the canonical lane a producer lane is a variant of."""

    block_id: str
    method: str


class Block(InternalModel):
    """A reusable field set with a stable identity.

     Three distinct name-ish attributes, and the distinction is load-bearing
    : :attr:`block_id` is opaque and used for internal joins;
     :attr:`namespace` is the **immutable** wire identifier the ``_block`` stamp,
     the grant vocabulary, storage keys and mapping paths are all built from;
     :attr:`display_name` is a mutable label. There is no namespace rename —
     shipped code already treats it as identity.

     :attr:`plane` is likewise immutable and intrinsic. Neither it nor a
     mount's position appears in a sort key, which is the correction
     makes to ``(scope, grain)``.
    """

    block_id: str
    namespace: str
    plane: Plane
    origin: Origin = Origin.TENANT
    owner_tenant_id: str | None = None
    status: BlockStatus = BlockStatus.ACTIVE
    display_name: str = ""
    description: str = ""
    #: Which FAMILY this block serves: asset, entity, collection or relationship. All four
    #: use the identical block / mount / profile machinery — the scope says which
    #: family a route is serving, it does not fork the model.
    #:
    #: Typed rather than a bare ``str``, and that is a fix rather than a tidy-up: it was
    #: ``str = "asset"``, never serialized and never validated, while
    #: ``GOVERNED_PLANE_SCOPES`` sat declared and unused. So the vocabulary already
    #: anticipated four families and a block could only ever actually be an asset one.
    scope: Scope = Scope.ASSET
    #: An output contract declares what a producer may emit. It mints no
    #: namespace record, stores nothing, and is sealed against extension —
    #: nothing in the grant model refers to it.
    is_output_contract: bool = False
    #: Slot name, or ``None`` for a sealed block. Defaults to ``"ext"`` for a
    #: stored block and ``None`` when :attr:`is_output_contract`; an author may
    #: seal any block explicitly by setting ``None``.
    extension_slot: str | None = "ext"
    latest_major: int = 0
    presentation: Presentation = PydanticField(default_factory=Presentation)
    #: Current revision of the display-name timeline (``NAMEREV#`` rows,
    #: shared_utilities.name_history). 1 at creation; a rename conditions on it.
    name_revision: int = 1
    #: Every display name before the current one, oldest first.
    previous_display_names: list[str] = PydanticField(default_factory=list)
    #: A producer lane declares which canonical lane it is a method-variant of:
    #: ``editorial.stories.pegasus`` is ``{block_id: <Stories>, method: "pegasus"}``.
    #: Colour, comparison and promotion read THIS, never the namespace string.
    variant_of: VariantOf | None = None
    #: Copy-to-namespace lineage: the block this one was copied from, and the block
    #: that replaced this one. A namespace cannot be renamed (it is storage, grant and
    #: mapping identity), so "rename" is copy + retire, and these two pointers keep
    #: the hand-off navigable in both directions.
    supersedes: str | None = None
    superseded_by: str | None = None
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    #: Storage revision of this row, bumped by EVERY repository write to it and read as 0
    #: when the attribute is absent. It is what makes ``If-Match`` a conditional write
    #: rather than a compare: the route checks the ETag against what it read, and the
    #: repository conditions the put on this value still being what it read. Never on the
    #: wire (the serializers are key-by-key).
    revision: int = 0

    @model_validator(mode="after")
    def _output_contracts_are_sealed(self) -> Block:
        """An output contract cannot carry an extension slot.

        It stores nothing, so there is nowhere for a slot's contents to land;
        an accepted-but-inert slot would read as configured extensibility.
        """
        if self.is_output_contract and self.extension_slot is not None:
            object.__setattr__(self, "extension_slot", None)
        return self

    def major_token(self, major: int) -> str:
        """This block's ``_block`` stamp token at ``major``."""
        return block_major_token(self.namespace, major)


class BlockVersion(InternalModel):
    """One major of a block: its field references, and — once published — its snapshot.

    The **immutability point is ``draft -> active``**. At that moment
    the field references freeze, :attr:`field_snapshot` is populated with the
    resolved field definitions as they stood, and every referenced ``Field``
    becomes semantically immutable. That is what makes a major
    reproducible and its :attr:`content_hash` stable — and therefore what makes
    pin-major/resolve-at-read a versioning scheme rather than a convention.

    :attr:`granularity_policy` rides this record rather than the block because
    it decides **which documents exist**: on a mutable record it could change
    with no version bump, leaving one major's data built under two policies with
    nothing in the data to reveal it.
    """

    block_id: str
    major: int
    status: VersionStatus = VersionStatus.DRAFT
    fields: list[BlockFieldReference] = PydanticField(default_factory=list)
    #: Populated on publish. Empty in ``draft`` by construction.
    field_snapshot: list[Field] = PydanticField(default_factory=list)
    granularity_policy: GranularityPolicy | None = None
    #: The typed-edge contract for a ``scope=relationship`` block: which entity types each
    #: endpoint accepts, the cardinality, the reverse traversal label, the self-link policy
    #: and whether the type is a hierarchy (target-is-parent).
    #:
    #: Rides the VERSION for the same reason :attr:`granularity_policy` does, and the reason
    #: is stronger here: the Entity Service **enforces** this at link time (endpoint
    #: compatibility SCHEMA-023, cardinality SCHEMA-024), so on a mutable record a tenant
    #: could narrow the endpoints of a type that already has edges and invalidate stored
    #: data with no version bump and nothing in the data to reveal it. A change of contract
    #: is a new major.
    #:
    #: A relationship observed at several points in time is expressed as an
    #: ARRAY-of-timecode FIELD on this same block, not here and not by becoming a segment
    #: lane — the topology says what may link to what, the fields say what was observed.
    relationship: RelationshipSpec | None = None
    #: Ordered fallback keys for resolving an instance of this block by VALUE rather than by
    #: id — ``["slug", "name"]`` means "match on slug, else name". Entries name fields of
    #: this major, or the intrinsic ``"id"``.
    #:
    #: On the version for the same reason as :attr:`relationship`: it is a contract other
    #: services resolve against, so changing it on a mutable record would re-key instances
    #: that already exist with no version bump. Empty is the common case — an instance
    #: resolved only by id.
    key_policy: list[str] = PydanticField(default_factory=list)
    content_hash: str = ""
    published_at: str | None = None
    created_at: str = ""
    created_by: str = ""

    @model_validator(mode="after")
    def _field_names_are_unique_within_the_major(self) -> BlockVersion:
        """``(block_id, major, name)`` uniqueness, checked on the record itself.

        Deliberately here and not against a GSI: a GSI is neither unique nor
        strongly consistent, so a check-then-write against one admits two field
        ids under one name on concurrent creates. Validating inside the single
        ``BlockVersion`` item write is what makes the constraint real.
        """
        seen: dict[str, str] = {}
        for ref in self.fields:
            prior = seen.get(ref.name)
            if prior is not None and prior != ref.field_id:
                from domain.errors import DuplicateFieldNameError

                raise DuplicateFieldNameError(
                    f"Field name {ref.name!r} is used by both {prior!r} and "
                    f"{ref.field_id!r} in {self.block_id}@{self.major}. The name is "
                    "the JSON property, the mapping path and the query key, so it "
                    "must be unique within a major (SCHEMA-045)."
                )
            seen[ref.name] = ref.field_id
        return self

    @model_validator(mode="after")
    def _a_draft_has_no_snapshot(self) -> BlockVersion:
        """A snapshot before publication would pin values still being edited."""
        if self.status is VersionStatus.DRAFT and self.field_snapshot:
            from domain.errors import SchemaValidationError

            raise SchemaValidationError(
                f"{self.block_id}@{self.major} is a draft and cannot carry a field "
                "snapshot: the snapshot is taken at draft->active, which is the "
                "point the major becomes reproducible.",
                field="fieldSnapshot",
            )
        return self

    @property
    def is_pinnable(self) -> bool:
        """Whether a mount may **newly** pin this major.

        ``deprecated`` is excluded, which is the entire difference between
        deprecate and archive: a deprecated major still resolves for the mounts
        that already pin it.
        """
        return self.status is VersionStatus.ACTIVE

    @property
    def is_resolvable(self) -> bool:
        """Whether an existing mount pinning this major still resolves."""
        return self.status in (VersionStatus.ACTIVE, VersionStatus.DEPRECATED)


class Mount(InternalModel):
    """A block placed at a path, with a wrapper shape and tighten-only narrowing.

    A mount narrows **data shape** only — cardinality, ``required``, an enum
    narrowing — and may never tighten capability flags, because those
    are keyed ``(blockId, fieldId)`` and collapse across mounts.

    :attr:`revision` is monotonic and enters the compilation cache key.
    That is not bookkeeping: the old key was
    ``hash(sorted(profileIds) + sorted(blockId@major))``, which a new mount, a
    moved path, a narrowed enum, a new ``required`` and a changed cardinality all
    leave completely unchanged — so every asset carrying that profile set would
    keep compiling to the pre-edit artifact.
    """

    mount_id: str
    block_id: str
    major: int
    kind: MountKind = MountKind.PATH
    path: str = ""
    parent_block_id: str | None = None
    slot_name: str | None = None
    cardinality: Cardinality = Cardinality.ONE
    purposes: list[str] = PydanticField(default_factory=list)
    required: bool = False
    tightenings: dict[str, Any] = PydanticField(default_factory=dict)
    revision: int = 1

    @model_validator(mode="after")
    def _slot_mounts_bind_relatively(self) -> Mount:
        """A slot mount names its parent and slot; a path mount names neither.

        A slot mount's absolute path is derived per parent mount, so a
        stored ``path`` on one would be a second, stale answer to a question the
        parent already answers.
        """
        from domain.errors import SchemaValidationError

        if self.kind is MountKind.SLOT:
            if not self.parent_block_id or not self.slot_name:
                raise SchemaValidationError(
                    f"Slot mount {self.mount_id!r} must name both parentBlockId and "
                    "slotName: a slot mount binds relatively and materialises at "
                    "every mount of its parent.",
                    field="parentBlockId",
                )
        elif self.parent_block_id or self.slot_name:
            raise SchemaValidationError(
                f"Path mount {self.mount_id!r} carries parentBlockId/slotName, which "
                "belong to slot mounts only.",
                field="kind",
            )
        return self

    @property
    def is_root(self) -> bool:
        """Whether this mount compiles to ``allOf`` rather than a property.

        The root mount contributes the block's properties to the instance's own
        object, which is why it needs the ``allOf`` + root-closure shape rather
        than a ``$ref`` under ``properties``.
        """
        return self.kind is MountKind.PATH and self.path == ""

    def validate_against_block(self, block: Block) -> None:
        """Check this mount's ``purposes`` against the block it places.

        ``purposes`` narrows which renditions a representation block applies to
        (``["proxy"]`` = proxies only; empty = every representation). It means nothing
        for a block that does not describe a rendition, so it is refused there rather
        than silently ignored. Each value must be a first-level representation purpose
        from the shared vocabulary.

        A method rather than a validator because a mount does not carry its block; it is
        validated where both records are in hand.
        """
        from domain.errors import SchemaValidationError

        from shared_utilities.purposes import PURPOSE_TYPE_VALUES

        if not self.purposes:
            return
        if block.scope is not Scope.REPRESENTATION:
            raise SchemaValidationError(
                f"Mount {self.mount_id!r} declares purposes, but block "
                f"{block.namespace!r} has scope {block.scope.value!r}. Purposes select "
                "which renditions a representation-scope block applies to.",
                field="purposes",
            )
        unknown = sorted(set(self.purposes) - PURPOSE_TYPE_VALUES)
        if unknown:
            raise SchemaValidationError(
                f"Mount {self.mount_id!r} declares unknown purposes {unknown}. "
                f"Allowed: {sorted(PURPOSE_TYPE_VALUES)}.",
                field="purposes",
            )
        if len(set(self.purposes)) != len(self.purposes):
            raise SchemaValidationError(
                f"Mount {self.mount_id!r} lists a purpose more than once.",
                field="purposes",
            )


class SchemaProfile(InternalModel):
    """A composable set of mounts, applied to an instance via an axis value.

    Media and editorial profiles are the same thing — that is the point of the
    model. :attr:`revision` is monotonic and bumped on **any** edit, including
    an edit to one of its mounts, and it enters the compilation digest so an
    edit invalidates the compiled artifact by construction rather than by a
    sweep.
    """

    profile_id: str
    display_name: str = ""
    axis_id: str | None = None
    axis_value: str | None = None
    assignment: Assignment = Assignment.DERIVED
    origin: Origin = Origin.TENANT
    owner_tenant_id: str | None = None
    #: Which FAMILY this block serves: asset, entity, collection or relationship. All four
    #: use the identical block / mount / profile machinery — the scope says which
    #: family a route is serving, it does not fork the model.
    #:
    #: Typed rather than a bare ``str``, and that is a fix rather than a tidy-up: it was
    #: ``str = "asset"``, never serialized and never validated, while
    #: ``GOVERNED_PLANE_SCOPES`` sat declared and unused. So the vocabulary already
    #: anticipated four families and a block could only ever actually be an asset one.
    scope: Scope = Scope.ASSET
    revision: int = 1
    mounts: list[Mount] = PydanticField(default_factory=list)
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""

    @model_validator(mode="after")
    def _an_axis_bound_profile_names_a_value(self) -> SchemaProfile:
        """A profile bound to an axis must say which value selects it.

        An axis with no value would be selected by nothing, which is
        indistinguishable at read time from a profile that failed to resolve.
        """
        if self.axis_id and not self.axis_value:
            from domain.errors import SchemaValidationError

            raise SchemaValidationError(
                f"Profile {self.profile_id!r} names axis {self.axis_id!r} but no "
                "axisValue, so nothing would ever select it.",
                field="axisValue",
            )
        return self


class Axis(InternalModel):
    """A dimension along which profiles are selected.

    An :attr:`exclusive` axis carries exactly one value per instance and **must
    always resolve**, because failing to resolve blocks ingestion — which is why
    ``mediaFormat`` needs an ``unknown`` fallback rather than an error path.
    Two profiles drawn from one exclusive axis is conflict class 6
    (``SCHEMA-058``).
    """

    axis_id: str
    display_name: str = ""
    exclusive: bool = False
    origin: Origin = Origin.TENANT
    owner_tenant_id: str | None = None
    assignment: Assignment = Assignment.DERIVED
    #: Closed value set, when the axis has one. An exclusive axis with a closed
    #: set must include its fallback value, or "always resolves" is untrue.
    values: list[str] = PydanticField(default_factory=list)
    fallback_value: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @model_validator(mode="after")
    def _an_exclusive_axis_can_always_resolve(self) -> Axis:
        """An exclusive axis's fallback must be one of its declared values.

        Otherwise the fallback is a value nothing recognises, and the axis fails
        to resolve in exactly the case the fallback exists to cover.
        """
        if self.fallback_value and self.values and self.fallback_value not in self.values:
            from domain.errors import SchemaValidationError

            raise SchemaValidationError(
                f"Axis {self.axis_id!r} declares fallback {self.fallback_value!r}, "
                f"which is not among its values {sorted(self.values)!r}. An "
                "exclusive axis must always resolve or ingestion blocks.",
                field="fallbackValue",
            )
        return self
