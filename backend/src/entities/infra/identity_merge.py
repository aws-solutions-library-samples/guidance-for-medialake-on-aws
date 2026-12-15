"""Merging two person identities: the one implementation the route and the worker run.

(``name.variant``): the ``POST /entities/{id}/merge`` route and the
``identity_review_apply`` worker (a reviewer's decision on a name-variant proposal) both call
:func:`merge_entities`, so the checks (same home face index, survivor live, loser not merged
elsewhere), the committed ``EntityMerged`` event, the art and voice follow-ups and the
Activity record cannot drift between the two.

It lives in ``infra`` rather than in the route module because the domain layer packages
``domain/`` and ``infra/`` only; a worker cannot import ``api/routes``.

Callers own their own gates: the route refuses service principals and ``policyRef``
merges in a review-gated deployment; the worker only applies a decided review.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from domain import write_errors as we
from domain.activity import ActivityContext
from domain.events import EntityMerged, entity_updated
from domain.identity import (
    MERGED,
    IdentityTransitionError,
    require_identity_bearing,
    validate_lifecycle_transition,
)
from domain.write_errors import EntityWriteError

from shared_utilities.exceptions import ConflictError, NotFoundError, UnprocessableEntityError

from . import face_lifecycle, voice_lifecycle
from .art_merge import merge_key_art
from .identity_repository import IdentityRepository
from .repositories import EntityRepository, MergeTargetMergedError

logger = logging.getLogger(__name__)

#: Most aliases a survivor carries after a merge adds the variant names.
MAX_ALIASES = 50
#: Sub-operation index of the alias write. The merge already wrote the survivor's Activity
#: row under the merge's own operation id, and the key-art step uses its low child
#: indexes, so the alias update needs an id of its own or its Activity put collides.
ALIAS_SUB_OPERATION = 1000


@dataclass(frozen=True)
class MergeAuthorization:
    """The evidence for a merge (the same shape as the route's ``IdentityAuthorization``)."""

    review_id: str | None = None
    policy_ref: str | None = None
    run_id: str | None = None

    @property
    def by_human(self) -> bool:
        return bool(self.review_id)


@dataclass(frozen=True)
class MergeActor:
    """Who merges: the deciding user (worker) or the request's principal (route)."""

    tenant_id: str
    user_id: str = ""
    principal_type: str = "user"
    principal_id: str = ""


def audit_entry(kind: str, authorization: Any, actor: Any, **detail: Any) -> dict[str, Any]:
    """The record of a transition and the evidence behind it (Activity ``details``)."""
    entry: dict[str, Any] = {
        "kind": kind,
        "at": datetime.now(UTC).isoformat(),
        "performed_by": actor.user_id or getattr(actor, "principal_id", ""),
        "performed_by_type": getattr(actor, "principal_type", "user"),
        "by_human": authorization.by_human,
    }
    if authorization.review_id:
        entry["review_id"] = authorization.review_id
    else:
        entry["policy_ref"] = authorization.policy_ref
        entry["run_id"] = authorization.run_id
    entry.update({key: value for key, value in detail.items() if value is not None})
    return entry


def require_same_home_index(
    identity: IdentityRepository, tenant_id: str, loser_id: str, survivor_id: str
) -> None:
    """Both identities must be enrolled in the same face index, or in none.

    tenant-face-indexes an identity's vectors live in exactly one index, and merging
    two identities homed in different indexes would leave the survivor with vectors in
    two collections. Re-indexing is out of scope, so the merge is refused.
    """
    loser = identity.get_face_profile(tenant_id, loser_id) or {}
    survivor = identity.get_face_profile(tenant_id, survivor_id) or {}
    loser_home = str(loser.get("collection_id") or "")
    survivor_home = str(survivor.get("collection_id") or "")
    if loser_home and survivor_home and loser_home != survivor_home:
        raise UnprocessableEntityError(
            f"'{loser_id}' is enrolled in face index '{loser_home}' and "
            f"'{survivor_id}' in '{survivor_home}'; identities in different face "
            "indexes cannot be merged without re-indexing, which this deployment does "
            "not perform. Erase one identity's faces first. [FACE_INDEX_MISMATCH]"
        )


def _merged_aliases(survivor: dict[str, Any], names: list[str]) -> list[str] | None:
    """The survivor's aliases plus *names* (case-insensitive dedupe), or ``None`` if unchanged."""
    current = [str(a) for a in survivor.get("aliases") or [] if str(a).strip()]
    seen = {a.casefold() for a in current} | {str(survivor.get("name") or "").casefold()}
    added = False
    for name in names:
        clean = " ".join(str(name or "").split())
        if clean and clean.casefold() not in seen:
            current.append(clean)
            seen.add(clean.casefold())
            added = True
    return current[:MAX_ALIASES] if added else None


def merge_entities(
    actor: Any,
    loser_id: str,
    survivor_id: str,
    *,
    authorization: Any,
    activity: ActivityContext,
    extra_aliases: list[str] | tuple[str, ...] = (),
    entities: EntityRepository | None = None,
    identity: IdentityRepository | None = None,
    audit_kind: str = "merge",
    audit_detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Mark *loser_id* merged into *survivor_id*; return the loser's updated row.

    *audit_kind* and *audit_detail* name the merge in the Activity record's details: the
    post-fusion automatic merge (person-faces) records ``identity.auto_merged`` with
    the agreeing evidence, so the person page tells it apart from a reviewer's merge.

    Idempotent: a loser already merged into the same survivor is returned unchanged
    (the alias step still runs, so a retried worker converges). *extra_aliases* (for a
    name variant, the loser's name and aliases) are added to the survivor's aliases.

    Raises ``NotFoundError`` (either side missing), ``EntityWriteError`` (purging),
    ``UnprocessableEntityError`` (survivor merged elsewhere, illegal transition, face
    index mismatch) and ``ConflictError`` (the survivor was merged at commit time).
    """
    entities = entities or EntityRepository()
    identity = identity or IdentityRepository()
    tenant_id = actor.tenant_id
    if loser_id == survivor_id:
        raise UnprocessableEntityError("an entity cannot be merged into itself")

    item = entities.get(tenant_id, loser_id)
    if item is None or item.get("status") == "deleted":
        raise NotFoundError(f"Entity '{loser_id}' not found")
    survivor = entities.get(tenant_id, survivor_id)
    if survivor is None or survivor.get("status") == "deleted":
        raise NotFoundError(f"Merge target '{survivor_id}' not found")
    # Both ends: a role has no faces or identity history to merge away, and merging a
    # person INTO a role would hand the person's faces and audit trail to something that
    # cannot carry them.
    require_identity_bearing(item)
    require_identity_bearing(survivor)
    # Plan the survivor must be active and not purging, and the loser active. The
    # commit enforces the same conditions atomically; this answers with the named code
    # before any write is built.
    if survivor.get("status") == "purging":
        raise EntityWriteError(we.ENTITY_PURGING, survivor_id)
    if item.get("status") == "purging":
        raise EntityWriteError(we.ENTITY_PURGING, loser_id)
    if survivor.get("lifecycle_state") == MERGED:
        raise UnprocessableEntityError(
            f"Merge target '{survivor_id}' is itself merged into "
            f"'{survivor.get('merged_into')}' — merge into that entity instead"
        )

    if item.get("lifecycle_state") == MERGED and item.get("merged_into") == survivor_id:
        logger.info(
            "Merge is already applied; returning the existing row",
            extra={"entity_id": loser_id, "merged_into": survivor_id},
        )
        _add_aliases(entities, actor, survivor, extra_aliases, authorization, activity)
        return item

    try:
        lifecycle = validate_lifecycle_transition(item.get("lifecycle_state"), MERGED)
    except IdentityTransitionError as exc:
        raise UnprocessableEntityError(str(exc)) from exc

    require_same_home_index(identity, tenant_id, loser_id, survivor_id)

    entry = audit_entry(
        audit_kind, authorization, actor, merged_into=survivor_id, **(audit_detail or {})
    )
    performed_by = actor.user_id or getattr(actor, "principal_id", "")
    # The write is conditioned on the SURVIVOR still being live at commit time:
    # the read-side "target is itself merged" check above cannot stop two
    # opposite-direction merges that both read before either wrote.
    try:
        updated = entities.merge_into(
            tenant_id,
            loser_id,
            survivor_id,
            {"lifecycle_state": lifecycle, "merged_into": survivor_id},
            ctx=activity,
            details=entry,
            event_for=lambda after: [
                entity_updated(tenant_id, after, actor.user_id),
                EntityMerged(
                    canonical_entity_id=survivor_id,
                    merged_entity_id=loser_id,
                    confidence_score=1.0,
                    tenant_id=tenant_id,
                    performed_by=performed_by,
                ),
            ],
        )
    except MergeTargetMergedError as exc:
        raise ConflictError(str(exc)) from exc
    if updated is None:
        raise NotFoundError(f"Entity '{loser_id}' not found")

    # Presentation art follows the surviving identity; best effort (the helper swallows
    # and logs per slot), because the merge is the write a human just confirmed.
    art_result = merge_key_art(
        tenant_id=tenant_id,
        loser_entity_id=loser_id,
        winner_entity_id=survivor_id,
        user_id=actor.user_id,
        ctx=activity,
        entities=entities,
    )
    if art_result.get("adopted"):
        logger.info(
            "Surviving identity adopted the merged identity's art",
            extra={"winner": survivor_id, "slots": art_result["adopted"]},
        )

    # Voice evidence follows the surviving identity. Not
    # allowed to fail the committed merge; logged at ERROR so it is not silent.
    try:
        moved = voice_lifecycle.repoint_on_merge(identity, tenant_id, loser_id, survivor_id)
        if moved["voice_repointed"]:
            logger.info(
                "Surviving identity took over the merged identity's voice evidence",
                extra={"winner": survivor_id, **moved},
            )
    except Exception:  # noqa: BLE001 — the merge is committed; see above
        logger.exception(
            "Re-pointing voice evidence after a merge failed",
            extra={"loser": loser_id, "winner": survivor_id},
        )

    # The loser's face clusters follow the survivor too (person-faces): bound to the
    # survivor, and a same_face proposal when both persons had clusters. Same rule: the
    # merge is committed, so a failure is logged and not raised.
    try:
        rebound = face_lifecycle.rebind_person_clusters(tenant_id, loser_id, survivor_id)
        if rebound:
            logger.info(
                "Surviving identity took over the merged identity's face clusters",
                extra={"winner": survivor_id, "face_clusters": rebound},
            )
    except Exception:  # noqa: BLE001 — the merge is committed; see above
        logger.exception(
            "Re-binding face clusters after a merge failed",
            extra={"loser": loser_id, "winner": survivor_id},
        )

    _add_aliases(entities, actor, survivor, extra_aliases, authorization, activity)
    return updated


def _add_aliases(
    entities: EntityRepository,
    actor: Any,
    survivor: dict[str, Any],
    names: list[str] | tuple[str, ...],
    authorization: Any,
    activity: ActivityContext,
) -> None:
    """Add the variant names to the survivor (person-faces). Best effort after the merge."""
    aliases = _merged_aliases(survivor, list(names))
    if aliases is None:
        return
    survivor_id = str(survivor.get("entity_id") or "")
    try:
        entities.update(
            actor.tenant_id,
            survivor_id,
            {"aliases": aliases},
            ctx=activity.child(ALIAS_SUB_OPERATION),
            details=audit_entry("merge_aliases", authorization, actor, aliases=aliases),
            event_for=lambda after: entity_updated(actor.tenant_id, after, actor.user_id),
        )
    except Exception:  # noqa: BLE001 — the merge itself is committed
        logger.exception(
            "Adding the merged names to the survivor's aliases failed",
            extra={"survivor": survivor_id},
        )
