"""The ONE presentation model, plus its scope- and pointer-validation rules.

History, because two models drifting apart is the defect this module closes:
The retired model carried the entity/collection type defaults on ``models.PresentationBlock``
(``pluralDisplayName``, ``titleField``, ``subtitleField``, ``thumbnailField``,
``listColumns``, ``facetOrder``) while the current model's ``records.Presentation`` carried only
the block-rendering half (``group``/``order``/``icon``/``color``/``levels``). ``Block.presentation`` was typed as the NARROW record and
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
  ``color``, ``levels``) are accepted on **every** scope —
  asset and segment blocks actively use them for the marker-bar and tree
  renderers, and the namespace route separately validates ``levels`` against the
  bound schema's hierarchy enum.
- The type-default fields (``plural_display_name``, ``list_columns``,
  ``facet_order``) are **entity/collection only** (the SCHEMA-026 family) — on an
  asset or relationship block they would be configuration nothing reads.

**A field's job lives on its display entry.** What a field is for on a screen (the row
title, the confidence chip, the paragraph, the key art…) is ``FieldDisplayEntry.job``, one
of the closed :class:`FieldJob` set, and nothing else stores it. The four pointer keys the
entity type catalog and the events carry (``title_field``, ``subtitle_field``,
``thumbnail_field``, ``geo_field``) are DERIVED from the jobs by
:meth:`Presentation.event_dict`, the one place that builds them; no model field holds one,
so a block cannot store a pointer that disagrees with its jobs.

**Job validation is lifecycle-aware.** A block is a container (created at
``latestMajor 0`` with no fields), so a job cannot resolve at create. It is checked
opportunistically at PATCH (against the latest draft, else the latest active major) and
AUTHORITATIVELY at publish, against the resolved field snapshot — the same seam the
granularity roles use, and for the same reason: a job on a field the major does not carry
is inert, and inert is the failure mode this feature exists to prevent.

``facet_order`` is stored and validated but currently has NO runtime consumer —
the search plane never grew the reader the old comments claimed
(``search/domain/search_config.py`` does not exist). It is carried so authored
intent survives, not because anything orders facets by it today.

"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from pydantic import Field as PydanticField
from pydantic import field_validator

from shared_utilities.models import InternalModel

__all__ = [
    "DISPLAY_FIELD_NAME_PATTERN",
    "FieldDisplayEntry",
    "FieldJob",
    "FieldShow",
    "JOB_RULES",
    "JobRule",
    "MAX_DISPLAY_FIELD_NAMES",
    "MAX_LEVEL_ENTRIES",
    "MAX_POINTER_LENGTH",
    "MAX_PRESENTATION_BYTES",
    "MAX_PRESENTATION_LIST_ENTRIES",
    "MAX_PRESENTATION_STRING_LENGTH",
    "Presentation",
    "TYPE_PRESENTATION_FIELDS",
    "TYPE_PRESENTATION_SCOPES",
    "assert_display_fields_exist",
    "assert_field_jobs_allowed",
    "assert_field_jobs_resolve",
    "assert_presentation_within_budget",
    "held_jobs",
    "prune_display_fields",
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

#: Bound on the display list (``field_display``): a block names far fewer fields than this,
#: so the cap only refuses a payload that is not a field list.
MAX_DISPLAY_FIELD_NAMES = 256

#: The field-name rule a wire field name follows (``domain.field_types`` enforces the same
#: shape on a field record). Restated so this module stays importable without that registry.
DISPLAY_FIELD_NAME_PATTERN = r"^[a-z][a-zA-Z0-9]*$"
_DISPLAY_FIELD_NAME = re.compile(DISPLAY_FIELD_NAME_PATTERN)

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
    {"plural_display_name", "list_columns", "facet_order"}
)

#: The scopes whose blocks are TYPES and may carry the type-default fields.
TYPE_PRESENTATION_SCOPES: frozenset[str] = frozenset({"entity", "collection"})


class FieldShow(StrEnum):
    """Where a detail card draws a field: a row, behind the more-fields pill, or not at all."""

    CARD = "card"
    MORE = "more"
    HIDDEN = "hidden"


class FieldJob(StrEnum):
    """What a field is for on a screen. A block gives a field at most one, and a job is held
    by at most one field of a block (:data:`JOB_RULES` says where each may be held)."""

    TITLE = "title"
    SUBTITLE = "subtitle"
    THUMBNAIL = "thumbnail"
    GEO = "geo"
    CONFIDENCE = "confidence"
    COLOR_KEY = "color_key"
    PROSE = "prose"
    PROGRESS = "progress"
    ROW_KIND = "row_kind"
    PART_NUMBER = "part_number"
    PART_RANGES = "part_ranges"


@dataclass(frozen=True)
class JobRule:
    """Where a job may be held and which catalog field types it accepts.

    ``scopes`` are the block scopes that may hold it; ``segment_plane`` says a segment-plane
    block may hold it as well (a segment lane's blocks are asset scope, told by their plane).
    ``types`` are the catalog field types it accepts. Documented as the API contract in
    ``docs/api/schema.yaml``; the screens hold the same table, and a test holds the two equal.
    """

    scopes: frozenset[str]
    segment_plane: bool
    types: frozenset[str]


_ENTITY_SCOPES = frozenset({"entity", "collection"})
_NO_SCOPES: frozenset[str] = frozenset()

#: The closed set of jobs and the rule of each. One definition for the whole service.
JOB_RULES: dict[FieldJob, JobRule] = {
    FieldJob.TITLE: JobRule(_ENTITY_SCOPES, True, frozenset({"string", "text", "enum"})),
    FieldJob.SUBTITLE: JobRule(
        _ENTITY_SCOPES,
        False,
        frozenset({"string", "text", "enum", "number", "integer", "date", "datetime"}),
    ),
    FieldJob.THUMBNAIL: JobRule(_ENTITY_SCOPES, False, frozenset({"string"})),
    FieldJob.GEO: JobRule(_ENTITY_SCOPES, False, frozenset({"geoPoint"})),
    FieldJob.CONFIDENCE: JobRule(_NO_SCOPES, True, frozenset({"number"})),
    FieldJob.COLOR_KEY: JobRule(
        _NO_SCOPES, True, frozenset({"string", "enum", "integer", "number"})
    ),
    FieldJob.PROSE: JobRule(_NO_SCOPES, True, frozenset({"string", "text"})),
    FieldJob.PROGRESS: JobRule(_NO_SCOPES, True, frozenset({"string", "enum"})),
    FieldJob.ROW_KIND: JobRule(_NO_SCOPES, True, frozenset({"string", "enum"})),
    FieldJob.PART_NUMBER: JobRule(_NO_SCOPES, True, frozenset({"integer", "number"})),
    FieldJob.PART_RANGES: JobRule(_NO_SCOPES, True, frozenset({"array"})),
}

#: The entity-type pointer key each job derives, in the snake_case spelling of events and the
#: entity type catalog. Only these four jobs have a consumer outside the schema service.
_DERIVED_POINTER_KEYS: dict[FieldJob, str] = {
    FieldJob.TITLE: "title_field",
    FieldJob.SUBTITLE: "subtitle_field",
    FieldJob.THUMBNAIL: "thumbnail_field",
    FieldJob.GEO: "geo_field",
}


def _job_allowed_on(rule: JobRule, scope: str, plane: str) -> bool:
    return scope in rule.scopes or (rule.segment_plane and plane == "segment")


class FieldDisplayEntry(InternalModel):
    """One field's place in a block's display list. The list's order is the draw order.

    ``job`` is what the field is for on a screen; ``None`` means no job.
    """

    name: str
    show: FieldShow = FieldShow.CARD
    job: FieldJob | None = None

    @field_validator("show", mode="before")
    @classmethod
    def _null_is_card(cls, value: Any) -> Any:
        return "card" if value is None else value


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
    #: The ordered summary columns an entity CARD shows.
    #: The ORDER is the author's decision; consumers must never re-derive it.
    list_columns: list[str] = PydanticField(default_factory=list)
    #: Facet ordering. Stored + validated; NO runtime consumer today (see
    #: module docstring) — carried so authored intent survives.
    facet_order: list[str] = PydanticField(default_factory=list)

    # -- Field display (every scope; display only) ----------------
    #: One ordered list of ``{name, show}``: the order is the draw order and ``show`` is the
    #: state (``card``, ``more`` or ``hidden``). A field the list does not name is ``card``,
    #: drawn after the listed ones. Display only: it changes no read, write, index or grant.
    field_display: list[FieldDisplayEntry] = PydanticField(default_factory=list)
    #: What a detail card does with a payload key the block does not name: ``more`` (behind
    #: the more-fields pill) or ``hidden``. Stored on any block; it has an effect only where
    #: a payload carries such keys.
    unnamed_keys: Literal["more", "hidden"] = "more"

    @field_validator("field_display", mode="before")
    @classmethod
    def _null_is_empty(cls, value: Any) -> Any:
        """A missing or ``null`` list means an empty list."""
        return [] if value is None else value

    @field_validator("unnamed_keys", mode="before")
    @classmethod
    def _null_is_more(cls, value: Any) -> Any:
        """A missing or ``null`` setting means ``more``."""
        return "more" if value is None else value

    def derived_pointers(self) -> dict[str, str | None]:
        """The four entity-type pointer keys, computed from the jobs and from nothing else.

        ``title_field``, ``subtitle_field``, ``thumbnail_field`` and ``geo_field``: the name of
        the field that holds the matching job, or ``None``. The ONE place these are built, so
        the keys an event or the entity type catalog carries always equal the jobs.
        """
        holders = held_jobs(self)
        return {key: holders.get(job) for job, key in _DERIVED_POINTER_KEYS.items()}

    def event_dict(self) -> dict[str, Any]:
        """The snake_case dict an event or an entity type definition carries.

        The stored model plus the four derived pointer keys. Every producer of a
        ``presentation`` detail goes through here; ``model_dump`` is the stored shape and has no
        pointer keys.
        """
        return {**self.model_dump(mode="json"), **self.derived_pointers()}

    def type_default_half(self) -> dict[str, Any]:
        """The type-default fields as a snake_case dict (event/projection shape)."""
        return {
            "plural_display_name": self.plural_display_name,
            **self.derived_pointers(),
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


def held_jobs(presentation: Presentation | None) -> dict[FieldJob, str]:
    """Job -> the name of the field that holds it. A job held twice maps to its first holder."""
    holders: dict[FieldJob, str] = {}
    if presentation is None:
        return holders
    for entry in presentation.field_display:
        if entry.job is not None:
            holders.setdefault(entry.job, entry.name)
    return holders


def assert_type_presentation_scope(presentation: Presentation | None, scope: str) -> None:
    """Refuse type-default presentation fields on a non-typed scope (SCHEMA-026).

    Deliberately per-FIELD, not per-block: an asset block carrying ``group`` /
    ``order`` / ``levels`` is the normal case, so the old whole-object
    rejection would break every shipped asset block. Only the type-default
    fields are fenced. Jobs have their own scope check, :func:`assert_field_jobs_allowed`.
    """
    from domain.errors import SchemaScopeRuleError  # noqa: PLC0415 — avoid import cycle

    if presentation is None or scope in TYPE_PRESENTATION_SCOPES:
        return
    offending = type_presentation_fields_present(presentation)
    if offending:
        raise SchemaScopeRuleError(
            f"presentation.{{{', '.join(offending)}}} are type-default fields, valid only on "
            f"entity- and collection-scoped blocks (got scope={scope!r}). Block-rendering "
            "fields (group/order/icon/color/levels) are accepted on every scope. "
            "SCHEMA-026."
        )


def assert_field_jobs_allowed(
    presentation: Presentation | None, scope: str, plane: str = "asset"
) -> None:
    """Refuse a job on a scope or plane that does not use it (SCHEMA-026).

    Reads no field: the rule depends on the block alone, so it runs at create and at PATCH.
    """
    from domain.errors import SchemaScopeRuleError  # noqa: PLC0415 — avoid import cycle

    if presentation is None:
        return
    for entry in presentation.field_display:
        if entry.job is None:
            continue
        rule = JOB_RULES[entry.job]
        if not _job_allowed_on(rule, scope, plane):
            where = ["entity", "collection"] if rule.scopes else []
            if rule.segment_plane:
                where.append("segment-plane")
            raise SchemaScopeRuleError(
                f"presentation.fieldDisplay[{entry.name!r}].job={entry.job.value!r} is valid "
                f"only on {' and '.join(where)} blocks (got scope={scope!r}, plane={plane!r}). "
                "SCHEMA-026."
            )


def assert_field_jobs_resolve(
    presentation: Presentation | None,
    scope: str,
    field_names: set[str] | None = None,
    field_types: dict[str, str] | None = None,
) -> None:
    """A job is held once, on a field the block has, and on a type the job accepts.

    Order: a job held twice (``SCHEMA-082``, needs no field), a name the block lacks
    (a ``SchemaValidationError`` on ``presentation.fieldDisplay``, where ``field_names`` is known;
    PATCH reports the same mistake as ``SCHEMA-081`` first), a type the job does not accept
    (``SCHEMA-083``, where ``field_types`` knows the name).

    ``field_names`` is whatever field set is authoritative at the call site: the resolved
    publish snapshot (authoritative), or the latest draft/active major's references
    (opportunistic, at PATCH). ``field_types`` (name to declared type) is supplied where the
    types are known. ``list_columns`` and ``facet_order`` keep their existence check on the
    typed scopes. The intrinsic ``id`` is permitted in those two lists, as in
    ``validate_default_key_policy``, and is not a target of any job.
    """
    from domain.errors import (  # noqa: PLC0415 — avoid import cycle
        FieldJobConflictError,
        FieldJobTypeError,
        SchemaValidationError,
    )

    if presentation is None:
        return
    holders: dict[FieldJob, str] = {}
    for entry in presentation.field_display:
        if entry.job is None:
            continue
        first = holders.setdefault(entry.job, entry.name)
        if first != entry.name:
            raise FieldJobConflictError(
                f"presentation.fieldDisplay gives the job {entry.job.value!r} to both "
                f"{first!r} and {entry.name!r}. A block holds each job on one field."
            )
    for entry in presentation.field_display:
        if entry.job is None:
            continue
        if field_names is not None and entry.name not in field_names:
            available = ", ".join(sorted(field_names)) or "(none)"
            raise SchemaValidationError(
                f"presentation.fieldDisplay gives the job {entry.job.value!r} to "
                f"{entry.name!r}, which is not a field of this block (available: {available}). "
                "A job on a field the block does not carry is inert.",
                field="presentation.fieldDisplay",
            )
        declared = (field_types or {}).get(entry.name)
        accepted = JOB_RULES[entry.job].types
        if declared is not None and declared not in accepted:
            raise FieldJobTypeError(
                f"presentation.fieldDisplay gives the job {entry.job.value!r} to "
                f"{entry.name!r}, a {declared!r} field; the job accepts "
                f"{', '.join(sorted(accepted))}."
            )
    if scope not in TYPE_PRESENTATION_SCOPES or field_names is None:
        return
    allowed = field_names | {"id"}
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


def assert_display_fields_exist(
    presentation: Presentation | None, reference_names: set[str] | None
) -> None:
    """Every name in ``field_display`` must be a field of the block.

    ``reference_names`` is the field set that is authoritative at the call site: the latest
    draft's and live major's references at PATCH. ``None`` means the block has no version yet,
    so there is nothing to resolve against and the list is accepted as written (a template
    import sends it before the fields exist); publish prunes whatever the version lacks.

    Display only: this check reads no value and gates no write. It exists so a typo cannot sit
    in the list doing nothing (``SCHEMA-081``).
    """
    from domain.errors import DisplayFieldUnknownError  # noqa: PLC0415 — avoid import cycle

    if presentation is None or reference_names is None:
        return
    unknown = [e.name for e in presentation.field_display if e.name not in reference_names]
    if unknown:
        available = ", ".join(sorted(reference_names)) or "(none)"
        raise DisplayFieldUnknownError(
            f"presentation.fieldDisplay names {', '.join(repr(n) for n in unknown)}, which "
            f"{'is' if len(unknown) == 1 else 'are'} not "
            f"{'a field' if len(unknown) == 1 else 'fields'} of this block "
            f"(available: {available}).",
        )


def prune_display_fields(presentation: Presentation, published_names: set[str]) -> Presentation:
    """The presentation with entries the published version does not carry removed.

    The order of the entries that remain is kept. Returns the same object when nothing
    changes, so a caller can compare by identity.
    """
    kept = [e for e in presentation.field_display if e.name in published_names]
    if len(kept) == len(presentation.field_display):
        return presentation
    return presentation.model_copy(update={"field_display": kept})
