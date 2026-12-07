"""Compile an effective mount table to one Draft 2020-12 artifact.

One ``$defs`` entry per block, referenced by ``$ref`` at each mount, with three
mechanics that were settled **against the validator the consumer
side actually runs** rather than against the specification:

* **Closure goes on the object the block occupies.** ``cardinality: one`` gets
  ``unevaluatedProperties: false`` as a sibling of the ``$ref``; ``cardinality:
  many`` gets it **inside ``items``**; a root mount compiles to ``allOf: [{$ref}]``
  plus closure at the root. Emitting it beside ``items`` on the *array* schema —
  the shape the design originally drew — is a **silent no-op**, because
  ``unevaluatedProperties`` applies to the instance location where it appears and
  an array is not an object. Every unknown property inside every array item would
  be accepted and nothing would error.
* **``"_block": {"const": "{namespace}@{major}"}``** is declared inside the
  ``$defs`` entry, so the ``$ref``'s annotation marks it evaluated before the
  closure runs — the two mechanics do not collide. The ``const``
  makes a *wrong* stamp a validation failure rather than a convention violation,
  which is what lets the stamp be trusted for capability joins and error grouping.
* **Blocks are open internally** — never ``additionalProperties: false``, which
  cannot see ``$ref``-introduced properties and would reject every field a
  referenced block contributes.

Two things this compiler never emits. **``$dynamicRef``**: the indirection buys
nothing here and no two validators agree on its annotation behaviour. And
**``additionalProperties: false`` anywhere**, for the reason above.

``x-medialake-capabilities`` is keyed ``(blockId, fieldId)``, so a block mounted
twice yields **one** entry — which is exactly why a mount may not tighten a
capability flag: there is one slot for the answer.

"""

from __future__ import annotations

from typing import Any

from domain.errors import MountShapeUndeclaredError, ZeroResolvedFieldsError
from domain.hashing import canonical_hash
from domain.mount_table import (
    COMPILER_FORMAT_VERSION,
    CacheKeyInputs,
    EffectiveMountTable,
    mount_key,
)
from domain.path_resolver import ResolvedBlockField, resolve_paths
from domain.records import Block, BlockVersion, Mount, block_major_token
from domain.vocabulary import Cardinality, MountKind, Rung, Scope

__all__ = [
    "COMPILED_SCHEMA_DIALECT",
    "compile_block_major",
    "compile_composition",
    "compute_artifact_hash",
    "field_to_json_schema",
]

COMPILED_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"

#: The stamp property. Underscore-prefixed so it cannot collide with a field wire
#: name, which the field-name pattern forbids from starting with one.
BLOCK_STAMP = "_block"


def field_to_json_schema(field: ResolvedBlockField) -> dict[str, Any]:
    """Map one resolved field to its JSON Schema fragment.

    The temporal and spatial types are **structural and not interchangeable with
    the obvious guesses** — a ``timerange`` is ``startTime`` + ``duration``, never
    start + end, because a start/end pair cannot express an open-ended range and
    forces duration to be re-derived on every operation. Their shapes are pinned
    in the frozen contract (``RationalTime``, ``TimeRange``, ``BoundingBox``) and
    reproduced here rather than referenced, because a compiled artifact has to
    stand alone at a consumer that never reads the OpenAPI document.
    """
    return _schema_for_type(field.field_type, field.constraints or {})


def _schema_for_type(field_type: str, constraints: dict[str, Any]) -> dict[str, Any]:
    """One field type plus its constraints as a JSON Schema fragment.

    Split out of :func:`field_to_json_schema` so an array's ``items`` can be built by
    the **same** code that builds a top-level field. ``_subtype_schema`` used to carry
    its own scalar-only map, which meant an array of any structural type — a relationship
    that occurs at several timecodes being the case that matters — compiled to
    ``items: {type: "string"}``. That validates, publishes, and rejects every real
    payload at write time, which is the worst available failure mode: the artifact looks
    authored and is wrong.
    """
    constraints = constraints or {}

    def _with_bounds(schema: dict[str, Any], *keys: str) -> dict[str, Any]:
        for key in keys:
            if constraints.get(key) is not None:
                schema[key] = constraints[key]
        return schema

    if field_type in ("string", "text"):
        return _with_bounds({"type": "string"}, "minLength", "maxLength", "pattern")
    if field_type == "number":
        return _with_bounds({"type": "number"}, "minimum", "maximum")
    if field_type == "integer":
        return _with_bounds({"type": "integer"}, "minimum", "maximum")
    if field_type == "boolean":
        return {"type": "boolean"}
    if field_type == "date":
        return {"type": "string", "format": "date"}
    if field_type == "dateTime":
        return {"type": "string", "format": "date-time"}
    if field_type == "enum":
        values = constraints.get("enum")
        if values is None:
            # An OPEN enum: no closed set declared (codec, container, colorSpace…). It
            # compiled to ``enum: []``, which matches nothing, so every open enum in the
            # catalog was unwritable the moment compiled validation ran. An explicit empty
            # list is different and kept: it is a tightening meet with no survivors, which
            # conflict detection reports.
            return {"type": "string"}
        # Sorted so the artifact is byte-stable: the declared order of an enum is
        # not part of its meaning, but it would be part of the hash.
        return {"type": "string", "enum": sorted(values)}
    if field_type == "array":
        return _with_bounds(
            {"type": "array", "items": _subtype_schema(constraints.get("items"))},
            "minItems",
            "maxItems",
        )
    if field_type == "object":
        # Open internally, like a block: a nested object's declared properties are
        # a floor, and closing it here would reject an extension slot's contents.
        return {"type": "object"}
    if field_type == "openMap":
        # The middle rung. One mapping entry however many keys it holds, so the
        # values are unconstrained by design — constraining them would imply a
        # per-key mapping, which is the thing openMap exists to avoid.
        return {"type": "object"}
    if field_type == "reference":
        return {
            "type": "object",
            "properties": {
                "targetBlockId": {"type": "string"},
                "targetFieldId": {"type": "string"},
            },
            "required": ["targetBlockId"],
        }
    if field_type == "timecode":
        return _rational_time_schema()
    if field_type == "timerange":
        return {
            "type": "object",
            "properties": {
                "startTime": _rational_time_schema(),
                "duration": _rational_time_schema(),
            },
            "required": ["startTime", "duration"],
        }
    if field_type == "boundingBox":
        return {
            "type": "object",
            "properties": {
                "x": {"type": "number", "minimum": 0, "maximum": 1},
                "y": {"type": "number", "minimum": 0, "maximum": 1},
                "w": {"type": "number", "minimum": 0, "maximum": 1},
                "h": {"type": "number", "minimum": 0, "maximum": 1},
            },
            "required": ["x", "y", "w", "h"],
        }
    # An unknown type compiles to an unconstrained schema rather than raising:
    # the field type vocabulary is validated at authoring time, and failing
    # compilation here would take an entire tenant's composition down over one
    # field.
    return {}


def _rational_time_schema() -> dict[str, Any]:
    """``RationalTime``: a value and a rate, with the exact rational available.

    ``rateNum``/``rateDen`` exist because NTSC rates are not representable as
    floats — 24000/1001 is the canonical case — and rounding a rate silently
    shifts every timecode derived from it. ``dropFrame`` is display-only.
    """
    return {
        "type": "object",
        "properties": {
            "value": {"type": "number"},
            "rate": {"type": "number"},
            "rateNum": {"type": "integer"},
            "rateDen": {"type": "integer"},
            "dropFrame": {"type": "boolean"},
            "anchor": {"type": "string"},
        },
        "required": ["value", "rate"],
    }


def _subtype_schema(subtype: Any) -> dict[str, Any]:
    """The ``items`` schema for an array field.

    A declared dict is taken verbatim (an author may write the item schema out). A type
    NAME is routed through :func:`_schema_for_type`, so ``timecode`` yields a RationalTime
    object and ``timerange`` a TimeRange — not the ``{"type": "string"}`` this returned for
    every non-scalar before. The scalar fast path is kept because it also fixes the
    ``dateTime`` spelling, which differs from the field-type vocabulary's ``datetime``.

    The string fallback survives only for a genuinely unrecognised name: changing it to an
    unconstrained schema would quietly widen arrays that rely on it today.
    """
    if isinstance(subtype, dict):
        return subtype
    scalars = {
        "string": {"type": "string"},
        "number": {"type": "number"},
        "integer": {"type": "integer"},
        "boolean": {"type": "boolean"},
        "date": {"type": "string", "format": "date"},
        "dateTime": {"type": "string", "format": "date-time"},
    }
    name = str(subtype)
    if name in scalars:
        return scalars[name]
    structural = _schema_for_type(name, {})
    return structural or {"type": "string"}


def _defs_entry(
    block: Block, major: int, fields: list[ResolvedBlockField], extension_slot: str | None
) -> dict[str, Any]:
    """One ``$defs`` entry: the stamp, the block's properties, and its slot.

    Deliberately **not** closed. ``additionalProperties: false`` here cannot see
    properties introduced through a ``$ref`` at the mount site and would reject
    every one of them; closure belongs at the mount, on the object the block
    occupies.
    """
    properties: dict[str, Any] = {BLOCK_STAMP: {"const": block_major_token(block.namespace, major)}}
    required: list[str] = []
    for field in fields:
        properties[field.name] = field_to_json_schema(field)
        if field.required:
            required.append(field.name)

    if extension_slot:
        # Declared so the slot itself counts as evaluated; its CONTENTS are a
        # separate instance location and stay open, which is the whole point of a
        # slot.
        properties[extension_slot] = {"type": "object"}

    entry: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        entry["required"] = sorted(required)
    return entry


def _mount_site(ref: str, cardinality: Cardinality) -> dict[str, Any]:
    """The schema emitted **at** a mount, carrying the closure.

    ``one`` → ``{"$ref": ..., "unevaluatedProperties": false}``. The bare sibling
    is preferred over an ``allOf`` wrapper — they behave identically, but the
    sibling is one level shallower and OpenAPI 3.1 permits ``$ref`` siblings, so
    the same shape survives publication.

    ``many`` → the closure goes **inside ``items``**, because that is where the
    object is. Beside ``items`` on the array schema it is a silent no-op.
    """
    if cardinality is Cardinality.MANY:
        return {
            "type": "array",
            "items": {"$ref": ref, "unevaluatedProperties": False},
        }
    return {"$ref": ref, "unevaluatedProperties": False}


def _set_nested(root: dict[str, Any], path: str, schema: dict[str, Any]) -> None:
    """Place ``schema`` at a dotted ``path`` under ``root['properties']``.

    Intermediate objects are created open and **without** closure: the closure at
    the leaf covers the block's own object, and closing an intermediate would
    reject a sibling mount placed deeper on the same branch.
    """
    parts = path.split(".")
    node = root
    for part in parts[:-1]:
        node.setdefault("properties", {})
        child = node["properties"].setdefault(part, {"type": "object"})
        child.setdefault("type", "object")
        node = child
    node.setdefault("properties", {})
    node["properties"][parts[-1]] = schema


def _capability_entries(resolved: list[ResolvedBlockField]) -> dict[str, Any]:
    """``x-medialake-capabilities``, keyed ``blockId:fieldId``.

    Shared by both compilers rather than written twice: a consumer joins on this key, so two
    derivations of it are two chances for the join to break.
    """
    capabilities: dict[str, Any] = {}
    for field in resolved:
        # Keyed (blockId, fieldId): a block mounted twice yields ONE entry, which
        # is why a mount may not tighten a capability flag.
        block_id, field_id = field.capability_key
        capabilities[f"{block_id}:{field_id}"] = {
            "blockId": block_id,
            "fieldId": field_id,
            "name": field.name,
            "fieldType": field.field_type,
            "rung": str(field.rung),
            "editable": field.capability.editable,
            "searchable": field.capability.searchable,
            "filterable": field.capability.filterable,
            "sortable": field.capability.sortable,
            "matchStrategies": sorted(field.capability.match_strategies),
        }
    return capabilities


def resolve_block_major(
    block: Block, version: BlockVersion, *, member_order: bool = True
) -> list[ResolvedBlockField]:
    """The resolved fields of ONE block major, in member order by default.

    ``member_order=False`` keeps the resolver's own order, which is what the compiled
    artifact has always been built from (so its bytes do not move).

    Split out of :func:`compile_block_major` so the artifact route can describe the same
    fields the artifact was compiled from, instead of re-resolving them another way.

    Raises:
        ZeroResolvedFieldsError: the major resolves to no fields (``SCHEMA-015``).
    """
    mount = Mount(
        mount_id=f"synthetic:{block.block_id}@{version.major}",
        block_id=block.block_id,
        major=version.major,
        kind=MountKind.PATH,
        path="",
        cardinality=Cardinality.ONE,
    )
    table = EffectiveMountTable(entries={mount_key(mount): mount})
    resolved = resolve_paths(
        table,
        blocks={block.block_id: block},
        versions={f"{block.block_id}@{version.major}": version},
    )
    if not resolved:
        raise ZeroResolvedFieldsError(
            f"Block major {block.namespace}@{version.major} resolves to zero fields. An "
            "empty artifact validates every document, so it would silently disable "
            "validation (SCHEMA-015)."
        )
    if not member_order:
        return list(resolved)
    order = {ref.name: index for index, ref in enumerate(version.fields)}
    return sorted(resolved, key=lambda field: order.get(field.name, len(order)))


def describe_block_fields(resolved: list[ResolvedBlockField]) -> list[dict[str, Any]]:
    """What each field of a block major MEANS, for a consumer that authors against it.

    The compiled artifact is a validator's view — types and closed vocabularies — and
    deliberately carries no prose. A consumer that has to ask a model or a person for the
    field (a Pegasus segment definition built from the lane it writes, a form) needs the
    catalog's display name and description as well, and the vocabulary in its DECLARED
    order rather than the artifact's sorted, hash-stable one.
    """
    described: list[dict[str, Any]] = []
    for field in resolved:
        constraints = dict(field.constraints or {})
        entry: dict[str, Any] = {
            "name": field.name,
            "fieldId": field.field_id,
            "type": field.field_type,
            "required": field.required,
            "displayName": field.display_name,
            "description": field.description,
            "unit": field.unit,
            "enum": list(constraints["enum"])
            if isinstance(constraints.get("enum"), list)
            else None,
            "itemType": constraints.get("items") if field.field_type == "array" else None,
            "constraints": constraints,
        }
        described.append(entry)
    return described


def compile_block_major(block: Block, version: BlockVersion) -> dict[str, Any]:
    """Compile ONE block major to a standalone artifact.

    **Why this exists alongside** :func:`compile_composition`. A composition answers "what
    shape is this *instance*", which is the join of a profile set. Several consumers ask a
    narrower question — "what does this one block major declare" — because they validate a
    single namespace's metadata payload, not a whole composed document: both
    ``schema_validator_adapter`` modules, the entity field-set resolver, and the prompts
    output-contract gateway. Before this existed the only compiler entry point required an
    ``EffectiveMountTable``, so those consumers had no call to make and stayed on the retired model's
    per-schema ``/resolve``.

    **The fields land at the ROOT, not behind a ``$ref``**, and that is the point rather than
    a shortcut. A composition puts each block in ``$defs`` and references it from its mount
    path, because a mount path is where the block sits in the instance. A standalone major has
    no mount and no path — the payload *is* the block's object — so its properties belong at
    the top level. It also matters practically: consumers read ``compiled["properties"]``
    directly (the entity field-set resolver returns "unresolvable" on an empty one), and a
    ``$ref``-only root would read as a schema that declares nothing.

    **Deliberately NOT closed.** ``unevaluatedProperties``/``additionalProperties`` are a
    *mount-site* decision here and there is no mount here, so there is nothing to
    close against. Closing anyway would start refusing metadata payloads that resolved clean
    under the retired model — a behaviour change in the write path, which is the one place a change must not
    be silent. Required fields and types are still enforced; only unknown-key rejection is
    absent, exactly as ``_defs_entry`` leaves it.

    Raises:
        ZeroResolvedFieldsError: the major resolves to no fields (``SCHEMA-015``). A
            constraint-free document validates anything, so handing one back would silently
            disable validation for that namespace — the same reason
            :func:`compile_composition` refuses an empty table.
    """
    # A synthetic root mount (see `resolve_block_major`), because `resolve_paths` is
    # table-shaped and the resolution rules (snapshot-over-live, capability floors, path
    # joining) must not be reimplemented here.
    resolved = resolve_block_major(block, version, member_order=False)

    # The `$defs` entry IS the block's object, so it is inlined at the root rather than
    # referenced. Reusing `_defs_entry` keeps the stamp, the property set and the `required`
    # list identical to what a composition would emit for the same major.
    entry = _defs_entry(block, version.major, resolved, block.extension_slot)
    root: dict[str, Any] = {
        "$schema": COMPILED_SCHEMA_DIALECT,
        "$id": f"urn:medialake:block:{block.block_id}@{version.major}",
        **entry,
        "x-medialake-capabilities": _capability_entries(resolved),
        "x-medialake-compiler-format-version": COMPILER_FORMAT_VERSION,
    }
    return root


def compile_composition(
    table: EffectiveMountTable,
    *,
    blocks: dict[str, Block],
    versions: dict[str, BlockVersion],
    composition_id: str,
    cache_key_inputs: CacheKeyInputs | None = None,
) -> dict[str, Any]:
    """Compile a composed mount table into one Draft 2020-12 artifact.

    Raises:
        ZeroResolvedFieldsError: the table resolves to no fields at all
            (``SCHEMA-015``). An empty artifact validates every document, so
            emitting one would silently disable validation for that composition.
        MountShapeUndeclaredError: a mount reached compilation without a
            cardinality. Authoring validation should have caught it
            (``SCHEMA-057``); this is the second line, because a mount can be
            written by a path that skipped the route.
    """
    resolved = resolve_paths(table, blocks=blocks, versions=versions)
    if not resolved:
        raise ZeroResolvedFieldsError(
            "The composed mount table resolves to zero fields. An empty artifact "
            "validates every document, so it would silently disable validation "
            "(SCHEMA-015)."
        )

    by_mount: dict[str, list[ResolvedBlockField]] = {}
    for field in resolved:
        by_mount.setdefault(field.mount_id, []).append(field)

    defs: dict[str, Any] = {}
    root: dict[str, Any] = {
        "$schema": COMPILED_SCHEMA_DIALECT,
        "$id": f"urn:medialake:composition:{composition_id}",
        "type": "object",
    }
    all_of: list[dict[str, Any]] = []
    close_root = False
    # Representation-scope blocks describe one rendition, not the asset, so they compile
    # under the per-representation object rather than at the asset root.
    representation_metadata: dict[str, Any] = {}

    for mount in table.mounts():
        block = blocks[mount.block_id]
        if mount.cardinality is None:  # pragma: no cover — defensive
            raise MountShapeUndeclaredError(
                f"Mount {mount.mount_id!r} reached compilation with no cardinality (SCHEMA-057)."
            )
        token = block_major_token(block.namespace, mount.major)
        fields = by_mount.get(mount.mount_id, [])
        # The $defs key is the same token the stamp carries, so the stamp stays
        # truthful and a capability join keyed on it cannot break.
        defs.setdefault(token, _defs_entry(block, mount.major, fields, block.extension_slot))
        ref = f"#/$defs/{token}"

        if block.scope is Scope.REPRESENTATION:
            site = _mount_site(ref, mount.cardinality)
            if mount.purposes:
                # Recorded so a reader can see which renditions the mount targets; the
                # artifact does not enforce it.
                site = {**site, "x-purposes": sorted(mount.purposes)}
            representation_metadata[block.namespace] = site
            continue

        if mount.kind is MountKind.SLOT:
            # A slot mount materialises at every mount of its parent, so it has no
            # absolute path of its own here. Its ref is emitted into the parent's
            # slot region by the caller that knows the parent's paths;
            # nothing is placed at the root for it.
            continue

        if mount.path == "":
            # Root mount: allOf + root closure. It contributes its properties to
            # the instance's own object, so there is no property to hang the
            # closure on.
            all_of.append({"$ref": ref})
            close_root = True
            continue

        _set_nested(root, mount.path, _mount_site(ref, mount.cardinality))

    if representation_metadata:
        root.setdefault("properties", {})["representations"] = _representations_section(
            representation_metadata
        )

    # Built by the shared helper, so a standalone major and a composition cannot key or
    # populate this map differently — consumers join on it.
    capabilities = _capability_entries(resolved)

    if all_of:
        root["allOf"] = all_of
    if close_root:
        root["unevaluatedProperties"] = False
    if defs:
        root["$defs"] = defs
    root["x-medialake-capabilities"] = capabilities
    root["x-medialake-compiler-format-version"] = COMPILER_FORMAT_VERSION
    if cache_key_inputs is not None:
        # The artifact stores what it was built from, so a stale cache entry is
        # detectable rather than merely unlikely.
        root["x-medialake-cache-key-inputs"] = cache_key_inputs.as_dict()
    return root


#: A representation id, as the assets service mints it (``rep-<uuid>``).
REPRESENTATION_ID_PATTERN = "^rep-[0-9a-f-]+$"


def _representations_section(metadata: dict[str, Any]) -> dict[str, Any]:
    """The ``representations`` object: one entry per rendition, keyed by its id.

    Each rendition carries a ``metadata`` object holding the representation-scope blocks by
    namespace. Every rendition shares one shape here; which blocks apply to which rendition is
    the mounts' ``purposes``, recorded as ``x-purposes`` on each site.
    """
    return {
        "type": "object",
        "patternProperties": {
            REPRESENTATION_ID_PATTERN: {
                "type": "object",
                "properties": {
                    "metadata": {
                        "type": "object",
                        "properties": dict(sorted(metadata.items())),
                    }
                },
            }
        },
    }


def compute_artifact_hash(artifact: dict[str, Any]) -> str:
    """A deterministic hash of a compiled artifact.

    The cache-key inputs are **excluded** from the hash: they describe what the
    artifact was built from, not what it says, and including them would make the
    hash change when the inputs change even if the compiled output is identical —
    defeating the "did this edit actually change anything" question the hash
    answers.
    """
    hashable = {k: v for k, v in artifact.items() if k != "x-medialake-cache-key-inputs"}
    return canonical_hash(hashable)


def compiled_rungs(artifact: dict[str, Any]) -> dict[str, Rung]:
    """``{blockId:fieldId: rung}`` read off a compiled artifact.

    A convenience for the search plane, which needs the rung to decide whether a
    field can be bound at all — and reading it from the artifact rather than
    recomputing it means the two cannot disagree.
    """
    out: dict[str, Rung] = {}
    for key, entry in artifact.get("x-medialake-capabilities", {}).items():
        out[key] = Rung(entry.get("rung", str(Rung.BOUND)))
    return out
