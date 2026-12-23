"""The seeded platform catalog: canonical fields and system blocks.

The catalog is **data**. ``catalog/fields.json`` and ``catalog/blocks.json`` beside this
module hold every record the seeder writes, with their frozen ids; this module loads them once at import into the dataclasses below and
refuses a manifest that breaks an invariant. The domain layer ships ``domain/`` whole, so
the manifests reach the Lambda with the code that reads them.

**Fields are declared once and referenced by id.** Two blocks referencing one
``fld-…`` duration means "duration" means one thing platform-wide and a query written
against it is portable. It does **not** save mapping slots: budget is consumed per block
path, so ``technical.video.duration`` and ``technical.audio.duration`` are two fields
whether or not they share a definition. A referenced field is immutable, so a block holds
a bare ``fieldId`` and there is no version to pin.

**Ids are frozen literals in the manifests.** ``uuid4`` at import would break the seeded
catalog's one hard requirement, stability across redeploys, and a ``uuid5`` of the name
would make a rename change the id. A re-run must find the record it wrote, not mint a second one.

**Segment lanes are blocks** with ``plane="segment"``, each carrying its
``GranularityPolicy`` on the block and the media types it applies to in ``applies_to``.

**Each block says whether it is open and what it applies to.** ``open`` is part of the block's
version (an open block accepts loose keys). ``applies_to`` is a block setting: the media types
an asset-plane, representation or segment block shows for, where empty means every media type.

To change the catalog, edit the manifests and follow
``openwiki/runbooks/runbook-schema-catalog-changes.md``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from domain.errors import FieldUnitInvalidError, SchemaValidationError
from domain.field_types import (
    assert_display_names,
    assert_item_label,
    assert_unit_fits_type,
    assert_value_names,
)
from domain.granularity_policy import GranularityPolicy
from domain.presentation import (
    MAX_DISPLAY_FIELD_NAMES,
    Presentation,
    assert_field_jobs_allowed,
    assert_field_jobs_resolve,
    type_presentation_fields_present,
)
from domain.records import RelationshipSpec
from domain.relationship import validate_relationship_spec
from domain.source_tag import validate_source_tag
from domain.vocabulary import ONTOLOGY_NAMESPACE_PATTERN

__all__ = [
    "CANONICAL_FIELDS",
    "EMBEDDED_BLOCK_IDS",
    "REPRESENTATION_BLOCK_IDS",
    "IDENTITY_KINDS",
    "IDENTITY_LIFECYCLE_STATES",
    "IDENTITY_VERIFICATION_STATES",
    "MANIFEST_DIR",
    "ONTOLOGY_BLOCK_IDS",
    "ONTOLOGY_NAMESPACE_PATTERN",
    "REFRAME_CROP_FIELD_NAMES",
    "REFRAME_CROP_PRESETS",
    "SEGMENT_BLOCK_IDS",
    "SYSTEM_BLOCKS",
    "CatalogBlock",
    "CatalogField",
    "CatalogFieldRef",
    "block_by_id",
    "block_by_namespace",
    "field_by_id",
    "field_by_name",
]

#: Where the two manifests live. Exported so the seeder fingerprint and the tests read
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
    #: The display name in other languages, locale to text (see ``assert_display_names``). The
    #: English text stays ``display_name``; a screen reads its own language first.
    display_names: dict[str, str] = field(default_factory=dict)
    #: For an ``enum`` field: ``{value: {locale: text}}``, the display name of each value (see
    #: ``assert_value_names``). Only values in ``allowed_values``.
    value_names: dict[str, dict[str, str]] = field(default_factory=dict)
    #: For a list of objects: the item keys a screen joins to draw one item, in order (see
    #: ``assert_item_label``). Empty for any other field.
    item_label: tuple[str, ...] = ()
    #: Prose for the field, carried onto the seeded ``Field`` record.
    #:
    #: One description per FIELD rather than per declaration, which is the shape: a retired-model
    #: schema declared its fields inline and could describe the same field differently in
    #: every schema, so the note that mattered was the one the reader happened to open. Here
    #: `seasonNumber` explains itself once for every block that uses it. The seeder used to
    #: hardcode ``description=""``, which meant a catalog field could not say anything at all.
    description: str = ""
    #: What a number field measures: one of :class:`~domain.field_types.FieldUnit`, on a
    #: ``number`` or ``integer`` field only. Checked at load in ``__post_init__``.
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
        try:
            assert_unit_fits_type(self.field_type, self.unit, name=self.name)
            assert_display_names(self.display_names, name=self.name)
            assert_value_names(
                self.value_names,
                self.field_type,
                list(self.allowed_values) if self.allowed_values else None,
                name=self.name,
            )
            assert_item_label(self.item_label, self.field_type, self.item_type, name=self.name)
        except (FieldUnitInvalidError, SchemaValidationError) as exc:
            raise ValueError(str(exc)) from exc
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
        # block compiler, member tightenings and conflict detection all read that key). In the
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
class CatalogFieldRef:
    """A block's reference to a canonical field.

    ``source_tag`` is the raw tag path that fills the field on a per-file block, or ``None``
    when the field is not filled from tags.
    """

    field_id: str
    source_tag: str | None = None


@dataclass(frozen=True)
class CatalogBlock:
    """A system block: a namespace, a major, and references to canonical fields.

    ``open`` is the version's closure switch; ``applies_to`` is the block setting that decides
    which media types the block shows for (empty means all). Entity blocks leave ``applies_to``
    empty: they define a type.
    """

    block_id: str
    namespace: str
    major: int
    plane: str
    field_refs: tuple[CatalogFieldRef, ...]
    open: bool = False
    applies_to: tuple[str, ...] = ()
    #: The ``loose_blob_index`` block setting the seeder writes with the block's config row.
    #: Derived from the namespace (see :data:`LOOSE_BLOB_NAMESPACE_PREFIXES`), never authored per
    #: block, and only ever true on an open block.
    loose_blob_index: bool = False
    #: How this lane turns source facts into retrieval units.
    #:
    #: **On the block, and only on the block**, so two uses of one lane cannot chunk
    #: differently and emit *incomparable* units: comparability is what makes an ASR lane and
    #: a human-corrected lane rankable against each other at all.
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
        for ref in self.field_refs:
            validate_source_tag(ref.source_tag, scope=self.scope)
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
        # The display settings are block-rendering settings, valid on every scope, and a
        # segment block's row fields are its own, so they are set aside before the
        # type-default rule below looks at the rest.
        remainder = None
        if self.presentation is not None:
            remainder = self.presentation.model_copy(
                update={"field_display": [], "unnamed_keys": "more"}
            )
        # A relationship type has no type-default presentation; its ontology
        # annotation is the one presentation fact it may carry.
        if (
            self.scope != "entity"
            and remainder is not None
            and remainder != Presentation()
            and (self.scope != "relationship" or type_presentation_fields_present(remainder))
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
        if self.presentation is not None:
            listed = [entry.name for entry in self.presentation.field_display]
            missing = [name for name in listed if name not in names]
            if missing:
                raise ValueError(
                    f"Block {self.namespace!r} lists {missing} in presentation.field_display, "
                    "which are not fields of the block."
                )
            if len(set(listed)) != len(listed):
                raise ValueError(
                    f"Block {self.namespace!r} repeats a name in presentation.field_display."
                )
            if len(listed) > MAX_DISPLAY_FIELD_NAMES:
                raise ValueError(
                    f"Block {self.namespace!r} lists more than {MAX_DISPLAY_FIELD_NAMES} "
                    "fields in presentation.field_display."
                )
            # Every job is legal here: on this scope and plane, held once, on a field of the
            # block, and on a type the job accepts. The catalog is where a wrong job is cheapest
            # to find, so it is refused at import rather than at the first publish.
            types = {
                _FIELDS_BY_ID[ref.field_id].name: _FIELDS_BY_ID[ref.field_id].field_type
                for ref in self.field_refs
            }
            try:
                assert_field_jobs_allowed(self.presentation, self.scope, self.plane)
                assert_field_jobs_resolve(self.presentation, self.scope, set(names), types)
            except Exception as exc:  # noqa: BLE001 — re-raised as the catalog's own error
                raise ValueError(f"Block {self.namespace!r}: {exc}") from exc

    @property
    def field_ids(self) -> tuple[str, ...]:
        return tuple(ref.field_id for ref in self.field_refs)

    @property
    def token(self) -> str:
        return f"{self.namespace}@{self.major}"

    @property
    def fields(self) -> tuple[CatalogField, ...]:
        return tuple(_FIELDS_BY_ID[fid] for fid in self.field_ids)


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
    return CatalogField(**_tuples(record, "match", "allowed_values", "item_label"))


#: Open system blocks in these namespaces index their loose keys as one word-search blob: what
#: a probe or an embedded-tag reader finds beyond the named fields is worth finding by word.
LOOSE_BLOB_NAMESPACE_PREFIXES: tuple[str, ...] = ("technical.", "embedded.")


def _load_block(record: dict[str, Any]) -> CatalogBlock:
    out = _tuples(record, "key_policy", "required", "applies_to")
    out["loose_blob_index"] = bool(record.get("open")) and record["namespace"].startswith(
        LOOSE_BLOB_NAMESPACE_PREFIXES
    )
    out["field_refs"] = tuple(CatalogFieldRef(**ref) for ref in record["field_refs"])
    unknown = [ref.field_id for ref in out["field_refs"] if ref.field_id not in _FIELDS_BY_ID]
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


#: The entity and relationship blocks, in manifest order.
ONTOLOGY_BLOCK_IDS: tuple[str, ...] = tuple(
    b.block_id for b in SYSTEM_BLOCKS if b.scope in ONTOLOGY_SCOPE_VALUES
)
#: Every per-file block (representation scope): the embedded facets and the technical blocks.
REPRESENTATION_BLOCK_IDS: tuple[str, ...] = tuple(
    b.block_id for b in SYSTEM_BLOCKS if b.scope == "representation"
)
#: The embedded-standards facets, in manifest order.
EMBEDDED_BLOCK_IDS: tuple[str, ...] = tuple(
    b.block_id for b in SYSTEM_BLOCKS if b.namespace.startswith("embedded.")
)
#: The segment-plane blocks, in manifest order.
SEGMENT_BLOCK_IDS: tuple[str, ...] = tuple(
    b.block_id for b in SYSTEM_BLOCKS if b.plane == "segment"
)
