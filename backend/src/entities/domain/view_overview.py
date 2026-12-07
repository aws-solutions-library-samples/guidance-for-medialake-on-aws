"""The management surface's read model: one row per entity TYPE, folded from four facts.

Pure Python, no AWS imports.

## Why this is a projection and not a list of views

The drift plane wrote the ``VIEW#{type}#FLAGS`` rows and deliberately did NOT join them onto
``GET /entity-views``: doing that would have been a point-read per item on a paginated
query, and it recorded the reason — "shaping *one row per entity type with a flag column*
is the management surface's own read problem, which wants a projection rather than a
fan-out of gets". This module is that projection.

The fold takes four inputs, each from ONE bounded read, and produces the surface's rows:

1. the tenant's entity types, and the SYSTEM partition's (the row SPINE);
2. the tenant partition's view rows — DRAFT / ACTIVE / VERSION / FLAGS, bodies excluded;
3. the SYSTEM partition's ACTIVE rows (what a tenant resolves when it has none of its own);
4. nothing else. No per-row read, no N+1.

## The spine is TYPES, not views — and that is the whole point of the surface

The overview asks for "resolution truth per type", and the truth an admin most needs is the one
no view row can express: *this type has no view anywhere, so readers get the generic
screen*. A list built from view rows cannot show that row at all.

The join is a FULL outer one. A view row whose entity type is unknown to the projection
still appears (``type_present=False``), because the alternative is hiding a view the admin
may need to archive — the row exists, readers may be resolving it, and a surface that
omitted it would be lying by omission about a document that is live.

## Status and "consumers see" are DIFFERENT facts, and the surface shows both

They are two columns because they disagree, routinely and by design:

* an ARCHIVED tenant view resolves to the platform default — lifecycle says archived,
  readers see the platform's page;
* a DRAFT that has never been published resolves to nothing — lifecycle says "draft v1",
  readers see the generic fallback.

Collapsing them into one column would hide exactly the mismatch an admin opens this
surface to find. {@link consumers_see} walks the same two rungs resolution walks, so the
column cannot drift from what readers actually get.

## Where lineage and currency come from

**Templates is the authority, and it is asked, not cached.** ``source_currency``,
``source_template`` and ``source_version`` are supplied by the caller from a live bulk
read of the Templates currency surface. This module stays pure: it receives the
answers keyed by entity type and folds them in, and it applies one rule about
precedence — the Templates answer wins over the row's own lineage passthrough, because
Templates owns lineage and a passthrough can only ever be equal to it or stale.

A type with **no** answer is {@link SOURCE_UPDATE_AVAILABILITY_UNKNOWN}, never ``current``.
Rendering "current ✓" from an absence would be the never-false-flag rule broken in the
direction that looks reassuring — which is why the vocabulary carries a distinct member
for "the seam failed" at all (see {@link domain.view_update_availability}).

"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from domain.view_definitions import (
    GENERATION_PROVENANCE_AI,
    GENERATION_PROVENANCE_BLANK,
    GENERATION_PROVENANCE_WIZARD,
    ROW_KIND_ACTIVE,
    ROW_KIND_DRAFT,
    ROW_KIND_FLAGS,
    ROW_KIND_VERSION,
    ROW_KIND_WIZARD,
)
from domain.view_update_availability import (
    SOURCE_UPDATE_AVAILABILITY_UNKNOWN,
    UNKNOWN_UPDATE_AVAILABILITY,
    SourceUpdateAvailability,
)

#: Provenance for a view whose lineage Templates confirms. Named here rather than
#: imported so the module keeps one dependency on the provenance vocabulary.
GENERATION_PROVENANCE_TEMPLATE = "template"

__all__ = [
    "CONSUMERS_SEE_FALLBACK",
    "CONSUMERS_SEE_PLATFORM",
    "CONSUMERS_SEE_THIS_VIEW",
    "GENERATION_PROVENANCE_TEMPLATE",
    "SOURCE_UPDATE_AVAILABILITY_UNKNOWN",
    "STATUS_ARCHIVED",
    "STATUS_DRAFT",
    "STATUS_NONE",
    "STATUS_PLATFORM_DEFAULT",
    "STATUS_PUBLISHED",
    "STATUS_VOCABULARY",
    "PartitionRows",
    "ViewOverviewRow",
    "build_overview",
    "consumers_see",
    "partition_rows",
    "status_for",
]

# ---------------------------------------------------------------------------
# The two closed vocabularies the surface renders
# ---------------------------------------------------------------------------

#: A tenant view is published and is what readers get.
STATUS_PUBLISHED = "published"
#: A tenant DRAFT exists and no tenant version is active.
STATUS_DRAFT = "draft"
#: No tenant row; the SYSTEM partition's view answers (ladder rung 2).
STATUS_PLATFORM_DEFAULT = "platform-default"
#: The tenant published and then archived: history survives, nothing is active.
STATUS_ARCHIVED = "archived"
#: Nothing anywhere. The floor, and the state a view-row-shaped list cannot show.
STATUS_NONE = "none"

#: Ordered for the surface's filter chips, not alphabetically — this is the order an
#: admin reads them in, from "governed by me" down to "governed by nobody".
STATUS_VOCABULARY = (
    STATUS_PUBLISHED,
    STATUS_DRAFT,
    STATUS_PLATFORM_DEFAULT,
    STATUS_ARCHIVED,
    STATUS_NONE,
)

#: Readers get this tenant's own published view.
CONSUMERS_SEE_THIS_VIEW = "this-view"
#: Readers get the platform seed (ladder rung 2).
CONSUMERS_SEE_PLATFORM = "platform-default"
#: Readers get the generic entity screen (ladder rung 3) — a designed state, not an error.
CONSUMERS_SEE_FALLBACK = "generic-fallback"

# The source-currency vocabulary lives in {@link domain.view_update_availability} — it is shared
# with the drift-diff route and the re-adopt decision, and a second copy here would be
# the one that drifts. `SOURCE_UPDATE_AVAILABILITY_UNKNOWN` is re-exported for the callers that
# already import it from this module.


# ---------------------------------------------------------------------------
# The bucketed partition read
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PartitionRows:
    """One partition's view rows, bucketed by entity type and kind.

    Built once from a single query so the fold below is pure dictionary work. Everything
    is keyed by ``entity_type_id`` because that is what the surface's rows are keyed by.
    """

    #: The DRAFT row per type, if any.
    drafts: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The ACTIVE row per type, if any.
    actives: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The FLAGS row per type, if any. ABSENT means never checked — which is a different
    #: fact from a row carrying ``flags: []``, and the surface renders both.
    flags: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The HIGHEST version row per type. Only the latest is kept: the list needs it to
    #: detect an archived view and to read its lineage, and full history is a side-panel
    #: read for one selected type rather than a column for all of them.
    latest_versions: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: How many versions each type has — the side panel's "history" affordance is only
    #: worth offering when there is something to roll back to.
    version_counts: dict[str, int] = field(default_factory=dict)
    #: The WIZARD (saved answers) row per type, if any. Its PRESENCE is the fact —
    #: ``◔ Wizard in progress`` and its resume/discard actions. The answers
    #: themselves are not projected into this read.
    wizards: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def entity_type_ids(self) -> set[str]:
        """Every type this partition holds a row of any kind for.

        WIZARD rows are included: a type whose ONLY row is saved wizard answers still needs
        a row on the surface, because that is where Resume lives.

        The fold reads wizards from the TENANT partition only (``_row_for``), so a wizard
        row in the PLATFORM partition — the installer's own scratch — must not conjure a row
        no tenant can act on. ``build_overview`` unions the platform partition's ids too, so
        the exclusion happens there rather than here: this property answers "what does this
        partition hold", which is a different question from "what does the surface show".
        """
        return (
            set(self.drafts)
            | set(self.actives)
            | set(self.flags)
            | set(self.latest_versions)
            | set(self.wizards)
        )

    @property
    def resolvable_entity_type_ids(self) -> set[str]:
        """The ids this partition contributes as a VIEW-bearing type.

        Everything except wizard-only types. Used for the platform partition, whose wizard
        rows are the installer's scratch and are never rendered for a tenant.
        """
        return set(self.drafts) | set(self.actives) | set(self.flags) | set(self.latest_versions)


def partition_rows(rows: Any) -> PartitionRows:
    """Bucket one partition's view rows by type and kind.

    Tolerant of any row shape, because this reads STORED documents of any age: a row that
    predates a field is bucketed on what it has, and one missing its type id is skipped
    rather than crashing a whole-tenant read.
    """
    drafts: dict[str, dict[str, Any]] = {}
    actives: dict[str, dict[str, Any]] = {}
    flags: dict[str, dict[str, Any]] = {}
    latest: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    wizards: dict[str, dict[str, Any]] = {}

    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        entity_type_id = row.get("entity_type_id")
        if not isinstance(entity_type_id, str) or not entity_type_id:
            continue
        kind = row.get("row_kind")
        if kind == ROW_KIND_DRAFT:
            drafts[entity_type_id] = row
        elif kind == ROW_KIND_ACTIVE:
            actives[entity_type_id] = row
        elif kind == ROW_KIND_FLAGS:
            flags[entity_type_id] = row
        elif kind == ROW_KIND_WIZARD:
            wizards[entity_type_id] = row
        elif kind == ROW_KIND_VERSION:
            counts[entity_type_id] = counts.get(entity_type_id, 0) + 1
            current = latest.get(entity_type_id)
            if current is None or _version_of(row) > _version_of(current):
                latest[entity_type_id] = row

    return PartitionRows(
        drafts=drafts,
        actives=actives,
        flags=flags,
        latest_versions=latest,
        version_counts=counts,
        wizards=wizards,
    )


def _version_of(row: dict[str, Any]) -> int:
    """A row's lifecycle version as a comparable int; 0 when it carries none.

    Hand-seeded and installer rows can lack a numeric version, and a bare ``int()`` over
    one would fail a whole-tenant read to sort a list.
    """
    raw = row.get("version")
    try:
        return int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# The two derived facts
# ---------------------------------------------------------------------------


def status_for(
    *,
    has_draft: bool,
    has_active: bool,
    has_versions: bool,
    has_platform_active: bool,
) -> str:
    """The lifecycle state of one type's TENANT view.

    Ordered by what governs the reader, most specific first. Two orderings are
    load-bearing:

    * ACTIVE outranks DRAFT, so a published view with a draft in progress reads
      "published" — the draft is a secondary chip, not the headline, because the headline
      answers "what governs readers right now";
    * ARCHIVED outranks PLATFORM DEFAULT, because "the tenant archived its view" and "the
      tenant never had one" are different histories with the same resolution outcome, and
      only the first has versions to roll back to.

    A type with a DRAFT and no active and no history is a draft, not an archive — the
    version check is what distinguishes "never published" from "published then archived".
    """
    if has_active:
        return STATUS_PUBLISHED
    if has_draft:
        return STATUS_DRAFT
    if has_versions:
        return STATUS_ARCHIVED
    if has_platform_active:
        return STATUS_PLATFORM_DEFAULT
    return STATUS_NONE


def consumers_see(*, has_active: bool, has_platform_active: bool) -> str:
    """What a reader opening this type's page actually gets.

    The view-resolution ladder, and only its first two rungs matter here: a tenant ACTIVE row, then
    the SYSTEM partition's, then the generic screen. Written as its own function — rather
    than folded into {@link status_for} — because it is a DIFFERENT question with a
    different answer for two of the five statuses, and because it has to stay verifiably
    the same walk the resolve endpoint performs. A draft is deliberately not consulted:
    an unpublished draft governs nobody, which is the mismatch this column exists to show.
    """
    if has_active:
        return CONSUMERS_SEE_THIS_VIEW
    if has_platform_active:
        return CONSUMERS_SEE_PLATFORM
    return CONSUMERS_SEE_FALLBACK


# ---------------------------------------------------------------------------
# The row
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ViewOverviewRow:
    """One entity type's governance state — a row of the management surface.

    Every field is either read from a row or derived by this module; nothing here needs a
    second request. ``None`` is used only where the fact is genuinely absent, never as a
    stand-in for zero or false, so the surface can distinguish "no version" from "v0".
    """

    entity_type_id: str
    #: The type's display name, or ``None`` when the type projection does not know it —
    #: which is how an orphaned view row renders without inventing a label for it.
    display_name: str | None
    #: ``False`` when a view row exists for a type the projection has no record of. The
    #: surface says so rather than dropping the row.
    type_present: bool
    #: ``tenant`` or ``system`` — where the TYPE comes from, not the view.
    type_origin: str | None
    status: str
    consumers_see: str
    #: The live published version, when one is active.
    version: int | None
    #: The version a draft would mint. Present iff a draft exists.
    draft_next_version: int | None
    #: Whether a draft exists ALONGSIDE a published view — the secondary chip.
    has_draft: bool
    #: The platform seed's version, when the platform partition has one. Rendered as the
    #: status for a type with no tenant view, and as context for one that has.
    platform_version: int | None
    #: How many published versions exist — the side panel offers rollback iff > 1.
    version_count: int
    #: ``blank|template|clone|wizard|ai``. Defaults to ``blank`` on rows that
    #: predate the field, matching ``build_active_row``.
    generation_provenance: str
    source_template: str | None
    source_version: str | None
    #: One of {@link domain.view_update_availability.SOURCE_UPDATE_AVAILABILITY_VOCABULARY}, from the live
    #: Templates read. {@link SOURCE_UPDATE_AVAILABILITY_UNKNOWN} when the seam gave no answer.
    source_currency: str
    #: The drift plane's conclusions, verbatim from the FLAGS row.
    flags: list[dict[str, Any]] = field(default_factory=list)
    #: ``True`` iff a flag is the tenant admin's to act on.
    needs_attention: bool = False
    #: ``None`` = NEVER CHECKED, which is not the same as checked-and-clean. The surface
    #: must not render an unchecked view as healthy.
    checked_at: str | None = None
    #: ``False`` means the bindings were not judged — silence, not a pass.
    field_set_resolved: bool = True
    #: The draft's occ token, present iff a draft exists.
    #:
    #: On the LIST because the side panel's rebuild-accept needs it, and the alternative is a
    #: second per-type read of the whole draft body to recover one integer. It is the same token
    #: every other write on this surface already carries, and a panel that had to fetch a
    #: definition to offer an accept would pay for a document it never renders.
    #:
    #: Declared here among the DEFAULTED fields rather than beside ``draft_next_version``, which
    #: it belongs with semantically: this is a frozen dataclass with positional construction, so a
    #: defaulted field in the middle makes every later field a syntax error.
    draft_revision: int | None = None
    #: Why a rebuild is NOT on offer for this view, or ``None`` when it is.
    #:
    #: One of ``template`` / ``no-recipe`` / ``answers-unavailable`` — the SAME vocabulary
    #: ``RebuildNotAvailableError.details.reason`` uses, because it is the same decision.
    #:
    #: Computed HERE rather than by the surface, and that is the point. The surface had its own
    #: copy of the dispatch and folded provenance from ``latest_version or draft or active`` while
    #: the rebuild route reads ``draft or active`` — so an AI draft over a template-published view
    #: could never be offered a rebuild it would have accepted, and a hand-authored draft over an
    #: AI-published view was offered one that 409s. Two implementations of one rule is the
    #: two-owners problem this codebase has paid for three times; the server owns it and the
    #: surface renders the answer.
    rebuild_refusal: str | None = None
    #: ``True`` when saved wizard answers exist for this type. A
    #: first-class fact rather than a synthesized entry in ``flags``: ``_flag_dicts``
    #: returns the drift plane's STORED conclusions verbatim, and manufacturing a flag
    #: here would put a second flag producer in the codebase — the exact failure Story
    #: 3.6 designed against. The ``◔ Wizard in progress`` chip is the surface's
    #: rendering of this boolean, alongside the stored flags.
    wizard_in_progress: bool = False
    #: When the wizard answers were last saved, and by whom — the resume affordance
    #: names them, because "resume" on someone else's abandoned answers needs to say so.
    wizard_updated_at: str | None = None
    wizard_updated_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize for the wire (the route re-keys to camelCase)."""
        return {
            "entity_type_id": self.entity_type_id,
            "display_name": self.display_name,
            "type_present": self.type_present,
            "type_origin": self.type_origin,
            "status": self.status,
            "consumers_see": self.consumers_see,
            "version": self.version,
            "draft_next_version": self.draft_next_version,
            "draft_revision": self.draft_revision,
            "has_draft": self.has_draft,
            "platform_version": self.platform_version,
            "version_count": self.version_count,
            "generation_provenance": self.generation_provenance,
            "source_template": self.source_template,
            "source_version": self.source_version,
            "source_currency": self.source_currency,
            "flags": list(self.flags),
            "needs_attention": self.needs_attention,
            "checked_at": self.checked_at,
            "field_set_resolved": self.field_set_resolved,
            "wizard_in_progress": self.wizard_in_progress,
            "wizard_updated_at": self.wizard_updated_at,
            "wizard_updated_by": self.wizard_updated_by,
            "rebuild_refusal": self.rebuild_refusal,
        }


def build_overview(
    *,
    entity_types: Any,
    tenant: PartitionRows,
    platform: PartitionRows,
    currency: Mapping[str, SourceUpdateAvailability] | None = None,
) -> list[ViewOverviewRow]:
    """Fold four bounded reads into the surface's rows, sorted for a stable list.

    ``currency`` is the live Templates answer keyed by entity type id, as returned by
    the gateway. It is **optional and absence-tolerant** by design: a type missing from
    the mapping gets {@link SOURCE_UPDATE_AVAILABILITY_UNKNOWN}, so a failed seam degrades one
    column instead of the whole surface, and a caller with no gateway at all (a worker,
    a test) still builds valid rows.

    ## Sorted by display name, and NOT by state

    Floating the needs-attention rows to the top is tempting and wrong: the list is the
    admin's map of their types, and a map whose rows move when a background sweep changes
    a flag is one nobody can navigate. The filter chips are how attention is isolated;
    ordering stays stable so a row is where it was last time.

    Types whose display name is unknown sort by id, after the named ones — an orphan is
    visible without displacing the rows an admin came to see.
    """
    types = _index_types(entity_types)
    # The PLATFORM partition contributes only view-bearing types: its wizard rows are the
    # installer's own scratch, and unioning them would put a row on every tenant's surface
    # for a type none of them has anything saved on.
    ids = set(types) | tenant.entity_type_ids | platform.resolvable_entity_type_ids

    answers = currency or {}
    rows = [
        _row_for(entity_type_id, types, tenant, platform, answers.get(entity_type_id))
        for entity_type_id in ids
    ]
    return sorted(rows, key=_sort_key)


def _sort_key(row: ViewOverviewRow) -> tuple[int, str]:
    if row.display_name:
        return (0, row.display_name.casefold())
    return (1, row.entity_type_id.casefold())


def _index_types(entity_types: Any) -> dict[str, dict[str, Any]]:
    """Index the entity-type projection rows by slug.

    A tenant row WINS over a system row of the same slug, matching the resolution ladder:
    a tenant that has imported its own version of a platform type is looking at its own.
    Callers pass the SYSTEM rows first for that reason, and this relies on it rather than
    re-deriving origin, because origin on the row is what the projection stored.
    """
    indexed: dict[str, dict[str, Any]] = {}
    for row in entity_types if isinstance(entity_types, list) else []:
        if not isinstance(row, dict):
            continue
        entity_type_id = row.get("entity_type_id")
        if isinstance(entity_type_id, str) and entity_type_id:
            indexed[entity_type_id] = row
    return indexed


def _row_for(
    entity_type_id: str,
    types: dict[str, dict[str, Any]],
    tenant: PartitionRows,
    platform: PartitionRows,
    currency: SourceUpdateAvailability | None = None,
) -> ViewOverviewRow:
    type_row = types.get(entity_type_id)
    draft = tenant.drafts.get(entity_type_id)
    active = tenant.actives.get(entity_type_id)
    flags_row = tenant.flags.get(entity_type_id)
    latest_version = tenant.latest_versions.get(entity_type_id)
    platform_active = platform.actives.get(entity_type_id)
    wizard_row = tenant.wizards.get(entity_type_id)

    # ── Lineage: the VERSION row, then the DRAFT. Never the ACTIVE row. ──────────
    #
    # `build_active_row` carries NO lineage by contract — it is a pointer plus a body
    # snapshot, and `generation_provenance` / `source_template` / `source_version` live
    # only on the DRAFT row and on the VERSION row that passes them through at publish.
    # Reading the active row first (the obvious "newest wins" ordering) reported every
    # template-imported published view as `blank` — "tenant-authored" in the Source column
    # for a view that came from a template.
    #
    # So: the latest VERSION describes the published lineage, which is what the Source
    # column is about even when a draft exists alongside (the draft gets its own chip). A
    # draft-only type has no version, so its draft answers. The active row is the last
    # resort for an installer- or hand-seeded view with no version history, and it will
    # honestly report `blank`.
    lineage_source = latest_version or draft or active or {}
    answer = currency or UNKNOWN_UPDATE_AVAILABILITY

    version_count = tenant.version_counts.get(entity_type_id, 0)
    status = status_for(
        has_draft=draft is not None,
        has_active=active is not None,
        has_versions=version_count > 0,
        has_platform_active=platform_active is not None,
    )

    return ViewOverviewRow(
        entity_type_id=entity_type_id,
        display_name=_display_name(type_row),
        type_present=type_row is not None,
        type_origin=_origin(type_row),
        status=status,
        consumers_see=consumers_see(
            has_active=active is not None, has_platform_active=platform_active is not None
        ),
        version=_version_or_none(active),
        # What publishing this draft WOULD mint — latest published + 1, the same rule
        # `next_version_number` applies on the detail read. Deliberately NOT the draft
        # row's own `version`: a draft carries `revision` (its occ token) and no version at
        # all, so reading one there yields None and the surface renders "Draft v" with an
        # empty number. Observed on a live account.
        draft_next_version=(
            _version_or_none(latest_version) + 1
            if draft is not None and _version_or_none(latest_version) is not None
            else 1
            if draft is not None
            else None
        ),
        has_draft=draft is not None,
        # The draft's OWN occ token, unlike `draft_next_version` above — which is what a publish
        # would mint. The two are easy to confuse and the panel needs this one.
        draft_revision=_int_or_none((draft or {}).get("revision")),
        platform_version=_version_or_none(platform_active),
        version_count=version_count,
        generation_provenance=_provenance(lineage_source, answer),
        # Templates wins: it OWNS lineage, and the row's own passthrough can only
        # be equal to it or stale. The passthrough survives as the fallback so a locally
        # recorded lineage is not discarded when the seam is down.
        source_template=answer.entry_id or _text(lineage_source.get("source_template")),
        source_version=answer.imported_version or _text(lineage_source.get("source_version")),
        source_currency=answer.currency,
        flags=_flag_dicts(flags_row),
        needs_attention=bool((flags_row or {}).get("needs_attention")),
        checked_at=_text((flags_row or {}).get("checked_at")),
        field_set_resolved=bool((flags_row or {}).get("field_set_resolved", True)),
        # The PLATFORM partition is never consulted for a wizard: saved answers belong to
        # the tenant author who left them, and reading the platform partition here would
        # show every tenant the installer's scratch as their own in-progress wizard.
        wizard_in_progress=wizard_row is not None,
        wizard_updated_at=_text((wizard_row or {}).get("updated_at")),
        wizard_updated_by=_text((wizard_row or {}).get("updated_by")),
        rebuild_refusal=_rebuild_refusal(draft or active or {}),
    )


#: The provenances a rebuild can re-run. Mirrors ``routes/rebuild.REBUILDABLE``; the two are
#: restated rather than shared because this module is pure domain and that one is a route.
_REBUILDABLE_PROVENANCES = (GENERATION_PROVENANCE_AI, GENERATION_PROVENANCE_WIZARD)


def _rebuild_refusal(source: dict[str, Any]) -> str | None:
    """Why a rebuild is unavailable for this view, or ``None``.

    Reads the SAME row the rebuild route reads — the draft if there is one, else the active
    pointer — and NOT ``_provenance``'s fold. ``_provenance`` deliberately lets a Templates
    lineage correct a stale ``blank`` for the SOURCE column, which is right there and wrong here:
    a template lineage is exactly the case a rebuild refuses, so borrowing that answer would turn
    a correction into a refusal an author cannot act on.

    The recorded provenance is read verbatim for the same reason: whether a rebuild can re-run
    this view is a fact about what the ROW says produced it.
    """
    recorded = source.get("generation_provenance")
    provenance = recorded if isinstance(recorded, str) and recorded else None

    if provenance == GENERATION_PROVENANCE_TEMPLATE:
        return "template"
    if provenance not in _REBUILDABLE_PROVENANCES:
        return "no-recipe"
    answers = source.get("generation_answers")
    if not isinstance(answers, dict) or not answers:
        # The provenance says a recipe existed and the answers are gone — a row written before
        # rebuild support, or one whose answers an editor save dropped. Its own reason, because the
        # remedy is a fresh wizard run rather than "this cannot be rebuilt".
        return "answers-unavailable"
    return None


def _provenance(lineage_source: dict[str, Any], answer: SourceUpdateAvailability) -> str:
    """How this view was generated — with Templates able to correct a stale ``blank``.

    The row's own ``generation_provenance`` had no writer anywhere in the codebase when this
    function was written, so every view read ``blank`` — including the platform seeds that
    demonstrably arrived through a template import. It HAS writers now (the wizard's create and
    generate routes, and the rebuild-accept), so the correction below applies
    to the shrinking set of rows those paths did not write; it is still needed, because every row
    that predates them is one of them. Rendering "tenant-authored" for a
    seeded view is a plain falsehood in the Source column, and it is one the live
    account shows.

    So when Templates confirms an import lineage and the row claims nothing, the answer
    is ``template``. An explicitly recorded provenance is never overridden: ``clone``,
    ``wizard`` and ``ai`` all describe views that may ALSO have template lineage, and
    the row is the only thing that knows which.
    """
    recorded = lineage_source.get("generation_provenance")
    if isinstance(recorded, str) and recorded and recorded != GENERATION_PROVENANCE_BLANK:
        return recorded
    if answer.has_lineage:
        return GENERATION_PROVENANCE_TEMPLATE
    return GENERATION_PROVENANCE_BLANK


def _display_name(type_row: dict[str, Any] | None) -> str | None:
    return _text((type_row or {}).get("display_name"))


def _origin(type_row: dict[str, Any] | None) -> str | None:
    return _text((type_row or {}).get("origin"))


def _text(value: Any) -> str | None:
    """A non-empty string, or ``None``. Empty and absent are the same fact here."""
    return value if isinstance(value, str) and value else None


def _int_or_none(value: Any) -> int | None:
    """A stored integer attribute, or ``None`` — never a string coerced into one.

    DynamoDB round-trips numbers as ``Decimal``, so ``isinstance(value, int)`` alone would drop
    every real revision. ``bool`` is excluded because it passes the integral check in Python and a
    ``True`` rendered as revision 1 would be a fabricated occ token.
    """
    if isinstance(value, bool):
        return None
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _version_or_none(row: dict[str, Any] | None) -> int | None:
    """A row's version as an int, or ``None`` when it has none.

    Deliberately not {@link _version_of}'s 0 default: 0 is a sortable stand-in for
    "unknown" inside this module, and a wire field of 0 would render as "v0".
    """
    if row is None:
        return None
    raw = row.get("version")
    try:
        return int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _flag_dicts(flags_row: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The stored flag conclusions, verbatim and shape-checked.

    Verbatim because the drift plane owns this vocabulary and re-deriving anything here
    would be a second place a flag could be computed differently — the failure the drift work
    spent a whole review removing.
    """
    raw = (flags_row or {}).get("flags")
    return [flag for flag in (raw if isinstance(raw, list) else []) if isinstance(flag, dict)]
