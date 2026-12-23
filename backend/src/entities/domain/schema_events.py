"""The Schema Service's block vocabulary, and the one place that shapes it for this service.

The Entity Service projects three things from a block publish — the ``ENTITYTYPE#`` /
``RELTYPE#`` type catalogs, the read plane's display bindings, and the entity-view drift
verdicts. All three consume the same facts, and each used to spell the detail-types it wanted
as literals in its own file. That is how a publish detail-type once reached none of them: an
EventBridge pattern that matches no event is silent by construction, so there was no error
to find, only an empty projection (surfacing two services away as ``404 Relationship type
'mentions' not found or not published`` from the link route).

So the vocabulary lives here once, and the identity mapping (a block's namespace to this
service's bare type id) lives here once. What each consumer still owns is what it DOES with
the facts.

"""

from __future__ import annotations

from typing import Any

from shared_utilities.event_constants import EventTypes

__all__ = [
    "PRESENTATION_DETAIL_TYPES",
    "PUBLISH_DETAIL_TYPES",
    "RETIRE_DETAIL_TYPES",
    "SCHEMA_DETAIL_TYPES",
    "SETTINGS_DETAIL_TYPES",
    "VERSION_RETIRE_DETAIL_TYPES",
    "namespace_for_type_slug",
    "normalise_publish_detail",
    "type_slug_for",
]

#: A block major became published: there is a new authoritative contract for this type.
PUBLISH_DETAIL_TYPES: tuple[str, ...] = (EventTypes.BLOCK_VERSION_PUBLISHED,)

#: The block was withdrawn. The BLOCK-level events, not the version-level ones: a block's
#: lifecycle owns whether the TYPE exists, while ``BlockVersionDeprecated`` /
#: ``BlockVersionArchived`` retire one major and leave the type itself in service.
RETIRE_DETAIL_TYPES: tuple[str, ...] = (
    EventTypes.BLOCK_DEPRECATED,
    EventTypes.BLOCK_ARCHIVED,
)

#: One major was retired. The type stays; the major new writes validate against may move
#: down (``ENTITYTYPE#.resolvable_major``). Consumed by the type-catalog worker only, so it is
#: deliberately NOT part of :data:`SCHEMA_DETAIL_TYPES`: neither the read plane nor the drift
#: plane has anything to do when a non-current major is deprecated.
VERSION_RETIRE_DETAIL_TYPES: tuple[str, ...] = (
    EventTypes.BLOCK_VERSION_DEPRECATED,
    EventTypes.BLOCK_VERSION_ARCHIVED,
)

#: A block's MUTABLE presentation changed via PATCH — no new major, no mapping movement, just
#: labels and field-role bindings. The catalog consumer re-labels its row from this; the
#: read-plane consumer diffs the event's own previous/new presentation and re-displays
#: entities ONLY when a display role (title/subtitle/thumbnail field) actually moved.
PRESENTATION_DETAIL_TYPES: tuple[str, ...] = (EventTypes.BLOCK_PRESENTATION_UPDATED,)

#: A block's index-affecting settings (index flags, loose-blob switch, applies-to) changed in
#: place. Consumed by the read plane only, which refreshes the asset-predicate set. NOT part of
#: :data:`SCHEMA_DETAIL_TYPES`: the type catalog and the drift plane read fields and
#: presentation, and a settings change moves neither.
SETTINGS_DETAIL_TYPES: tuple[str, ...] = (EventTypes.BLOCK_SETTINGS_UPDATED,)

#: Every Schema detail-type the read plane and the type catalog react to — the union of the
#: publish, retire and presentation tuples.
#:
#: **Not the tuple the revalidate-views consumer uses**, and the difference is deliberate.
#: ``domain.view_drift`` composes its own ``SCHEMA_DETAIL_TYPES`` from
#: ``PUBLISH_DETAIL_TYPES + RETIRE_DETAIL_TYPES`` only, because a presentation edit changes
#: no field set and so invalidates no view binding — fanning a partition re-check out of
#: every label tweak is exactly what that tuple exists to avoid. Two same-named constants
#: in one package is a real trap, so the relationship is pinned by
#: ``tests/entities/domain/test_schema_events.py`` rather than left to a reader to notice.
SCHEMA_DETAIL_TYPES: tuple[str, ...] = (
    PUBLISH_DETAIL_TYPES + RETIRE_DETAIL_TYPES + PRESENTATION_DETAIL_TYPES
)


def type_slug_for(namespace: str, scope: str) -> str:
    """The catalog id for a block, derived from its namespace.

    A block's namespace **is** its identity, but this catalog's id vocabulary is
    BARE — ``mentions``, ``person``, ``part-of`` — because the relationship contract's own
    endpoint vocabulary (``targetTypes: [person, organization, location, topic]``) names
    types that way and ``merge_relationship_types`` merges the SYSTEM and tenant catalogs by
    id.

    The rule is therefore: drop the leading ``{scope}.`` family qualifier when present.
    Deliberately **not** "the last dotted segment", which would collapse a deeper namespace
    (``entity.media.person`` → ``person``) and let two distinct blocks contend for one id; and
    deliberately not an unconditional split on the first dot, which would mangle a namespace
    that never carried the qualifier. What remains is the namespace minus its family, which is
    lossless and reversible. The Schema Service refuses an ontology namespace that is not
    ``{scope}.{kebab-name}`` (``SCHEMA-069``), so the id is one kebab-case token.
    """
    prefix = f"{scope}."
    return namespace[len(prefix) :] if namespace.startswith(prefix) else namespace


def namespace_for_type_slug(slug: str, scope: str) -> str:
    """The block namespace a catalog id refers to — the exact inverse of :func:`type_slug_for`.

    Exact, not a guess, and only because the Schema Service ENFORCES the family qualifier on
    an ontology block's namespace. That invariant is what makes namespace ↔ id one-to-one
    within a scope. Without it the pair would be ambiguous in both directions — ``people`` and
    ``entity.people`` both yield the id ``people`` — and every caller resolving an id back to
    a block would have to probe both spellings and treat a single 404 as inconclusive.

    Idempotent: a slug already carrying its family qualifier is returned unchanged.
    """
    prefix = f"{scope}."
    return slug if slug.startswith(prefix) else f"{prefix}{slug}"


def normalise_publish_detail(detail_type: str | None, detail: dict[str, Any]) -> dict[str, Any]:
    """A block publish or presentation detail with the type-catalog identity added.

    Adds ``name`` (the bare type id, :func:`type_slug_for`) and ``schema_id`` (the row key,
    the block id) so the consumers here read one shape. ``display_name``, ``presentation`` and
    ``relationship`` are already snake_case on the event.

    Any other detail-type is returned unchanged rather than copied, so this is safe to call
    unconditionally.
    """
    if detail_type not in (*PUBLISH_DETAIL_TYPES, *PRESENTATION_DETAIL_TYPES):
        return detail
    scope = str(detail.get("scope") or "")
    shaped = dict(detail)
    shaped["name"] = type_slug_for(str(detail.get("namespace") or ""), scope)
    shaped.setdefault("schema_id", detail.get("block_id") or "")
    return shaped
