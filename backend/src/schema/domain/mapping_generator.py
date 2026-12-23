"""Generate the physical mapping from the field declaration.

The binding layer exists to reconcile two independently-authored things: a field
declaration and a physical mapping. This module removes the reconciliation problem
rather than solving it again — the mapping is **derived** from the declaration, so
there is no second artifact to disagree with.

**This is net-new construction, not a swap.** `_metadata_block`'s docstring claims
binding-derived sub-mappings are "merged in at revision-build time" and **no code
does that**: segment and entity `metadata` are `_metadata_block()` with *empty*
properties. So there is no generation path to replace — which is why this work is
large and why this module is the one the rest of it rests on.

Three documented binding bugs become **unreachable** rather than defended against,
and each was a reconciliation failure rather than a coding mistake:

============ ============================================================
Bug          Why it cannot recur
============ ============================================================
Bug 1        camelCase-vs-snake_case: the generator emits the path it was
             given, so there is no second spelling to disagree with
Bug 1c       `.keyword`-by-convention: the sub-field exists **because**
             `exact: true` was declared, not because a name suffix was
             appended somewhere
Bug 1d       sortable-not-filterable: both come from the same declaration,
             so a mapping that supports one and not the other cannot be
             produced
============ ============================================================

The declaration is four booleans — `freeText`, `exact`, `facet`, `sort` — and they
are **capabilities, not types**. That is the whole point: an author says what the
field is *for*, and the physical shape follows. Asking an author to choose between
`text` and `keyword` is asking them to make a Lucene decision to get a product
outcome, which is how the two drifted apart in the first place.

"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from domain.capability import RUNG_BOUND, RUNG_FLAT, RUNG_RESIDUAL, rung_for_field_type

__all__ = [
    "EditClass",
    "FieldSearchDeclaration",
    "array_item_type",
    "classify_edit",
    "generate_field_mapping",
    "generate_namespace_mapping",
    "loose_blob_mapping",
    "mapping_for_block_major",
]

#: The one mapping entry an open block's loose keys share when ``loose_blob_index`` is on:
#: ``metadata.{ns}._loose``. A flat object, so a word in any loose value is found by free-text
#: search and nothing is filterable or sortable (the flat rung's ceiling,
#: :func:`domain.capability.capabilities_for_rung`).
LOOSE_BLOB_PATH = "_loose"

#: The text field beside the blob. A `flat_object` cannot be a `copy_to` source, so the indexers
#: also write the words of the loose values here and this field feeds the free-text spine. It is
#: mapped only with the blob, so with the switch off a loose word is not found.
LOOSE_TEXT_PATH = "_loose_text"

#: Physical types whose mapping takes ``ignore_malformed`` on an open block, so an old loose
#: value that does not fit a newly named field is skipped instead of failing the document.
_MALFORMABLE_TYPES = frozenset({"double", "long", "date", "geo_point"})

#: The content index's free-text scoring spine — the ONE field a free-text query reads.
#:
#: Declared here as a literal rather than read from the content-index baselines
#: (``contracts/indexes``), because Schema and the indexes service are separate Lambda
#: packages and a cross-domain import would not resolve at runtime. It is the same string on both sides and a
#: test asserts that, which is the same arrangement the CDK event mirrors use.
#:
#: **A field declared searchable must feed the spine or it is not searchable.** The query path
#: reads one real field with one set of statistics (that is the whole point of a spine —
#: per-field statistics make scores incomparable), so a `text` mapping alone leaves the field
#: indexed, exactly matchable, and invisible to the free-text query the author was asking for.
#: Without `copy_to`, a field such as `regionCode` declared searchable is mapped with the
#: right type and still not found by a free-text query such as `q="EMEA-NORTH"`.
_SEARCH_TEXT_SPINE = "search_text"

#: Default `ignore_above` on a generated `.keyword`. Lucene refuses to index a term
#: longer than 32 766 bytes and **fails the whole document**, so an unbounded keyword
#: on author-supplied text turns one long value into a lost row. 256 matches the
#: hand-written mappings this generator replaces.
_KEYWORD_IGNORE_ABOVE = 256

#: Physical type per declared field type, for the **bound** rung. Keyed by the
#: author-facing type name from the frozen contract's `FieldType` enum.
_PHYSICAL_TYPE: dict[str, str | None] = {
    "string": "keyword",
    "text": "text",
    "number": "double",
    "integer": "long",
    "boolean": "boolean",
    "date": "date",
    # Lowercase `datetime`, matching `field_types.ALLOWED_FIELD_TYPES` and therefore
    # every stored field record. An earlier contract had said
    # `dateTime` — a case difference that would have rejected the whole existing corpus.
    "datetime": "date",
    "enum": "keyword",
    # Structural types. Their sub-shapes are declared by the compiler and are not
    # generated field-by-field here, because their properties are fixed by the
    # platform rather than by an author.
    "timecode": "object",
    "timerange": "object",
    "boundingBox": "object",
    "object": "object",
    # A geo point. Live and load-bearing: sole member of `GEO_FIELD_TYPES`, with its own
    # ADR, driving the map-binding validator and the wizard's location
    # signal. OpenSearch's native `geo_point` accepts several input shapes and
    # is what makes a distance filter expressible at all.
    "geoPoint": "geo_point",
    # A typed pointer, stored as `{targetBlockId, targetFieldId}` DATA. Mapping it to
    # a bare `keyword` would hand OpenSearch a dict for a keyword field, which is a
    # `mapper_parsing_exception` that fails **the whole document** — one reference
    # field would silently cost the entire row.
    "reference": "object",
    # `array` has NO physical type of its own: in OpenSearch any field type holds an
    # array natively, so the mapping is the ITEM's mapping. Resolved from
    # `item_type` rather than listed here.
    "array": None,
    # The flat rung's type. One mapping entry however many keys it holds.
    "openMap": "flat_object",
}

#: Sub-properties of a `reference`. Fixed by the platform (the contract spells the
#: pointer out), so an author never declares them.
_REFERENCE_PROPERTIES: dict[str, Any] = {
    "targetBlockId": {"type": "keyword"},
    "targetFieldId": {"type": "keyword"},
}


@dataclass(frozen=True)
class FieldSearchDeclaration:
    """What a field is **for**, as the author declares it.

    Four capabilities, not a physical type. An author choosing between `text` and
    `keyword` is making a Lucene decision to get a product outcome, which is exactly
    how the declaration and the mapping came to disagree.

    ``rung`` is not author-declared — it follows from the field's type and its
    placement — but it is carried here because it is a **ceiling**: a
    flat-rung field cannot be given `facet` or `sort` however it was declared, and
    the generator must not emit a mapping that implies otherwise.
    """

    name: str
    field_type: str
    free_text: bool = False
    exact: bool = False
    facet: bool = False
    sort: bool = False
    rung: str = RUNG_BOUND
    #: Author-supplied cap on indexed term length. Defaults per the note above.
    ignore_above: int = _KEYWORD_IGNORE_ABOVE
    #: Required when ``field_type`` is ``array``. Arrays are implicit in OpenSearch —
    #: any field type holds one natively — so an array's mapping IS its item's
    #: mapping, and without this there is nothing to generate.
    item_type: str | None = None
    #: Set for a field of an OPEN block: its numeric, date and geo mappings carry
    #: ``ignore_malformed``, because a loose value stored before the field was named may not fit.
    ignore_malformed: bool = False

    @property
    def needs_keyword(self) -> bool:
        """Whether an exact sub-field or type is required.

        `facet` and `sort` both need an exact term, so declaring either implies
        `exact` — **Bug 1d** was precisely a mapping that supported sort and not
        filter, which cannot be produced when all three read the same source.
        """
        return self.exact or self.facet or self.sort

    @classmethod
    def from_capability(
        cls,
        *,
        name: str,
        field_type: str,
        capability: dict[str, Any],
        rung: str = RUNG_BOUND,
        item_type: str | None = None,
        ignore_malformed: bool = False,
    ) -> FieldSearchDeclaration:
        """Build a declaration from the contract's ``Capability`` object.

        The contract carries `searchable` / `filterable` / `sortable` /
        `matchStrategies`; this module's four capabilities are the same information
        named for what an author wants. Translating in **one** place is the point — a
        second hand-maintained correspondence between the two vocabularies would be a
        fresh instance of exactly the drift Bug 1 was.

        `filterable` maps to `exact` **and** `facet` because a filterable field needs
        an exact term and a facet is a terms aggregation over that same term; the
        contract does not separate them and inventing a distinction here would let a
        field be filterable but not facetable, which is Bug 1d's shape again.
        """
        strategies = set(capability.get("matchStrategies") or ())
        filterable = bool(capability.get("filterable"))
        return cls(
            name=name,
            field_type=field_type,
            # `term` alone is an exact match, not free text — only the analysed
            # strategies imply an analysed field.
            free_text=bool(capability.get("searchable"))
            and bool(strategies - {"term"} or not strategies),
            exact=filterable,
            facet=filterable,
            sort=bool(capability.get("sortable")),
            rung=rung,
            item_type=item_type,
            ignore_malformed=ignore_malformed,
        )


def generate_field_mapping(declaration: FieldSearchDeclaration) -> dict[str, Any]:
    """The physical mapping for one declared field.

    Raises:
        ValueError: an unknown field type. Not a silent fallback to `keyword`: a
            guessed physical type is how a numeric field ends up sorting
            lexicographically, which is silently wrong rather than broken.
    """
    if declaration.field_type not in _PHYSICAL_TYPE:
        raise ValueError(
            f"Field {declaration.name!r} declares unknown type "
            f"{declaration.field_type!r}. Guessing a physical type is how a numeric "
            "field ends up sorting lexicographically — silently wrong rather than "
            "broken — so this refuses instead."
        )

    if declaration.rung == RUNG_RESIDUAL:
        # Stored, not indexed. `enabled: False` rather than omitting the property,
        # so the shape is declared and a later promotion is a mapping change with a
        # visible before state rather than an addition out of nowhere.
        return {"type": "object", "enabled": False}

    if declaration.rung == RUNG_FLAT or declaration.field_type == "openMap":
        # One entry however many keys. Nothing else is emitted: a `fields` block on a
        # `flat_object` is not supported, and `copy_to` **cannot source from one**
        # (mapper_parsing_exception), which is why the generator writes the extension
        # text field explicitly.
        return {"type": "flat_object"}

    physical = _PHYSICAL_TYPE[declaration.field_type]

    if declaration.field_type == "array":
        # An array's mapping IS its item's mapping — arrays are implicit in
        # OpenSearch. Refused rather than guessed for the same reason an unknown type
        # is: a numeric array mapped as `keyword` sorts lexicographically.
        if not declaration.item_type:
            raise ValueError(
                f"Field {declaration.name!r} declares type 'array' with no item_type. "
                "Arrays are implicit in OpenSearch — any field type holds one — so an "
                "array's mapping is its item's mapping and there is nothing to "
                "generate without it."
            )
        if declaration.item_type == "array":
            raise ValueError(
                f"Field {declaration.name!r} declares an array of arrays. OpenSearch "
                "flattens nested arrays, so the inner array is not a distinct level "
                "and the declaration would not mean what it says."
            )
        return generate_field_mapping(
            replace(declaration, field_type=declaration.item_type, item_type=None)
        )

    if declaration.field_type == "reference":
        # The pointer's sub-shape is platform-fixed, so an author never declares it.
        # `dynamic: False` because there is no third key a reference could grow.
        return {
            "type": "object",
            "dynamic": False,
            # deepcopy, not dict(): a shallow copy shares the inner
            # `{"type": "keyword"}` dicts, so mutating one reference field's mapping
            # would change every other reference field in the index.
            "properties": deepcopy(_REFERENCE_PROPERTIES),
        }

    if physical == "object":
        # Structural types keep their platform-fixed sub-shape; the compiler declares
        # it. Emitting properties here would put the same shape in two places.
        return {"type": "object"}

    if declaration.free_text and declaration.needs_keyword:
        # BOTH needed, so `text` with an exact sub-field. The sub-field exists
        # **because `exact` was declared** — not because something appended
        # `.keyword` by convention, which is Bug 1c.
        #
        # `copy_to` the spine for the same reason the branch below does: declaring the field
        # searchable is a request to find it by typing words, and the query path reads the
        # spine.
        return {
            "type": "text",
            "copy_to": _SEARCH_TEXT_SPINE,
            "fields": {"keyword": {"type": "keyword", "ignore_above": declaration.ignore_above}},
        }

    if declaration.free_text:
        # Analysed only. No `.keyword`, so an exact filter on it is impossible rather
        # than silently analysed — which is the honest outcome for a field nobody
        # declared as exact.
        #
        # `copy_to` the spine: a free-text field that does not feed it is analysed and
        # unreachable, which is the most confusing of the three possible outcomes — the author
        # ticked "searchable", the mapping says `text`, and searching finds nothing.
        return {"type": "text", "copy_to": _SEARCH_TEXT_SPINE}

    if physical == "text":
        # Declared `text` but not free-text: the author wants the value stored and
        # exactly matchable, so `keyword` is the truthful physical type.
        return {"type": "keyword", "ignore_above": declaration.ignore_above}

    if physical == "keyword":
        return {"type": "keyword", "ignore_above": declaration.ignore_above}

    if declaration.ignore_malformed and physical in _MALFORMABLE_TYPES:
        return {"type": physical, "ignore_malformed": True}
    return {"type": physical}


def loose_blob_mapping() -> dict[str, Any]:
    """The ``_loose`` entry: one flat object holding every loose key of an open block."""
    return {"type": "flat_object"}


def generate_namespace_mapping(
    declarations: list[FieldSearchDeclaration],
    *,
    loose_blob: bool = False,
) -> dict[str, Any]:
    """The `metadata.{namespace}` sub-mapping for one block's declared fields.

    This is the block that `_metadata_block`'s docstring claimed was "merged in at
    revision-build time" and that nothing produced — segment and entity `metadata`
    ship with **empty** properties, which is why ~31 declared asset fields could
    never be bound: gate 3 of `validate_binding` required a physical target to exist,
    and there was none.

    ``dynamic: False`` is kept, deliberately. With a generator there is no reason to
    let OpenSearch infer a mapping, and inference is what produces a field per
    distinct key across all tenants.
    """
    properties: dict[str, Any] = {}
    for declaration in declarations:
        properties[declaration.name] = generate_field_mapping(declaration)
    if loose_blob:
        properties[LOOSE_BLOB_PATH] = loose_blob_mapping()
        properties[LOOSE_TEXT_PATH] = {"type": "text", "copy_to": _SEARCH_TEXT_SPINE}
    return {"type": "object", "dynamic": False, "properties": properties}


class EditClass(StrEnum):
    """Whether a declaration edit can be applied in place.

    The distinction is physical, not editorial: **Lucene mappings are immutable**, so
    a change that alters an existing field's type or analysis cannot be applied to an
    existing index at all. Calling such an edit "additive" does not make it possible;
    it makes the failure arrive at `put_mapping` time with a stack trace instead of at
    authoring time with an explanation.
    """

    #: A new field, or a new sub-field on an existing one. Applied with
    #: ``put_mapping``; no reindex.
    ADDITIVE = "additive"
    #: Changes an existing field's type or analysis. Needs a new block major and a
    #: reindex.
    BREAKING = "breaking"
    #: Nothing physical changed.
    NO_OP = "no_op"


def classify_edit(
    before: FieldSearchDeclaration | None,
    after: FieldSearchDeclaration,
) -> EditClass:
    """Classify a declaration edit as additive, breaking or a no-op.

    Args:
        before: The previous declaration, or ``None`` for a newly declared field.
        after: The new declaration.

    The rules follow from what Lucene will accept:

    * **A new field is additive.** ``put_mapping`` adds it; existing documents simply
      have no value for it.
    * **Adding a sub-field is additive** — gaining ``.keyword`` is a new mapping
      entry, not a change to an existing one. Existing documents are not re-analysed,
      so the sub-field is empty until a reindex, which is why the *offer* is gated on
      the reindex rather than on the mapping write.
    * **Removing a capability is additive**, and deliberately so: the mapping is left
      in place because it cannot be reclaimed, and the *offer* is what is withdrawn.
      That asymmetry is surfaced in the UI rather than discovered.
    * **A physical type change is breaking.** Full stop — no amount of care makes a
      `keyword` into a `long` in place.
    * **Gaining or losing `free_text` is breaking**, because it changes whether the
      field is analysed, and analysis is baked into the index at write time.
    """
    if before is None:
        return EditClass.ADDITIVE

    before_mapping = generate_field_mapping(before)
    after_mapping = generate_field_mapping(after)
    if before_mapping == after_mapping:
        return EditClass.NO_OP

    if before_mapping.get("type") != after_mapping.get("type"):
        return EditClass.BREAKING

    before_fields = set(before_mapping.get("fields", {}))
    after_fields = set(after_mapping.get("fields", {}))
    if before_fields - after_fields:
        # A sub-field disappeared from the declaration. The mapping keeps it — it
        # cannot be reclaimed — so nothing physical changes and the edit is additive
        # in Lucene terms even though the author removed something.
        return EditClass.ADDITIVE
    if after_fields - before_fields:
        return EditClass.ADDITIVE

    # Same type, same sub-fields, different options (`ignore_above`). Applying a
    # narrower `ignore_above` does not re-analyse existing documents, so it is
    # additive at the mapping level.
    return EditClass.ADDITIVE


def array_item_type(constraints: dict[str, Any] | None) -> str | None:
    """An array field's item type NAME, whichever way its ``constraints.items`` spells it.

    Two shapes are stored. The catalog seeds a type name (``"timecode"``), and an author may
    write the item schema out (``{"type": "timecode"}``), which the block compiler takes
    verbatim. Every reader that needs the item TYPE reads it through here, so the search
    mapping and the publish-time path-type check see the same name for both spellings, and
    a dict never reaches a code path that indexes by type name.

    Returns ``None`` when no type name is declared (absent, empty, or a dict without a
    string ``type``); the mapping generator refuses that rather than guessing.
    """
    items = (constraints or {}).get("items")
    if isinstance(items, dict):
        items = items.get("type")
    return items if isinstance(items, str) and items else None


# ---------------------------------------------------------------------------
# The one derivation of a published major's physical mapping
# ---------------------------------------------------------------------------


def mapping_for_block_major(
    *,
    references: Iterable[Any],
    resolved_fields: Iterable[Any],
    indexing: Mapping[str, Any] | None = None,
    loose_blob_index: bool = False,
    open: bool = False,  # noqa: A002 - the block's own word for it
) -> tuple[dict[str, Any], list[str], dict[str, str]]:
    """The physical ``metadata.{namespace}`` sub-mapping a published major requires.

    Returns ``(mapping, queryable field names, wire name -> minted field id)`` — exactly the three
    things ``BlockVersionPublished`` carries.

    **Lives in the domain because there are two publishers, and two derivations of one fact is the
    Bug-1 shape.** The route publishes a tenant-authored major; the catalog seeder publishes the
    platform's fourteen. Both must produce byte-identical mappings for identical declarations, or a
    seeded namespace and an authored one would be queryable in different ways — and nothing in either
    service would say so. The seeder cannot import the route (it excludes ``api/**`` from its
    package), so before this existed the only way to give it a mapping was to write the derivation a
    second time.

    ``FieldSearchDeclaration.from_capability`` stays the single translation point between the
    contract's ``searchable``/``filterable``/``sortable`` vocabulary and the generator's
    ``freeText``/``exact``/``facet``/``sort`` capabilities.

    The wire ``name`` comes from the **reference**, not the field record: one field may appear under
    different names in different blocks, and the mapping must use the name the documents will
    actually carry.

    Args:
        references: The major's ``BlockFieldReference`` objects, in order.
        resolved_fields: The ``Field`` records those references resolve to. A reference with no
            record is SKIPPED rather than guessed — publish has already refused that case, and the
            seeder only ever passes records it just read.

    Only a named field with an effective flag gets a typed path: its creation-time floor plus
    whatever the block's ``indexing`` setting (``{field name: IndexFlags}``) turned on. A field
    with no flag is stored only. ``loose_blob_index`` adds the one ``_loose`` entry, and only
    for an ``open`` block, which is also the only block whose numeric, date and geo mappings
    carry ``ignore_malformed``.

    Raises:
        ValueError: From the generator, for a declaration it cannot map (unknown type, array with
            no declared item type). Propagated rather than swallowed so the caller decides whether
            an unmappable field fails a publish or is logged and skipped.
    """
    by_id = {field.field_id: field for field in resolved_fields}
    declarations: list[FieldSearchDeclaration] = []
    queryable: list[str] = []
    field_ids: dict[str, str] = {}

    for reference in references:
        field_record = by_id.get(reference.field_id)
        if field_record is None:
            continue
        floor = field_record.capability_floor
        turned_on = (indexing or {}).get(reference.name)
        capability = {
            name: bool(getattr(floor, name)) or bool(turned_on and getattr(turned_on, name, False))
            for name in ("searchable", "filterable", "sortable")
        }
        if not any(capability.values()):
            # Named but not flagged: stored, never typed in the index.
            continue
        capability["matchStrategies"] = list(floor.match_strategies or [])
        declarations.append(
            FieldSearchDeclaration.from_capability(
                name=reference.name,
                field_type=field_record.type,
                capability=capability,
                rung=rung_for_field_type(field_record.type),
                # Arrays are implicit in OpenSearch, so an array's mapping IS its item's mapping
                # and the generator refuses without this rather than guessing.
                item_type=array_item_type(field_record.constraints),
                ignore_malformed=open,
            )
        )
        field_ids[reference.name] = field_record.field_id
        queryable.append(reference.name)

    mapping = generate_namespace_mapping(declarations, loose_blob=bool(loose_blob_index and open))
    return mapping, queryable, field_ids
