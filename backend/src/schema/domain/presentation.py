"""The ONE presentation model, plus its scope- and pointer-validation rules.

History, because two models drifting apart is the defect this module closes:
The retired model carried the entity/collection type defaults on ``models.PresentationBlock``
(``pluralDisplayName``, ``titleField``, ``subtitleField``, ``thumbnailField``,
``listColumns``, ``facetOrder``) while the current model's ``records.Presentation`` carried only
the block-rendering half (``group``/``order``/``icon``/``color``/``levels``/
``colorBy``). ``Block.presentation`` was typed as the NARROW record and
``InternalModel`` is ``extra="ignore"``, so the create/PATCH routes silently
DROPPED every type-default field a template or author supplied — the fields
published into ``BlockVersionPublished`` were the narrow record's, the entity
type catalog projected nothing for them, and every entity card/header fell back
to platform defaults while the authored template said otherwise. The seeder path
(the retired ``SchemaDefinition`` + ``SchemaVersionPublished``) never lost them, which is
why seeded ``person``/``location`` kept working while every imported entity type
regressed.

This module is the merge: one structural superset, aliased from both former
homes (``records.Presentation`` and ``models.PresentationBlock``), so the two
names can never disagree again.

**A structural superset is not a semantic one.** Which fields are LEGAL depends
on the block's scope, and that stays in the validation functions below rather
than on the model:

- The block-rendering fields (``group``, ``group_order``, ``order``, ``icon``,
  ``color``, ``levels``, ``color_by``) are accepted on **every** scope —
  asset and segment blocks actively use them for the marker-bar and tree
  renderers, and the namespace route separately validates ``levels`` against the
  bound schema's hierarchy enum.
- The type-default fields (``plural_display_name``, ``title_field``,
  ``subtitle_field``, ``thumbnail_field``, ``list_columns``, ``facet_order``)
  are **entity/collection only** (the SCHEMA-026 family) — on an
  asset or relationship block they would be configuration nothing reads.

**Pointer validation is lifecycle-aware.** A block is a container (created at
``latestMajor 0`` with no fields), so role pointers cannot resolve at create.
They are checked opportunistically at PATCH (against the latest draft, else the
latest active major) and AUTHORITATIVELY at publish, against the resolved field
snapshot — the same seam the granularity roles use, and for the same reason: a
pointer naming a field the major does not carry is inert, and inert is the
failure mode this feature exists to prevent.

``facet_order`` is stored and validated but currently has NO runtime consumer —
the search plane never grew the reader the old comments claimed
(``search/domain/search_config.py`` does not exist). It is carried so authored
intent survives, not because anything orders facets by it today.

"""

from __future__ import annotations

import json
from typing import Any

from pydantic import Field as PydanticField

from shared_utilities.models import InternalModel

__all__ = [
    "MAX_LEVEL_ENTRIES",
    "MAX_POINTER_LENGTH",
    "MAX_PRESENTATION_BYTES",
    "MAX_PRESENTATION_LIST_ENTRIES",
    "MAX_PRESENTATION_STRING_LENGTH",
    "Presentation",
    "TYPE_PRESENTATION_FIELDS",
    "TYPE_PRESENTATION_SCOPES",
    "assert_presentation_within_budget",
    "assert_type_presentation_pointers",
    "assert_type_presentation_scope",
    "type_presentation_fields_present",
]

#: Bounds on author-supplied presentation values. These are not cosmetic: the
#: publish event (``BlockVersionPublished``) already carries the mapping and the
#: field-id map, and EventBridge caps a detail at 256KB — an unbounded
#: ``list_columns`` would make the event emission fail, which
#: ``_announce_publish`` deliberately swallows, so the symptom would be a type
#: catalog that silently never projects. Bounded here, at the edge, instead.
MAX_PRESENTATION_STRING_LENGTH = 256
MAX_PRESENTATION_LIST_ENTRIES = 32
MAX_POINTER_LENGTH = 128

#: The whole presentation's serialized ceiling, as a backstop to the per-field
#: bounds above.
#:
#: Per-field bounds only constrain the fields they name, and ``levels`` names
#: none: it is ``list[dict[str, Any]]``, so its values are arbitrary and its depth
#: is unlimited. That one field can therefore breach the EventBridge cap on its
#: own — and ``BlockPresentationUpdated`` carries presentation TWICE (current plus
#: previous, for the read-plane's diff), so the exposure is doubled. Because
#: emission failures are swallowed by design, exceeding the cap is silent: the
#: type catalog and the search mapping simply never refresh.
#:
#: A byte budget rather than more per-field rules, because it is shape-agnostic:
#: it bounds ``levels`` today and any field added later without anyone having to
#: remember this trade-off again. Deliberately generous — a maximal *bounded*
#: presentation is well under a tenth of this, and no shipped body sets ``levels``
#: at all — so it refuses only the pathological case it exists for, and refuses it
#: LOUDLY at the edge instead of silently two services away.
MAX_PRESENTATION_BYTES = 32 * 1024

#: A companion length bound on ``levels``, so the common way to reach the byte
#: budget reports the field that caused it rather than an opaque total.
MAX_LEVEL_ENTRIES = 64

#: The entity/collection type-default fields (the SCHEMA-026 family's subjects).
TYPE_PRESENTATION_FIELDS: frozenset[str] = frozenset(
    {
        "plural_display_name",
        "title_field",
        "subtitle_field",
        "thumbnail_field",
        "geo_field",
        "list_columns",
        "facet_order",
    }
)

#: The field types the ``geo_field`` role may point at. Mirrors
#: ``domain.field_types.GEO_FIELD_TYPES``; restated so this module stays importable
#: without the field-type registry.
GEO_FIELD_TYPES: frozenset[str] = frozenset({"geoPoint"})

#: The scopes whose blocks are TYPES and may carry the type-default fields.
TYPE_PRESENTATION_SCOPES: frozenset[str] = frozenset({"entity", "collection"})


class Presentation(InternalModel):
    """How a block is grouped, rendered, and — for a TYPE — labelled and bound.

    See the module docstring for the scope rules. The model itself is a
    structural superset accepted everywhere; ``assert_type_presentation_scope``
    is what refuses the type-default fields off the typed scopes.
    """

    # -- Block rendering (every scope) --------------------------------
    group: str | None = None
    group_order: int | None = None
    order: int | None = None
    icon: str | None = None
    color: str | None = None
    #: Tree presentation for a segment-plane block whose schema declares a
    #: hierarchy enum. Validated against that enum's values at write time
    #: (``domain.namespace``).
    levels: list[dict[str, Any]] = PydanticField(default_factory=list)
    #: Names the payload field identifying the ENTITY a row is about, so
    #: consumers hash it into the lane's colour ramp with nothing stored per
    #: marker. Not validated against an enum: an entity key is an open
    #: identifier, so a name matching nothing simply colours no rows.
    color_by: str | None = None
    #: The external ontology terms this block corresponds to, as CURIEs —
    #: ``omc:NarrativeLocation``, ``omc:Depiction``, ``ec:Location``. An
    #: interop ANNOTATION: stored, projected onto the type catalogs and shown
    #: as a chip, and read by no runtime rule. It lives here rather than on a
    #: version because it is a mutable statement about what the type means,
    #: exactly like ``icon``, and because presentation is the one block that
    #: already rides every publish and presentation-update event to the type
    #: catalogs — a second carrier would be a second thing to forget.
    ontology_refs: list[str] = PydanticField(default_factory=list)

    # -- Type defaults (entity/collection scopes only) --------------
    #: The plural label ("People", "Episodes"). Required to be authored rather
    #: than derived — English plurals are not mechanical.
    plural_display_name: str | None = None
    #: Field-role POINTERS: each names a field on the type's resolved field
    #: set. The header/card precedence is authored-view-binding first, then
    #: these, then the platform fallback.
    title_field: str | None = None
    subtitle_field: str | None = None
    #: The key-art slot: the field the "Change key art" picker writes and the
    #: read-time thumbnail resolver consults before the primary-asset fallback.
    thumbnail_field: str | None = None
    #: The geo role: the ``geoPoint`` field that says WHERE an instance of this
    #: type is. A display role like ``thumbnail_field``, and resolved the same way:
    #: the read-plane projection puts the value into every relationship document's
    #: counterpart display block, which is what lets a page map the places it is
    #: RELATED to (a story place's shooting locations) with one section query and
    #: no per-row entity read. A pointer rather than "the type's geoPoint field"
    #: because a type may declare two (an origin and a destination), and the
    #: author, not the reader, decides which one is the type's location.
    geo_field: str | None = None
    #: The ordered summary columns an entity CARD shows.
    #: The ORDER is the author's decision; consumers must never re-derive it.
    list_columns: list[str] = PydanticField(default_factory=list)
    #: Facet ordering. Stored + validated; NO runtime consumer today (see
    #: module docstring) — carried so authored intent survives.
    facet_order: list[str] = PydanticField(default_factory=list)

    def type_default_half(self) -> dict[str, Any]:
        """The type-default fields as a snake_case dict (event/projection shape)."""
        return {
            "plural_display_name": self.plural_display_name,
            "title_field": self.title_field,
            "subtitle_field": self.subtitle_field,
            "thumbnail_field": self.thumbnail_field,
            "geo_field": self.geo_field,
            "list_columns": list(self.list_columns),
            "facet_order": list(self.facet_order),
        }


def assert_presentation_within_budget(presentation: Presentation | None) -> None:
    """The whole presentation must serialize under :data:`MAX_PRESENTATION_BYTES`.

    The backstop the per-field bounds cannot be: they constrain the fields they name,
    and ``levels`` is ``list[dict[str, Any]]`` — arbitrary values, unlimited depth, no
    reader on the block path, and no bound. One field can therefore push the publish
    event past EventBridge's 256KB detail cap by itself, and
    ``BlockPresentationUpdated`` carries presentation twice.

    That failure is SILENT by construction: ``_announce_publish`` swallows emission
    errors so a publish that succeeded cannot 5xx, which means the only symptom is a
    type catalog and a search mapping that never refresh — two services away, with
    nothing in a log near the cause. Refusing at the edge trades that for an error the
    author can read.

    Checked on the MERGED record rather than the request, so a PATCH cannot walk past
    the budget one small field at a time.
    """
    from domain.errors import SchemaValidationError  # noqa: PLC0415 — avoid import cycle

    if presentation is None:
        return
    entries = len(presentation.levels)
    if entries > MAX_LEVEL_ENTRIES:
        raise SchemaValidationError(
            f"presentation.levels has {entries} entries, more than the {MAX_LEVEL_ENTRIES} "
            "allowed. The tree presentation names a hierarchy enum's values, so a list this "
            "long is a payload rather than a hierarchy.",
            field="presentation.levels",
        )
    size = len(json.dumps(presentation.model_dump(mode="json")).encode("utf-8"))
    if size > MAX_PRESENTATION_BYTES:
        raise SchemaValidationError(
            f"presentation serializes to {size} bytes, over the {MAX_PRESENTATION_BYTES}-byte "
            "budget. It travels on the publish event alongside the field mapping, and "
            "EventBridge caps an event at 256KB — past that the event is dropped and the type "
            "catalog silently stops refreshing, so the size is refused here instead.",
            field="presentation",
        )


def type_presentation_fields_present(presentation: Presentation) -> list[str]:
    """The type-default fields this presentation actually carries, wire-named.

    Wire-named (camelCase) because the return value's one purpose is an error
    message pointing at the request the caller wrote.
    """
    wire = {
        "plural_display_name": "pluralDisplayName",
        "title_field": "titleField",
        "subtitle_field": "subtitleField",
        "thumbnail_field": "thumbnailField",
        "geo_field": "geoField",
        "list_columns": "listColumns",
        "facet_order": "facetOrder",
    }
    present: list[str] = []
    for attr, name in wire.items():
        value = getattr(presentation, attr)
        if value is None or value == []:
            continue
        present.append(name)
    return present


def assert_type_presentation_scope(presentation: Presentation | None, scope: str) -> None:
    """Refuse type-default presentation fields on a non-typed scope (SCHEMA-026).

    Deliberately per-FIELD, not per-block: an asset block carrying ``group`` /
    ``order`` / ``levels`` is the normal case, so the old whole-object
    rejection would break every shipped asset block. Only the type-default
    fields are fenced.
    """
    from domain.errors import SchemaScopeRuleError  # noqa: PLC0415 — avoid import cycle

    if presentation is None:
        return
    if scope in TYPE_PRESENTATION_SCOPES:
        return
    offending = type_presentation_fields_present(presentation)
    if offending:
        raise SchemaScopeRuleError(
            f"presentation.{{{', '.join(offending)}}} are type-default fields, valid only on "
            f"entity- and collection-scoped blocks (got scope={scope!r}). Block-rendering "
            "fields (group/order/icon/color/levels/colorBy) are accepted on every scope. "
            "SCHEMA-026."
        )


def assert_type_presentation_pointers(
    presentation: Presentation | None,
    scope: str,
    field_names: set[str],
    field_types: dict[str, str] | None = None,
) -> None:
    """Role pointers and list entries must name real fields.

    ``field_names`` is whatever field set is authoritative at the call site: the
    resolved publish snapshot (authoritative), or the latest draft/active
    major's references (opportunistic, at PATCH). The intrinsic ``id`` is always
    permitted alongside declared names, matching ``validate_default_key_policy``.

    ``field_types`` (name → declared type) is supplied where the types are known —
    publish resolves every field record — and lets the ``geoField`` role be checked
    for its TYPE as well as its existence. Where it is absent the role is checked by
    name only, the same opportunistic posture as the other pointers.

    A no-op off the typed scopes: the scope gate has already refused the fields
    there, and a narrow gate that also validated would produce two errors for
    one mistake.
    """
    from domain.errors import SchemaValidationError  # noqa: PLC0415 — avoid import cycle

    if presentation is None or scope not in TYPE_PRESENTATION_SCOPES:
        return
    allowed = field_names | {"id"}

    def _require(pointer: str | None, role: str) -> None:
        if not pointer:
            return
        if pointer not in allowed:
            available = ", ".join(sorted(field_names)) or "(none)"
            raise SchemaValidationError(
                f"presentation.{role}={pointer!r} does not match any field on this block "
                f"(available: {available}). A role on an undeclared field is inert — the "
                "header/card would silently show nothing where the author asked for a value.",
                field=f"presentation.{role}",
            )

    _require(presentation.title_field, "titleField")
    _require(presentation.subtitle_field, "subtitleField")
    _require(presentation.thumbnail_field, "thumbnailField")
    _require(presentation.geo_field, "geoField")
    if presentation.geo_field and field_types is not None:
        declared = field_types.get(presentation.geo_field)
        if declared is not None and declared not in GEO_FIELD_TYPES:
            raise SchemaValidationError(
                f"presentation.geoField={presentation.geo_field!r} is a {declared!r} field; "
                f"the geo role needs a {sorted(GEO_FIELD_TYPES)} field. A map plotting a "
                "related entity reads this pointer, and a non-point value would plot nothing.",
                field="presentation.geoField",
            )
    for i, column in enumerate(presentation.list_columns):
        if column not in allowed:
            raise SchemaValidationError(
                f"presentation.listColumns[{i}]={column!r} does not match any field on this "
                "block. A column naming nothing occupies a card slot and renders blank.",
                field="presentation.listColumns",
            )
    for i, facet in enumerate(presentation.facet_order):
        if facet not in allowed:
            raise SchemaValidationError(
                f"presentation.facetOrder[{i}]={facet!r} does not match any field on this block.",
                field="presentation.facetOrder",
            )
