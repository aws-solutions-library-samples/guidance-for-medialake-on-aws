"""Primary-asset selection rules — pure Python, no AWS imports.

An entity's ``primary_asset_id`` names the linked asset that represents it
visually (entity cards, the detail header's key art fallback). The lifecycle
is deliberately simple and automatic-first:

- **First link wins.** When an asset links to an entity that has no primary,
  that asset becomes primary (the route applies it with a conditional write,
  so a concurrent pair of links cannot both win).
- **Unlinking the primary promotes the oldest remaining link.** "Oldest" is by
  the relationship's ``created_at`` with ``relationship_id`` as tiebreak —
  deterministic, and matches the user's mental model of "the first asset I
  attached". No remaining asset links → the primary clears.
- **Trashing or purging the primary promotes the oldest remaining LIVE link.**
  Asset deletion happens in the assets domain, so this leg runs in the
  read-plane projector (the entities-domain consumer of the trash/purge
  events), which takes :func:`promotion_candidates` in order and promotes the
  first candidate whose asset still exists. No live candidate → the primary
  clears, and a later restore re-fills it.
- **A human override sticks.** ``PUT /entities/{id}/primary-asset`` replaces
  the automatic pick; automation only ever fills an ABSENT primary or repoints
  one whose asset was just unlinked, trashed, or purged.

- **A person is never auto-assigned a primary.** The three automatic legs above
  pick a linked asset nobody chose, which for most types is a fair stand-in
  (an interview's own video) but for a person is a frame of whichever programme
  they appear in: not a portrait. For the types in
  :data:`HUMAN_CHOSEN_PRIMARY_TYPES` automation never fills an absent primary and
  never promotes a replacement; when the chosen asset goes away the primary
  clears. Only ``PUT /entities/{id}/primary-asset`` sets it. The detail header
  then shows the chosen portrait, else the person's own stored face crop, else
  initials.

The selection itself is pure so it can be table-tested; the conditional writes
that make it race-safe live in ``infra.repositories``.
"""

from __future__ import annotations

from typing import Any

from domain.relationships import ASSET_ENDPOINT_KIND

#: Entity types whose primary asset is only ever set by a person. See the module docstring.
HUMAN_CHOSEN_PRIMARY_TYPES = frozenset({"person"})


def primary_is_human_chosen(entity_type_id: object) -> bool:
    """Whether automation must leave this entity type's primary asset to a human."""
    return str(entity_type_id or "") in HUMAN_CHOSEN_PRIMARY_TYPES


def asset_link_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The asset→entity link rows out of a mixed relationship listing.

    ``rows`` is ``list_relationships`` output (forward ``REL#`` + incoming
    incoming ``REL#`` copies). Asset links reach an entity only as incoming rows with an
    asset source; the ``source_type`` check alone identifies them because an
    entity's own forward rows always have an entity source.
    """
    return [row for row in rows if row.get("source_type") == ASSET_ENDPOINT_KIND]


def choose_promoted_asset(
    rows: list[dict[str, Any]],
    *,
    exclude_relationship_id: str | None = None,
) -> str | None:
    """The asset id to promote to primary: the OLDEST remaining asset link.

    Ordered by ``(created_at, relationship_id)`` — both strings, ISO-8601
    ``created_at`` sorts chronologically, and the id tiebreak keeps two links
    created in the same instant deterministic. Returns ``None`` when no asset
    links remain (the primary clears rather than pointing at nothing).

    ``exclude_relationship_id`` drops one link from the candidates, and it is
    what makes the unlink path correct rather than merely usually-correct. The
    caller lists the remaining links AFTER the delete has committed, and that
    Query is eventually consistent — so the row just deleted can still be in
    the result. Being the primary's own link it is often the oldest, so it wins
    the selection, and the conditional re-point then asks for
    ``expected == new`` and succeeds: the entity ends up pointing at a link
    that no longer exists, permanently, because both automatic writers refuse
    to touch a primary they did not set. That needs no concurrency at all,
    just a stale read.

    Excluding by RELATIONSHIP id and not by asset id is deliberate: the same
    asset may be linked to one entity twice under different relationship types,
    and when one of those links is removed the asset is still legitimately
    linked, so it remains a valid candidate.
    """
    links = asset_link_rows(rows)
    if exclude_relationship_id:
        links = [
            row for row in links if str(row.get("relationship_id") or "") != exclude_relationship_id
        ]
    if not links:
        return None
    oldest = min(
        links,
        key=lambda row: (str(row.get("created_at") or ""), str(row.get("relationship_id") or "")),
    )
    return str(oldest.get("source_id") or "") or None


def promotion_candidates(
    rows: list[dict[str, Any]],
    *,
    exclude_asset_id: str | None = None,
) -> list[str]:
    """The distinct linked asset ids in promotion-preference order (oldest link first).

    The tombstone and repair paths need more than :func:`choose_promoted_asset`'s
    single answer: the preferred candidate may itself be dead — trashed earlier
    (no re-point fired then, because it was not the primary), purged, or a
    fabricated id that never resolved to an asset — and liveness is an infra
    question (the tenant's assets index) this pure module cannot ask. So this
    returns the full preference order and the caller promotes the first LIVE
    candidate, or clears the primary when none is.

    Ordering is the same ``(created_at, relationship_id)`` rule as
    :func:`choose_promoted_asset`; an asset linked more than once ranks by its
    oldest link and appears once.

    ``exclude_asset_id`` disqualifies every link to one asset at once — the dual
    of ``choose_promoted_asset``'s by-RELATIONSHIP exclusion. There the removed
    thing is a single link and the asset may legitimately remain linked under
    another relationship type; here the removed thing is the asset itself, so
    every link to it is equally unpromotable.
    """
    links = asset_link_rows(rows)
    if exclude_asset_id:
        links = [row for row in links if str(row.get("source_id") or "") != exclude_asset_id]
    ordered = sorted(
        links,
        key=lambda row: (str(row.get("created_at") or ""), str(row.get("relationship_id") or "")),
    )
    candidates: list[str] = []
    seen: set[str] = set()
    for row in ordered:
        asset_id = str(row.get("source_id") or "")
        if asset_id and asset_id not in seen:
            seen.add(asset_id)
            candidates.append(asset_id)
    return candidates


def linked_asset_ids(rows: list[dict[str, Any]]) -> set[str]:
    """The distinct asset ids currently linked to the entity."""
    return {str(row.get("source_id") or "") for row in asset_link_rows(rows)} - {""}
