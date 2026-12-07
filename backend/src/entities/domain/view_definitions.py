"""View Definition row shapes, scope mapping, occ rules, and structural validation.

Pure Python, no AWS imports. This module owns:

* the entity-views **sort-key builders** — one place for the
  ``VIEW#{entityTypeId}#…`` convention (DRAFT / VERSION#{n} / ACTIVE / FLAGS /
  WIZARD / REBUILD). FLAGS and WIZARD had no write path at first; their
  builders existed so no later change would invent a second spelling, and both
  have writers now (drift flags and the wizard). REBUILD carries the rebuild candidate.
* the **scope → partition mapping** (wire ``platform|tenant`` → store
  ``SYSTEM`` / ``TENANT#{t}`` vocabulary; store vocab never leaks onto the wire),
* the **optimistic-concurrency rules** (wire ``revision`` = the occ token,
  integer, incremented on every draft save; ``version`` is the lifecycle
  ``VERSION#{n}`` and is NOT this),
* **row-shape builders** for the draft row (snake_case business attrs,
  UPPERCASE structural keys; the definition body is stored **verbatim** —
  camelCase, exactly as the contracts schema validated it, so the
  revalidation worker can re-run the validator against stored bodies),
* the **structural validation entry** ``validate_definition`` — jsonschema
  Draft 2020-12 against the ``contracts/entity-view-definition/`` schema
  (bundled byte-identical copy, loaded once at module level).

Case conversion at the API edge rides the existing shared helpers
(``shared_utilities.api_helpers.to_camel_case_dict`` / ``to_snake_case_dict``
via Pydantic ``BaseResponse`` aliasing) — nothing is reimplemented here.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from domain.errors import InvalidScopeError
from jsonschema import Draft202012Validator

__all__ = [
    "GENERATION_PROVENANCES",
    "GENERATION_PROVENANCE_AI",
    "GENERATION_PROVENANCE_BLANK",
    "GENERATION_PROVENANCE_CLONE",
    "GENERATION_PROVENANCE_TEMPLATE",
    "GENERATION_PROVENANCE_WIZARD",
    "INITIAL_REVISION",
    "ROW_KIND_ACTIVE",
    "ROW_KIND_DRAFT",
    "ROW_KIND_FLAGS",
    "ROW_KIND_REBUILD",
    "ROW_KIND_VERSION",
    "ROW_KIND_WIZARD",
    "SCOPE_PLATFORM",
    "SCOPE_TENANT",
    "SYSTEM_PARTITION_TENANT_ID",
    "VIEW_SK_PREFIX",
    "FieldError",
    "active_sk",
    "build_active_row",
    "build_draft_row",
    "build_version_row",
    "build_wizard_row",
    "detect_superseded_version",
    "draft_sk",
    "flags_sk",
    "next_revision",
    "build_rebuild_row",
    "rebuild_sk",
    "next_version_number",
    "partition_tenant_for_scope",
    "scope_for_partition",
    "validate_definition",
    "version_prefix",
    "version_sk",
    "view_definition_schema",
    "wizard_sk",
]

# ---------------------------------------------------------------------------
# Scope vocabulary (wire) ↔ partition vocabulary (store)
# ---------------------------------------------------------------------------

#: Wire scope enum (the PRD's vocabulary — the only one clients ever see).
SCOPE_PLATFORM = "platform"
SCOPE_TENANT = "tenant"

#: Reserved partition tenant id for platform-shipped seeds (it is
#: service-write-only, world-readable). Mirrors
#: ``infra.repositories.SYSTEM_TENANT_ID`` — duplicated here because the
#: domain layer imports nothing from ``infra``.
SYSTEM_PARTITION_TENANT_ID = "SYSTEM"


def partition_tenant_for_scope(scope: str, tenant_id: str) -> str:
    """Map a wire scope onto the partition tenant id (store vocabulary).

    ``platform`` → the reserved ``SYSTEM`` partition; ``tenant`` → the
    caller's own tenant. Anything else raises ``InvalidScopeError``
    (ENTITYVIEW-007). The reserved ``PLATFORM`` partition stays unused in v1.
    """
    if scope == SCOPE_PLATFORM:
        return SYSTEM_PARTITION_TENANT_ID
    if scope == SCOPE_TENANT:
        return tenant_id
    raise InvalidScopeError(f"Invalid scope '{scope}' (expected 'platform' or 'tenant')")


def scope_for_partition(partition_tenant_id: str) -> str:
    """Map a partition tenant id back onto the wire scope enum.

    Store vocabulary (``SYSTEM``) never leaks onto the wire.
    """
    if partition_tenant_id == SYSTEM_PARTITION_TENANT_ID:
        return SCOPE_PLATFORM
    return SCOPE_TENANT


# ---------------------------------------------------------------------------
# Sort keys — SK = VIEW#{entityTypeId}#{ROW KIND} (structural keys UPPERCASE)
# ---------------------------------------------------------------------------

VIEW_SK_PREFIX = "VIEW#"

ROW_KIND_DRAFT = "DRAFT"
ROW_KIND_VERSION = "VERSION"
ROW_KIND_ACTIVE = "ACTIVE"
ROW_KIND_FLAGS = "FLAGS"
ROW_KIND_WIZARD = "WIZARD"
ROW_KIND_REBUILD = "REBUILD"


def draft_sk(entity_type_id: str) -> str:
    """SK of the at-most-one mutable draft row for an entity type."""
    return f"{VIEW_SK_PREFIX}{entity_type_id}#{ROW_KIND_DRAFT}"


def version_sk(entity_type_id: str, n: int) -> str:
    """SK of the immutable published version ``n`` row."""
    return f"{VIEW_SK_PREFIX}{entity_type_id}#{ROW_KIND_VERSION}#{n}"


def version_prefix(entity_type_id: str) -> str:
    """SK prefix matching every VERSION row of an entity type (``begins_with``).

    Trailing ``#`` included so ``VIEW#x#VERSION#`` can never match a foreign
    row kind that merely starts with the word VERSION.
    """
    return f"{VIEW_SK_PREFIX}{entity_type_id}#{ROW_KIND_VERSION}#"


def active_sk(entity_type_id: str) -> str:
    """SK of the ACTIVE pointer row (embeds the published body snapshot)."""
    return f"{VIEW_SK_PREFIX}{entity_type_id}#{ROW_KIND_ACTIVE}"


def flags_sk(entity_type_id: str) -> str:
    """SK of the one mutable flag-carrier row."""
    return f"{VIEW_SK_PREFIX}{entity_type_id}#{ROW_KIND_FLAGS}"


def wizard_sk(entity_type_id: str) -> str:
    """SK of the saved wizard-in-progress answers row (not a draft; no writer in 1.1)."""
    return f"{VIEW_SK_PREFIX}{entity_type_id}#{ROW_KIND_WIZARD}"


def rebuild_sk(entity_type_id: str) -> str:
    """SK of the at-most-one REBUILD candidate row.

    A candidate is NOT a draft and NOT a version. Its whole reason to exist is the AC's
    "leaving current draft/published versions untouched until the author acts": a rebuild
    generated against today's schema has to be readable, comparable and discardable without
    having replaced anything. Writing it into the DRAFT row would destroy the author's work at
    the moment they asked to LOOK at an alternative; keeping it only in a response body would
    mean the author's accept had to post a definition back, which is the one thing this
    feature refuses.

    One per entity type, like the draft and the wizard row — a queue of candidates would make
    "the rebuild" ambiguous and give the author a decision nobody asked for.

    NOT read by the management surface's list. ``list_overview_rows`` filters to DRAFT / ACTIVE /
    VERSION / FLAGS / WIZARD, so a pending candidate produces no chip and no column: the side
    panel reads it per type, which is the same shape the drift section uses and for the
    same reason — it is a fact one row's panel needs and the whole-partition read does not.
    """
    return f"{VIEW_SK_PREFIX}{entity_type_id}#{ROW_KIND_REBUILD}"


# ---------------------------------------------------------------------------
# Optimistic concurrency (wire name: ``revision``)
# ---------------------------------------------------------------------------

#: The revision a brand-new draft row is created with.
INITIAL_REVISION = 1


def next_revision(current: int) -> int:
    """The revision a successful draft save writes (increment on save)."""
    return current + 1


# ---------------------------------------------------------------------------
# Row shapes (snake_case business attrs; definition body verbatim)
# ---------------------------------------------------------------------------


def build_draft_row(
    *,
    entity_type_id: str,
    scope: str,
    definition: dict[str, Any],
    revision: int,
    actor: str,
    now: str,
    created_by: str | None = None,
    created_at: str | None = None,
    generation_provenance: str | None = None,
    generation_record: dict[str, Any] | None = None,
    generation_answers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the DRAFT row's attribute dict (everything except the tenant PK).

    The repository stamps ``PK`` (tenant partition via the shared helper) —
    the domain layer never sees a partition key. On create, ``created_by`` /
    ``created_at`` default to the actor/now; on update the caller passes the
    existing row's values through so provenance survives saves.

    ``generation_provenance`` is HOW this draft came to exist. It is
    omitted from the row when ``None`` rather than defaulted to ``blank``, so a
    save that does not know the answer cannot overwrite one that did — the
    reader (``view_overview._provenance``) already treats an absent value as
    ``blank``, and defaulting here would make every editor save erase the
    wizard/template lineage of the draft it is saving. Callers that DO know pass
    it on every write, which is why ``update_draft`` reads it off the existing row.

    ``generation_answers`` is the RECIPE: the wizard answers this draft was
    produced from. Stored because a rebuild has to re-run the same request against today's
    facts, and the answers cannot be recovered from anywhere else — the WIZARD row is consumed
    by a successful create, deliberately, so that an abandoned wizard stays distinguishable
    from a finished one. Without this a rebuild would have to invent answers, and "rebuilt from
    the current schema" would silently become "rebuilt from the defaults".

    ``generation_record`` is the AI run's own account — outcome,
    fingerprint, attempt lines, residual findings. It follows the same omit-when-``None``
    rule and for a stronger reason: an editor save has no run to describe, and defaulting
    it to ``{}`` would replace "this draft came out of a generation that repaired once"
    with "this draft came out of nothing". Only the generate route passes it; every other
    writer that must PRESERVE it reads it off the existing row, like the provenance above.

    The ``definition`` document is stored **verbatim** (camelCase, exactly as
    validated) — see the module docstring for why.
    """
    if generation_provenance is not None and generation_provenance not in GENERATION_PROVENANCES:
        raise ValueError(
            f"generation_provenance must be one of {GENERATION_PROVENANCES}, "
            f"got {generation_provenance!r}"
        )
    row: dict[str, Any] = {
        "SK": draft_sk(entity_type_id),
        "row_kind": ROW_KIND_DRAFT,
        "entity_type_id": entity_type_id,
        "scope": scope,
        "schema_version": str(definition.get("schemaVersion", "")),
        "revision": revision,
        "definition": definition,
        "created_at": created_at or now,
        "created_by": created_by or actor,
        "updated_at": now,
        "updated_by": actor,
    }
    if generation_provenance is not None:
        row["generation_provenance"] = generation_provenance
    if generation_record is not None:
        row["generation_record"] = generation_record
    if generation_answers is not None:
        row["generation_answers"] = generation_answers
    return row


def build_wizard_row(
    *,
    entity_type_id: str,
    scope: str,
    answers: dict[str, Any],
    revision: int,
    actor: str,
    now: str,
    created_by: str | None = None,
    created_at: str | None = None,
    step: str | None = None,
    exclude_sections: list[str] | None = None,
) -> dict[str, Any]:
    """Build the WIZARD row — saved in-progress answers, NOT a view.

    ## Why this is a row of its own and not a field on the draft

    "Save & finish later" happens BEFORE a draft exists: the whole point of the
    step is to leave without creating one. Parking the answers on a draft would
    require minting a draft to hold them, which is the empty-canvas outcome the wizard
    exists to prevent, and it would make an abandoned wizard indistinguishable
    from an abandoned draft on the management surface.

    ## The answers are NOT part of the definition contract

    The definition schema is closed (``additionalProperties: false`` throughout),
    and ``wizardAnswers`` is not in it. Adding it would put authoring scratch into
    the document every consumer renders and every version row stores forever. So
    the answers live on their own row, under their own ``row_kind``, and the
    ``definition`` key never appears here.

    ``step`` is the step the author left from — a resume hint, stored as an opaque
    string because the step vocabulary is the surface's and this row must not need
    a migration when a step is renamed or inserted.

    ``exclude_sections`` is the review step's include-toggle state. It is stored ALONGSIDE
    the answers rather than inside them because it is not an answer: it is a decision about
    one particular plan, and a base change can invalidate it. Storing it at all is the fix
    for a plain data loss — "Save & finish later" from the review step used to drop every
    toggle the author had set, and the resume silently re-enabled the sections they had
    turned off.
    """
    row: dict[str, Any] = {
        "SK": wizard_sk(entity_type_id),
        "row_kind": ROW_KIND_WIZARD,
        "entity_type_id": entity_type_id,
        "scope": scope,
        "revision": revision,
        "answers": answers,
        "created_at": created_at or now,
        "created_by": created_by or actor,
        "updated_at": now,
        "updated_by": actor,
    }
    if step:
        row["step"] = step
    if exclude_sections:
        row["exclude_sections"] = list(exclude_sections)
    return row


# ---------------------------------------------------------------------------
# Lifecycle rows + rules (publish / rollback / archive)
# ---------------------------------------------------------------------------

#: Generation provenance vocabulary (``blank|template|clone|wizard|ai``).
#: The lifecycle only passes the value through from the draft row (defaulting to
#: ``blank`` when absent) — the template/clone/wizard/ai writers arrive with
#: their owning stories.
GENERATION_PROVENANCE_BLANK = "blank"
GENERATION_PROVENANCE_TEMPLATE = "template"
GENERATION_PROVENANCE_CLONE = "clone"
GENERATION_PROVENANCE_WIZARD = "wizard"
GENERATION_PROVENANCE_AI = "ai"
GENERATION_PROVENANCES = (
    GENERATION_PROVENANCE_BLANK,
    GENERATION_PROVENANCE_TEMPLATE,
    GENERATION_PROVENANCE_CLONE,
    GENERATION_PROVENANCE_WIZARD,
    GENERATION_PROVENANCE_AI,
)


def next_version_number(existing_versions: list[int]) -> int:
    """The lifecycle version a publish mints: ``max(existing) + 1`` (1 first).

    Computed from the numeric ``version`` attributes of the stored VERSION
    rows — never from SK string order (``VERSION#10`` sorts before
    ``VERSION#2`` lexicographically).
    """
    return max(existing_versions, default=0) + 1


def build_rebuild_row(
    *,
    entity_type_id: str,
    scope: str,
    definition: dict[str, Any],
    actor: str,
    now: str,
    generation_provenance: str | None = None,
    generation_record: dict[str, Any] | None = None,
    generation_answers: dict[str, Any] | None = None,
    compared_against: str | None = None,
) -> dict[str, Any]:
    """Build the REBUILD candidate row.

    A candidate the author has not accepted. It carries a whole definition, so it looks like a
    draft — and the three differences are the point:

    * **No ``revision``.** A candidate is not edited, so there is no optimistic-concurrency
      token to hold. It is generated, read, and then accepted or discarded. Giving it a
      revision would invite an editor to save into it, which would make "rebuilt from the
      current schema" a claim about a document a person had since changed.
    * **No ``schema_version`` projection and no lifecycle keys.** Nothing resolves this row,
      nothing publishes it, and the overview reads it only as a boolean.
    * **``compared_against``** records WHICH document the author was shown a diff against —
      ``draft`` or ``active``. Stored and, today, READ BY NOTHING: the GET recomputes the comparand
      on every read (the draft moves) and the accept protects itself with the draft's own occ
      token instead. It is kept because it is the fact that would let the accept refuse a
      candidate promoted over a draft that appeared AFTER the comparison — an occ token cannot see
      that, because there was no draft to have a token for. Filed rather than implied.

    ``generation_answers`` is the RECIPE the candidate was generated FROM, and it rides here
    rather than being recovered at accept time from the draft being replaced. That was the first
    cut and it is right whenever a draft is open and silently wrong when one is not: publishing
    DELETES the draft, so the ordinary rebuild-after-publish promoted a draft with no answers and
    the author's next rebuild was refused with "run the wizard again" — whose remedy is discarding
    the view they had just rebuilt.

    ``generation_provenance`` and ``generation_record`` ride along for the same reason they do
    on a draft: the whole value of a rebuild is knowing what produced it, and on ACCEPT they are
    what the promoted draft carries forward. Recorded on the CANDIDATE rather than re-derived at
    accept time, because by then the only other source is the draft being replaced — which would
    credit the new document to the run that produced the thing it overwrote.
    """
    if generation_provenance is not None and generation_provenance not in GENERATION_PROVENANCES:
        raise ValueError(
            f"generation_provenance must be one of {GENERATION_PROVENANCES}, "
            f"got {generation_provenance!r}"
        )
    row: dict[str, Any] = {
        "SK": rebuild_sk(entity_type_id),
        "row_kind": ROW_KIND_REBUILD,
        "entity_type_id": entity_type_id,
        "scope": scope,
        "definition": definition,
        "created_at": now,
        "created_by": actor,
    }
    if generation_provenance is not None:
        row["generation_provenance"] = generation_provenance
    if generation_record is not None:
        row["generation_record"] = generation_record
    if generation_answers is not None:
        row["generation_answers"] = generation_answers
    if compared_against:
        row["compared_against"] = compared_against
    return row


def build_version_row(
    *,
    entity_type_id: str,
    scope: str,
    definition: dict[str, Any],
    version: int,
    actor: str,
    now: str,
    draft_row: dict[str, Any],
) -> dict[str, Any]:
    """Build the immutable VERSION#{n} row from the draft being published.

    ``created_by``/``created_at`` are the publish actor/instant (this row's
    own provenance — the supersede notification names this author).
    ``editors`` carries the draft's authorship trail (creator + last editor,
    deduped) so the creator/editors record survives the draft's deletion.
    ``generation_provenance`` and ``source_template``/``source_version`` pass
    through from the draft row — provenance defaults to ``blank`` when the
    draft never recorded one (every early draft).

    The ``definition`` body is stored **verbatim** (camelCase, exactly as
    validated) and is never mutated after publish.
    """
    editors: list[str] = []
    for who in (draft_row.get("created_by"), draft_row.get("updated_by")):
        if who and who not in editors:
            editors.append(who)
    row: dict[str, Any] = {
        "SK": version_sk(entity_type_id, version),
        "row_kind": ROW_KIND_VERSION,
        "entity_type_id": entity_type_id,
        "scope": scope,
        "schema_version": str(definition.get("schemaVersion", "")),
        "version": version,
        "definition": definition,
        "created_at": now,
        "created_by": actor,
        "editors": editors,
        "generation_provenance": draft_row.get("generation_provenance")
        or GENERATION_PROVENANCE_BLANK,
    }
    # Lineage passthrough (template-sourced drafts): keys present
    # only when the draft carried them — absent means locally authored.
    #
    # ``generation_record`` rides the same passthrough because a
    # published version is the document a tenant's pages actually render: "which model
    # wrote this, was it repaired, what findings survived" is a question asked about a LIVE
    # page far more often than about a draft, and the draft it came from is deleted on
    # publish. Absent for every non-AI version, which is the honest spelling.
    for lineage_key in (
        "source_template",
        "source_version",
        "generation_record",
        "generation_answers",
    ):
        if draft_row.get(lineage_key) is not None:
            row[lineage_key] = draft_row[lineage_key]
    return row


def build_active_row(
    *,
    entity_type_id: str,
    scope: str,
    definition: dict[str, Any],
    version: int,
    published_by: str,
    published_at: str,
) -> dict[str, Any]:
    """Build the ACTIVE pointer row (embeds the published body snapshot).

    The embedded snapshot keeps resolution at ≤2 point-reads; ``version`` is
    the lifecycle number the snapshot came from (a rollback writes a prior
    version's body here without minting a new VERSION row).
    """
    return {
        "SK": active_sk(entity_type_id),
        "row_kind": ROW_KIND_ACTIVE,
        "entity_type_id": entity_type_id,
        "scope": scope,
        "schema_version": str(definition.get("schemaVersion", "")),
        "version": version,
        "definition": definition,
        "published_at": published_at,
        "published_by": published_by,
    }


def detect_superseded_version(prior_active_row: dict[str, Any] | None) -> int | None:
    """Supersede detection: the version a new ACTIVE swap replaces, or ``None``.

    Input shape is the prior ACTIVE row as read *before* the swap (``None``
    when the type had no active view — first publish, or publish after
    archive). The superseded author is the prior VERSION row's ``created_by``
    — a repository read the route performs with this version number.
    """
    if not prior_active_row:
        return None
    version = prior_active_row.get("version")
    return int(version) if version is not None else None


# ---------------------------------------------------------------------------
# Structural validation (structural stage; semantics are in view_semantics.py)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FieldError:
    """One field-level structural finding: ``{field, rule, message}``.

    ``field`` is the dotted JSON path into the definition (e.g.
    ``sections.2.component``) — it names section + binding by position, which
    is what the editor needs to mark the failing control.
    """

    field: str
    rule: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Serialize for the ``details.errors`` list of ENTITYVIEW-001."""
        return {"field": self.field, "rule": self.rule, "message": self.message}


# The bundled byte-identical copy of contracts/entity-view-definition/
# view-definition.schema.json (the layer cannot read contracts/ at runtime;
# parity is pinned by test_bundled_schema_matches_contract). Loaded ONCE at
# module import — the validator is reused across invocations.
_SCHEMA_PATH = Path(__file__).parent / "view_definition_schema.json"
_SCHEMA: dict[str, Any] = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
_VALIDATOR = Draft202012Validator(_SCHEMA)


def view_definition_schema() -> dict[str, Any]:
    """The bundled definition JSON Schema, as a fresh copy.

    Exists for AI generation: the generation bundle puts the schema IN the prompt, which is
    what makes "the model cannot invent a component" a closed question rather than a
    request. A deep copy rather than the module-level dict because the returned document
    is serialized into a prompt and handed across two layers — a caller that mutated it
    would silently re-specify the contract the validator below enforces.
    """
    return copy.deepcopy(_SCHEMA)


def validate_definition(definition: Any) -> list[FieldError]:
    """Validate a definition document against the contracts JSON Schema.

    Returns the full list of field-level findings (empty = structurally
    valid), sorted by JSON path so the first error is deterministic. This is
    the *structural* stage only — binding resolution, grouping rules, and the
    publish gate are the semantic validator's job.
    """
    errors: list[FieldError] = []
    for err in sorted(_VALIDATOR.iter_errors(definition), key=lambda e: list(e.absolute_path)):
        path = ".".join(str(part) for part in err.absolute_path)
        errors.append(
            FieldError(
                field=path or "definition",
                rule=str(err.validator),
                message=err.message,
            )
        )
    return errors
