"""The seeded platform catalog: canonical fields, system blocks and media profiles.

The catalog is **data**. ``catalog/fields.json``, ``catalog/blocks.json`` and
``catalog/profiles.json`` beside this module hold every record the seeder writes, with
their frozen ids; this module loads them once at import into the dataclasses below and
refuses a manifest that breaks an invariant. The domain layer ships ``domain/`` whole, so
the manifests reach the Lambda with the code that reads them.

**Fields are declared once and referenced by id.** Two blocks referencing one
``fld-…`` duration means "duration" means one thing platform-wide and a query written
against it is portable. It does **not** save mapping slots: budget is consumed per mounted
path, so ``technical.video.duration`` and ``technical.audio.duration`` are two fields
whether or not they share a definition. A referenced field is immutable, so a block holds
a bare ``fieldId`` and there is no version to pin.

**Ids are frozen literals in the manifests.** ``uuid4`` at import would break the seeded
catalog's one hard requirement, stability across redeploys, and a ``uuid5`` of the name
would make a rename change the id. Seeded mount ids are literals for the same reason: a
re-run must find the mount it wrote, not mint a second one.

**Segment lanes are blocks** with ``plane="segment"``, each carrying its
``GranularityPolicy`` on the block. One policy per block, with no mount-level override: two
mounts of one lane chunked differently would emit incomparable units. ``CatalogMount``
therefore has no policy field at all.

To change the catalog, edit the manifests and follow
``openwiki/runbooks/runbook-schema-catalog-changes.md``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import Any

from domain.granularity_policy import GranularityPolicy
from domain.presentation import Presentation, type_presentation_fields_present
from domain.records import RelationshipSpec
from domain.relationship import validate_relationship_spec
from domain.vocabulary import ONTOLOGY_NAMESPACE_PATTERN

__all__ = [
    "CANONICAL_FIELDS",
    "CORE_BLOCK_IDS",
    "EMBEDDED_BLOCK_IDS",
    "EMBEDDED_FACET_MOUNTS",
    "IDENTITY_KINDS",
    "IDENTITY_LIFECYCLE_STATES",
    "IDENTITY_VERIFICATION_STATES",
    "MANIFEST_DIR",
    "ONTOLOGY_BLOCK_IDS",
    "ONTOLOGY_NAMESPACE_PATTERN",
    "PROFILES",
    "REFRAME_CROP_FIELD_NAMES",
    "REFRAME_CROP_PRESETS",
    "RETIRED_PROFILES",
    "SEGMENT_BLOCK_IDS",
    "SEGMENT_LANE_MOUNTS",
    "SYSTEM_BLOCKS",
    "CatalogBlock",
    "CatalogField",
    "CatalogMount",
    "CatalogProfile",
    "RetiredProfile",
    "block_by_id",
    "block_by_namespace",
    "embedded_facets_for_profile",
    "field_by_id",
    "field_by_name",
    "lane_mount_id",
    "profile_by_name",
    "segment_lanes_for_profile",
]

#: Where the three manifests live. Exported so the seeder fingerprint and the tests read
#: the same files this module does.
MANIFEST_DIR = Path(__file__).with_name("catalog")

#: The preset reframe ratios that get a seeded crop lane, as namespace keys (``.`` in a
#: ratio key becomes ``_``: ``1.91x1`` → ``reframe.crop.1_91x1``). Mirrors the
#: ``ASPECT_RATIOS`` catalog of the mediaconvert-submit node, with a parity test.
REFRAME_CROP_PRESETS: tuple[str, ...] = (
    "9x16",
    "4x5",
    "3x4",
    "1x1",
    "2x3",
    "16x9",
    "1_91x1",
)

#: The fields every crop lane carries — the seeded preset lanes and the tenant lanes a
#: custom ratio creates on first use — so one payload shape renders on every lane.
REFRAME_CROP_FIELD_NAMES: tuple[str, ...] = (
    "label",
    "confidence",
    "notes",
    "cropX",
    "cropY",
    "cropWidth",
    "cropHeight",
    "sourceWidth",
    "sourceHeight",
    "cropSource",
)


@dataclass(frozen=True)
class CatalogField:
    """One canonical field, declared **once** for the whole platform.

    ``field_id`` is opaque and stable; ``name`` is what a path is built from. They are
    separate because a display rename must not move a path — the id is the handle
    and the name is presentation that happens to be structural.
    """

    field_id: str
    name: str
    display_name: str
    field_type: str
    #: Prose for the field, carried onto the seeded ``Field`` record.
    #:
    #: One description per FIELD rather than per declaration, which is the shape: a retired-model
    #: schema declared its fields inline and could describe the same field differently in
    #: every schema, so the note that mattered was the one the reader happened to open. Here
    #: `seasonNumber` explains itself once for every block that mounts it. The seeder used to
    #: hardcode ``description=""``, which meant a catalog field could not say anything at all.
    description: str = ""
    unit: str | None = None
    filterable: bool = False
    sortable: bool = False
    searchable: bool = False
    editable: bool = False
    match: tuple[str, ...] = ("exact",)
    #: Closed vocabulary for an ``enum`` field. Load-bearing rather than descriptive: the
    #: compiler turns ``allowed_values`` into a hard JSON Schema ``enum``, so a value
    #: missing from the tuple is literally **unwritable** — the trap ``nameSource`` hit
    #: when ``machine_recurrence`` was absent. ``None`` means the enum is open; an EMPTY
    #: tuple would compile to ``enum: []``, which matches nothing and rejects any payload
    #: that sets the field, so it is refused in ``__post_init__``.
    allowed_values: tuple[str, ...] | None = None

    #: The item type of an ``array`` field. REQUIRED for one, and that is enforced below.
    #:
    #: Arrays are implicit in OpenSearch — any field type holds one — so an array's physical
    #: mapping IS its item's mapping and there is nothing to generate without this. The mapping
    #: generator refuses rather than guessing, which is correct and was invisible: nothing ever
    #: asked the catalog for a mapping, so ``tags`` and ``keywords`` sat declared, unmappable and
    #: permanently unqueryable, and the first thing to ask (the seeder's announcement) failed on
    #: both. Enforced at declaration so the next array field cannot repeat it.
    item_type: str | None = None

    #: Constraints this field DECLARES, for a type that has them. Feeds the derived
    #: :attr:`constraints` bag below rather than replacing it, so the mapping generator and
    #: the compiler keep reading one property.
    #:
    #: Optional by design, and the option matters in both directions: a ``reference`` is
    #: meaningless without ``{targetSchema, targetField}`` and ``validate_field`` rightly
    #: refuses one, while a ``timecode`` has nothing it MUST state — a timecode's rate is a
    #: property of the media, not of the field. So this exists to let a declaration say what
    #: it genuinely knows. Instance data (a timecode's frame ``value``, a timerange's actual
    #: span) never belongs here, which is why the gate no longer asks for it.
    declared_constraints: dict[str, object] | None = None

    def __post_init__(self) -> None:
        if self.allowed_values is not None and not self.allowed_values:
            raise ValueError(
                f"Field {self.name!r} declares an empty allowed_values. That compiles to "
                "`enum: []`, which matches no value and rejects every payload setting the "
                "field. Use None for an open enum."
            )
        if self.allowed_values is not None and self.field_type != "enum":
            raise ValueError(
                f"Field {self.name!r} declares allowed_values on type "
                f"{self.field_type!r}; only `enum` compiles them."
            )
        if self.field_type == "array" and not self.item_type:
            raise ValueError(
                f"Field {self.name!r} is an array with no item_type. Arrays are implicit in "
                "OpenSearch, so an array's mapping is its item's mapping — without an item_type "
                "the field can never be mapped, and a field that cannot be mapped is silently "
                "unqueryable rather than broken."
            )
        if self.item_type and self.field_type != "array":
            raise ValueError(
                f"Field {self.name!r} declares item_type on type {self.field_type!r}; only "
                "`array` has items."
            )

    @property
    def constraints(self) -> dict[str, object]:
        """The constraint bag the mapping generator and the compiler read.

        ``items`` is spelled the way ``Field.constraints`` spells it, because that is what
        ``mapping_for_block_major`` looks for — the catalog's job here is to speak the record
        model's vocabulary rather than invent a second one.

        :attr:`declared_constraints` is merged in underneath, so a field that declares a
        reference target or a frame rate presents ONE bag to every reader. ``items`` wins on
        a key clash: it is derived from :attr:`item_type`, which ``__post_init__`` already
        enforces, so a declaration must not be able to contradict it.
        """
        bag: dict[str, object] = dict(self.declared_constraints or {})
        if self.item_type:
            bag["items"] = self.item_type
        # A closed enum's values, spelled ``enum`` as the record model spells them (the
        # block compiler, mount tightenings and conflict detection all read that key). In the
        # bag rather than set by each writer, so the seeded record and the offline compile
        # cannot disagree — they did: the seeder wrote the values and the offline path
        # dropped them.
        if self.allowed_values:
            bag["enum"] = list(self.allowed_values)
        return bag


#: The scopes whose blocks the entity service projects as types.
ONTOLOGY_SCOPE_VALUES: frozenset[str] = frozenset({"entity", "relationship"})

#: The scopes a catalog block may declare.
CATALOG_SCOPE_VALUES: frozenset[str] = (
    frozenset({"asset", "representation", "collection"}) | ONTOLOGY_SCOPE_VALUES
)


@dataclass(frozen=True)
class CatalogBlock:
    """A system block: a namespace, a major, and references to canonical fields.

    ``extension_slot`` names the block's open region. A system block with a slot can be
    extended by a tenant **there and nowhere else**, which is what keeps the
    disjoint-namespace property true and makes platform field additions unconditionally
    safe. ``None`` means sealed.
    """

    block_id: str
    namespace: str
    major: int
    plane: str
    field_ids: tuple[str, ...]
    extension_slot: str | None = "ext"
    #: How this lane turns source facts into retrieval units.
    #:
    #: **On the block, and only on the block.** ``CatalogMount`` has no policy field, so a
    #: per-mount override is unrepresentable rather than merely discouraged — two mounts of
    #: one lane chunked differently would emit *incomparable* units, and cross-mount
    #: comparability is what makes an ASR lane and a human-corrected lane rankable against
    #: each other at all.
    #:
    #: ``None`` on an asset-plane block means the question does not arise. On a segment
    #: block ``None`` and ``enabled=False`` are DIFFERENT statements and only one is a
    #: decision: ``enabled=False`` says this lane's source grain **is** its retrieval grain
    #: and was considered; ``None`` says nobody ever authored a policy. Every seeded lane
    #: declares one, so a lane's retrieval grain is never left to inference.
    granularity_policy: GranularityPolicy | None = None
    #: `provenance.probe` is deliberately unversioned in the instance-metadata sense
    #: — re-probing unchanged essence must not mint a MetaVersion
    #: recording no change in the content.
    instance_versioned: bool = True
    #: The block's presentation group, and it is **enforcement rather than styling**.
    #:
    #: `path_resolver._capability_with_floor` reads it: a `technical` or `structural` group on a
    #: **representation**-scope block is a system-derived facet and is forced non-editable,
    #: whatever the field declares. "A floor that could be declared away is not a floor."
    #:
    #: So the four embedded-standards facets carry a group not to be grouped in a UI but to be
    #: read-only. Omitting it would leave every embedded tag
    #: client-writable — which is how a file's EXIF and the platform's copy of it drift apart with
    #: nothing recording which is authoritative.
    presentation_group: str | None = None
    #: --- The ontology half: which record family the block serves and what the entity
    #: service needs to project it as a type. Defaults describe an asset block. ---
    scope: str = "asset"
    display_name: str = ""
    description: str = ""
    #: Entity scope only: labels, icon and field roles for the entity type.
    presentation: Presentation | None = None
    #: Entity scope only: the identity-resolution field ladder.
    key_policy: tuple[str, ...] = ()
    #: Relationship scope only: the typed-edge contract, complete at import.
    relationship: RelationshipSpec | None = None
    #: Field names the block requires on a write. A name outside the block is refused.
    required: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        self._check_ontology_half()
        if self.plane not in ("asset", "segment"):
            raise ValueError(
                f"Block {self.namespace!r} declares plane {self.plane!r}; the plane "
                "vocabulary is (asset, segment)."
            )
        if self.scope == "representation" and self.plane != "asset":
            raise ValueError(
                f"Representation block {self.namespace!r} declares plane {self.plane!r}; a "
                "rendition's facts describe the file, never a span of it."
            )
        if self.plane == "segment" and self.granularity_policy is None:
            raise ValueError(
                f"Segment block {self.namespace!r} declares no GranularityPolicy. Every "
                "SEEDED lane declares one — including a disabled one — so that a lane's "
                "retrieval grain is never left to inference."
            )
        if self.plane == "asset" and self.granularity_policy is not None:
            raise ValueError(
                f"Asset-plane block {self.namespace!r} carries a GranularityPolicy. "
                "Coalescing is a segment-plane concept; an asset has no source facts to "
                "turn into units."
            )

    def _check_ontology_half(self) -> None:
        if self.scope not in CATALOG_SCOPE_VALUES:
            raise ValueError(
                f"Block {self.namespace!r} declares scope {self.scope!r}; a catalog block's "
                f"scope is one of {sorted(CATALOG_SCOPE_VALUES)}."
            )
        if self.scope in ONTOLOGY_SCOPE_VALUES:
            if self.plane != "asset":
                raise ValueError(
                    f"Ontology block {self.namespace!r} declares plane {self.plane!r}; entity "
                    "and relationship blocks live on the asset plane."
                )
            if not ONTOLOGY_NAMESPACE_PATTERN.fullmatch(self.namespace):
                raise ValueError(
                    f"Ontology block namespace {self.namespace!r} must match "
                    f"{ONTOLOGY_NAMESPACE_PATTERN.pattern}."
                )
            if self.presentation_group is not None:
                raise ValueError(
                    f"Ontology block {self.namespace!r} declares a presentation group; that "
                    "floor applies to representation facets only."
                )
        if self.scope != "entity" and self.key_policy:
            raise ValueError(
                f"Block {self.namespace!r} (scope {self.scope!r}) declares a key policy; "
                "only entity blocks carry one."
            )
        # A relationship type has no type-default presentation; its ontology
        # annotation is the one presentation fact it may carry.
        if (
            self.scope != "entity"
            and self.presentation is not None
            and (
                self.scope != "relationship" or type_presentation_fields_present(self.presentation)
            )
        ):
            raise ValueError(
                f"Block {self.namespace!r} (scope {self.scope!r}) declares a presentation; "
                "only entity blocks carry one, and a relationship block only its "
                "ontology refs."
            )
        if self.scope == "relationship":
            if self.relationship is None:
                raise ValueError(f"Relationship block {self.namespace!r} has no relationship spec.")
            validate_relationship_spec(self.relationship, require_complete=True)
        elif self.relationship is not None:
            raise ValueError(
                f"Block {self.namespace!r} (scope {self.scope!r}) declares a relationship spec."
            )
        names = {_FIELDS_BY_ID[fid].name for fid in self.field_ids if fid in _FIELDS_BY_ID}
        unknown = [name for name in self.required if name not in names]
        if unknown:
            raise ValueError(
                f"Block {self.namespace!r} requires {unknown} but does not reference them."
            )

    @property
    def token(self) -> str:
        return f"{self.namespace}@{self.major}"

    @property
    def fields(self) -> tuple[CatalogField, ...]:
        return tuple(_FIELDS_BY_ID[fid] for fid in self.field_ids)


@dataclass(frozen=True)
class CatalogMount:
    """Where a block sits in one profile.

    ``path`` is ``""`` for a **root** mount, which the compiler emits via ``allOf``
    rather than ``properties`` — that is what "mounted at the root" means physically.
    """

    #: The frozen id the seeder writes the mount under, so a re-run finds it.
    mount_id: str
    block_id: str
    path: str
    cardinality: str = "one"
    #: Which renditions a representation-scope block applies to; empty means every one.
    purposes: tuple[str, ...] = ()


@dataclass(frozen=True)
class CatalogProfile:
    """A seeded schema profile: a name, its axis binding, and its mounts."""

    profile_id: str
    name: str
    axis: str
    axis_value: str
    mounts: tuple[CatalogMount, ...] = dataclass_field(default_factory=tuple)

    @property
    def mounted_block_ids(self) -> tuple[str, ...]:
        return tuple(m.block_id for m in self.mounts)


@dataclass(frozen=True)
class RetiredProfile:
    """A profile the platform used to ship and no longer does.

    Listing it here — rather than just deleting it from :data:`PROFILES` — does two things:

    * the seeder **removes it from environments that already have it** (the profile row and
      every mount under it, in the SYSTEM partition), so an upgraded environment converges on
      what a fresh one gets;
    * its id is **reserved forever**: a guard test refuses any active profile that reuses a
      retired id, because profile ids are identities that other records and logs point at.

    Only profiles can retire this way. See :data:`RETIRED_PROFILES` for why fields and blocks
    cannot, and `openwiki/runbooks/runbook-schema-catalog-changes.md` for the procedure.
    """

    profile_id: str
    name: str
    #: ISO date the retirement landed.
    retired_on: str
    #: Why — read by the next person who wonders whether to bring it back.
    reason: str


def _manifest(name: str) -> dict[str, Any]:
    return json.loads((MANIFEST_DIR / name).read_text(encoding="utf-8"))


def _tuples(record: dict[str, Any], *names: str) -> dict[str, Any]:
    """``record`` with each named list turned into the tuple the dataclass declares."""
    out = dict(record)
    for name in names:
        if out.get(name) is not None:
            out[name] = tuple(out[name])
    return out


def _load_field(record: dict[str, Any]) -> CatalogField:
    return CatalogField(**_tuples(record, "match", "allowed_values"))


def _load_block(record: dict[str, Any]) -> CatalogBlock:
    out = _tuples(record, "field_ids", "key_policy", "required")
    unknown = [fid for fid in out["field_ids"] if fid not in _FIELDS_BY_ID]
    if unknown:
        raise ValueError(f"Block {record['namespace']!r} references unknown fields {unknown}.")
    for name, model in (
        ("granularity_policy", GranularityPolicy),
        ("presentation", Presentation),
        ("relationship", RelationshipSpec),
    ):
        if out.get(name) is not None:
            out[name] = model.model_validate(out[name])
    return CatalogBlock(**out)


def _load_profile(record: dict[str, Any]) -> CatalogProfile:
    mounts = tuple(CatalogMount(**_tuples(m, "purposes")) for m in record["mounts"])
    return CatalogProfile(**{**record, "mounts": mounts})


CANONICAL_FIELDS: tuple[CatalogField, ...] = tuple(
    _load_field(r) for r in _manifest("fields.json")["fields"]
)
_FIELDS_BY_ID: dict[str, CatalogField] = {f.field_id: f for f in CANONICAL_FIELDS}
_FIELDS_BY_NAME: dict[str, CatalogField] = {f.name: f for f in CANONICAL_FIELDS}


def field_by_id(field_id: str) -> CatalogField:
    return _FIELDS_BY_ID[field_id]


def field_by_name(name: str) -> CatalogField:
    """Resolve a canonical field by name. ``KeyError`` on an unknown one."""
    return _FIELDS_BY_NAME[name]


#: The identity vocabularies, read off the fields that declare them so there is one list.
IDENTITY_KINDS: tuple[str, ...] = field_by_name("identityKind").allowed_values or ()
IDENTITY_LIFECYCLE_STATES: tuple[str, ...] = field_by_name("lifecycleState").allowed_values or ()
IDENTITY_VERIFICATION_STATES: tuple[str, ...] = (
    field_by_name("verificationState").allowed_values or ()
)

_BLOCKS_MANIFEST = _manifest("blocks.json")
SYSTEM_BLOCKS: tuple[CatalogBlock, ...] = tuple(_load_block(r) for r in _BLOCKS_MANIFEST["blocks"])
_BLOCKS_BY_ID: dict[str, CatalogBlock] = {b.block_id: b for b in SYSTEM_BLOCKS}
_BLOCKS_BY_NAMESPACE: dict[str, CatalogBlock] = {b.namespace: b for b in SYSTEM_BLOCKS}


def block_by_id(block_id: str) -> CatalogBlock:
    return _BLOCKS_BY_ID[block_id]


def block_by_namespace(namespace: str) -> CatalogBlock:
    """Resolve a block by the namespace it declares.

    The lookup any caller that used to spell ``"blk-technical-audio"`` should use. Ids
    are opaque literals in ``catalog/blocks.json``, so an id is no longer something a
    reader can write from memory — and pasting the UUID instead would recreate the
    hardcoded-literal coupling the portable ids removed, one indirection later.

    Raises:
        KeyError: an unregistered namespace. Refused rather than returning ``None``,
            because every caller here is asking about a block it believes exists.
    """
    return _BLOCKS_BY_NAMESPACE[namespace]


#: The three blocks every media profile mounts.
CORE_BLOCK_IDS: tuple[str, ...] = tuple(
    block_by_namespace(ns).block_id for ns in _BLOCKS_MANIFEST["core_block_namespaces"]
)
#: The entity and relationship blocks, in manifest order.
ONTOLOGY_BLOCK_IDS: tuple[str, ...] = tuple(
    b.block_id for b in SYSTEM_BLOCKS if b.scope in ONTOLOGY_SCOPE_VALUES
)
#: The embedded-standards facets (representation scope), in manifest order.
EMBEDDED_BLOCK_IDS: tuple[str, ...] = tuple(
    b.block_id for b in SYSTEM_BLOCKS if b.scope == "representation"
)
#: The segment-plane blocks, in manifest order.
SEGMENT_BLOCK_IDS: tuple[str, ...] = tuple(
    b.block_id for b in SYSTEM_BLOCKS if b.plane == "segment"
)


_PROFILES_MANIFEST = _manifest("profiles.json")
PROFILES: tuple[CatalogProfile, ...] = tuple(
    _load_profile(r) for r in _PROFILES_MANIFEST["profiles"]
)
_PROFILES_BY_NAME: dict[str, CatalogProfile] = {p.name: p for p in PROFILES}

#: ``{lane namespace: profile names}``. Segment lanes reach profiles through their own table
#: because a lane mount carries no position: spans sit on the asset timeline, which every
#: representation shares. A lane's path is its namespace and its cardinality is ``many``.
_LANE_MOUNT_IDS: dict[str, dict[str, str]] = _PROFILES_MANIFEST["segment_lanes"]
SEGMENT_LANE_MOUNTS: dict[str, tuple[str, ...]] = {
    namespace: tuple(by_profile) for namespace, by_profile in _LANE_MOUNT_IDS.items()
}

#: ``{facet namespace: profile names}``, read off the profiles that mount each facet.
EMBEDDED_FACET_MOUNTS: dict[str, tuple[str, ...]] = {
    block.namespace: tuple(
        p.name
        for p in PROFILES
        if any(m.block_id == block.block_id and m.path == block.namespace for m in p.mounts)
    )
    for block in SYSTEM_BLOCKS
    if block.scope == "representation"
}


def lane_mount_id(profile_name: str, namespace: str) -> str:
    """The frozen mount id of one segment lane on one profile. ``KeyError`` if not mounted."""
    return _LANE_MOUNT_IDS[namespace][profile_name]


def profile_by_name(name: str) -> CatalogProfile:
    """Resolve a profile by its axis value — the lookup callers use by name.

    Raises:
        KeyError: an unknown profile name. Refused rather than defaulted to `other`,
            because a typo silently compiling the fallback profile would produce a valid
            artifact describing the wrong media type.
    """
    return _PROFILES_BY_NAME[name]


def embedded_facets_for_profile(name: str) -> tuple[str, ...]:
    """The embedded-standards facet namespaces a media profile carries, in declaration order."""
    profile_by_name(name)  # raises KeyError on an unknown profile, before answering ()
    return tuple(
        namespace for namespace in EMBEDDED_FACET_MOUNTS if name in EMBEDDED_FACET_MOUNTS[namespace]
    )


def segment_lanes_for_profile(name: str) -> tuple[str, ...]:
    """The segment lane namespaces a media profile carries, in declaration order."""
    profile_by_name(name)  # raises KeyError on an unknown profile, before answering ()
    return tuple(
        namespace for namespace in SEGMENT_LANE_MOUNTS if name in SEGMENT_LANE_MOUNTS[namespace]
    )


def _check_profile_scope_compatibility() -> None:
    """Every catalog profile is an asset profile, so it may mount asset and representation
    blocks only — the same rule the mount route enforces (``SCHEMA-063``)."""
    scope_by_id = {block.block_id: block.scope for block in SYSTEM_BLOCKS}
    for profile in PROFILES:
        for mount in profile.mounts:
            scope = scope_by_id.get(mount.block_id)
            if scope not in ("asset", "representation"):
                raise ValueError(
                    f"Profile {profile.name!r} mounts {mount.block_id} (scope {scope!r}); an "
                    "asset profile mounts asset and representation blocks only."
                )
            if mount.purposes and scope != "representation":
                raise ValueError(
                    f"Profile {profile.name!r} mounts {mount.block_id} with purposes, which "
                    "only a representation block takes."
                )


_check_profile_scope_compatibility()

RETIRED_PROFILES: tuple[RetiredProfile, ...] = tuple(
    RetiredProfile(**r) for r in _PROFILES_MANIFEST["retired"]
)
