"""The field summary a type's publish event carries.

A consumer that projects a type catalog — the Entity Service's ``ENTITYTYPE#`` and
``RELTYPE#`` rows — has three questions about a type's fields that the endpoint contract
does not answer:

* which fields the type declares, and their declared types (the view validator judges a
  page's bindings against them, and the wizard detects map and timeline signals from them);
* what each edge field accepts (the link path checks an edge's values against its
  contract);
* which fields a person may set (the link dialog renders an input per editable edge field).

Resolving the compiled artifact for each of those is a synchronous Schema call per type per
question, and on behalf of the ``SYSTEM`` partition it cannot be made at all — the authorizer
refuses a reserved tenant, and a tenant-scoped call cannot see a seeded block. So the
publish carries the summary, exactly as it carries the endpoint contract, and the consumer
never has to read Schema back.

Two producers announce a published major, the publish route and the catalog seeder, and both
take the summary from :func:`summarise_major`. The seeder's Lambda package excludes the API
routes, so the one derivation lives here; a second copy is how the seeded types once went out
with no summary at all.

Snake_case, like every other event-detail key.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from domain.block_compiler import resolve_block_major
from domain.errors import ZeroResolvedFieldsError

if TYPE_CHECKING:
    from domain.records import Block, BlockVersion

logger = logging.getLogger(__name__)

#: The scopes whose publish feeds a type catalog. Other scopes' consumers (search mappings,
#: lane eligibility) read their own blocks and gain nothing from a summary.
SUMMARISED_SCOPES = frozenset({"entity", "relationship"})

#: The most bytes a summary may add to a publish event. EventBridge caps a detail at 256KB,
#: ``BlockVersionPublished`` already carries a mapping and a field-id map, and emission
#: failures are swallowed by design (a committed publish must not 5xx) — so an oversized
#: event would not fail anywhere; the type catalog would silently never refresh. A summary
#: past this budget is dropped (``None``), which every consumer reads as UNKNOWN: rules that
#: need it skip, exactly as for a type published before the summary existed.
MAX_SUMMARY_BYTES = 64 * 1024

#: Constraint keys a closed vocabulary is declared under.
_VOCABULARY_KEYS = ("enum", "allowedValues", "allowed_values")


def allowed_values(constraints: Any) -> list[str] | None:
    """The field's closed vocabulary in declared order, or ``None`` when it has none."""
    if not isinstance(constraints, dict):
        return None
    for key in _VOCABULARY_KEYS:
        values = constraints.get(key)
        if isinstance(values, list) and values:
            return [str(value) for value in values]
    return None


def summary_of_resolved(field: Any) -> dict[str, Any]:
    """One :class:`domain.path_resolver.ResolvedBlockField`, summarised.

    Field records carry no system-defined flag; a field nobody may edit says so through its
    capability, which is the fact a form needs.
    """
    capability = getattr(field, "capability", None)
    return {
        "name": field.name,
        "display_name": field.display_name or field.name,
        "type": field.field_type,
        "unit": getattr(field, "unit", None),
        "value_names": dict(getattr(field, "value_names", None) or {}),
        "allowed_values": allowed_values(field.constraints),
        "required": bool(field.required),
        "editable": bool(getattr(capability, "editable", True)),
        "system_defined": False,
    }


def within_budget(summary: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """``summary`` when it fits :data:`MAX_SUMMARY_BYTES`, else ``None`` (unknown)."""
    if summary is None:
        return None
    size = len(json.dumps(summary, separators=(",", ":")).encode("utf-8"))
    return summary if size <= MAX_SUMMARY_BYTES else None


def summarise_resolved(scope: str, fields: list[Any]) -> list[dict[str, Any]] | None:
    """The summary for a publish, or ``None`` for a scope no type catalog projects."""
    if scope not in SUMMARISED_SCOPES:
        return None
    return within_budget([summary_of_resolved(field) for field in fields])


def summarise_major(block: Block, version: BlockVersion) -> list[dict[str, Any]] | None:
    """The type-catalog field summary a ``BlockVersionPublished`` for this major carries.

    Resolved from the SAME snapshot the content hash covers, through the resolver the
    artifact route uses, so the summary describes exactly the fields a validator of this
    major would see, tightened vocabularies and ``required`` included. ``None`` for a scope no
    type catalog projects, and for a summary past its byte budget (logged): consumers read
    ``None`` as unknown. A major that resolves to no fields cannot have been published
    (SCHEMA-015), so that failure is logged rather than raised: emission must never fail a
    publish that has already committed.
    """
    scope = str(block.scope)
    if scope not in SUMMARISED_SCOPES:
        return None
    try:
        resolved = resolve_block_major(block, version)
    except ZeroResolvedFieldsError:
        logger.exception(
            "Cannot summarise the fields of %s@%s for the type catalog",
            block.block_id,
            version.major,
        )
        return None
    summary = summarise_resolved(scope, resolved)
    if summary is None:
        logger.warning(
            "Field summary of %s@%s exceeds its event budget; the type catalog will treat "
            "the type's fields as unknown",
            block.block_id,
            version.major,
        )
    return summary
