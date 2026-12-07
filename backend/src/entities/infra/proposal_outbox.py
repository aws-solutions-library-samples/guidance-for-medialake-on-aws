"""The identity proposal outbox.

Every identity proposal row on ``entities-control`` (``VOICEPROPOSAL#``, ``FACEPROPOSAL#``,
``NAMEPROPOSAL#``, ``EVIDENCEPROPOSAL#``) is the domain record of an open question for a
reviewer. The Reviews service's ``identity.proposal`` item is the queue entry, and EventBridge
is the only path between the two domains (backend rule 10):

* :func:`publish_open` publishes ``IdentityProposalOpened`` and then sets the row's
  ``review_published_at`` conditionally. A failed publish logs a WARNING and leaves the field
  unset; sweeper pass 8 (:func:`publish_unpublished`) publishes it later.
* :func:`publish_closed` publishes ``IdentityProposalClosed`` with the outcome.
* :func:`close_all_open` publishes ``IdentityProposalClosed`` for every open row under the
  given prefixes (optionally only rows naming one person) BEFORE a purge or an erasure
  deletes them, and raises when a publish fails so the caller's retry runs it again.

The hooks sit in the repositories (``VoiceRegistryRepository.put_proposal`` and
``decide_proposal``, ``IdentityProposalsRepository``), so every writer is covered whichever
route or worker calls them.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from domain.events import IdentityProposalClosed, IdentityProposalOpened

from shared_utilities import entity_keys as ek
from shared_utilities.events import publish_event

from . import identity_keys as keys

logger = logging.getLogger(__name__)

#: The closed set of proposal kinds (requirements).
PROPOSAL_KINDS: tuple[str, ...] = (
    "voice.same_voice",
    "voice.name_conflict",
    "voice.merge_refused",
    "voice.bind_conflict",
    "voice.voice_tag_conflict",
    "face.match",
    "face.same_face",
    "face.bind_conflict",
    "face.name_conflict",
    "face.voice_bind",
    "name.variant",
    "evidence.conflict",
)

#: The close outcome of a ``name.variant`` proposal the entities domain merged itself
#: after card and biometric evidence agreed in two hours. The Reviews worker
#: cancels the open item with it (``decided_elsewhere``), so no reviewer decides it twice.
OUTCOME_AUTO_MERGED = "auto_merged"

#: Most subjects and evidence entries an item carries (the Reviews payload bounds).
MAX_SUBJECTS = 4
MAX_EVIDENCE = 24

#: Open rows published per tenant per sweeper run (pass 8), oldest first.
SWEEP_PUBLISH_LIMIT = 500

_resource: Any = None


class ProposalPublishError(RuntimeError):
    """An ``IdentityProposalClosed`` could not be published before a delete."""


def _dynamodb() -> Any:
    global _resource  # noqa: PLW0603
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource


def _control() -> Any:
    return _dynamodb().Table(ek.control_table_name())


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Row → event
# ---------------------------------------------------------------------------


def proposal_kind(row: dict[str, Any]) -> str:
    """The kind of a proposal row (``voice.*`` rows store only their kind)."""
    explicit = str(row.get("proposal_kind") or "")
    if explicit:
        return explicit
    if str(row.get("item_type") or "") == "voice_proposal":
        return f"voice.{row.get('kind') or ''}"
    return str(row.get("kind") or "")


def proposal_id(row: dict[str, Any]) -> str:
    return str(row.get("proposal_id") or "")


def _subject(role: str, value: str) -> dict[str, Any] | None:
    if not value:
        return None
    if value.startswith(("vs_", "fc_")):
        return {"role": role, "cluster_id": value}
    return {"role": role, "entity_id": value}


def subjects_of(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The proposal's subjects: ``a``, ``b`` and, for a voice bind conflict, the person."""
    explicit = row.get("subjects")
    if isinstance(explicit, list) and explicit:
        return [_plain(s) for s in explicit[:MAX_SUBJECTS] if isinstance(s, dict)]
    found: list[dict[str, Any]] = []
    for role in ("a", "b"):
        subject = _subject(role, str(row.get(role) or ""))
        if subject is not None:
            name = row.get(f"{role}_name")
            if name:
                subject["name"] = str(name)
            found.append(subject)
    evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
    person = str((evidence or {}).get("personId") or "")
    if person and all(s.get("entity_id") != person for s in found):
        found.append({"role": "person", "entity_id": person})
    return found[:MAX_SUBJECTS]


def evidence_of(row: dict[str, Any]) -> list[dict[str, Any]]:
    """Evidence references (asset, time, crop, text) shown on the item.

    A ``name.variant`` row's card and biometric agreements (``agreement_evidence``, one per
    hour) follow the row's own references; the newest are kept within the cap.
    """
    agreed = [_plain(e) for e in row.get("agreement_evidence") or [] if isinstance(e, dict)]
    explicit = row.get("evidence_refs")
    if isinstance(explicit, list):
        refs = [_plain(e) for e in explicit if isinstance(e, dict)]
        return _capped(refs, agreed)
    evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
    hour = str((evidence or {}).get("hour") or "")
    refs: list[dict[str, Any]] = []
    if hour:
        ref: dict[str, Any] = {"asset_id": hour}
        speaker = (evidence or {}).get("h")
        if speaker not in (None, ""):
            ref["text"] = f"S{speaker}"
        refs.append(ref)
    return _capped(refs, agreed)


def _capped(refs: list[dict[str, Any]], agreed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The row's references first, then the newest agreements, at most ``MAX_EVIDENCE``."""
    refs = refs[:MAX_EVIDENCE]
    room = MAX_EVIDENCE - len(refs)
    return refs + (agreed[-room:] if room > 0 and agreed else [])


def score_of(row: dict[str, Any]) -> float | None:
    """0–100. Voice cosines (0–1) are scaled ×100."""
    raw = row.get("score")
    if raw is None:
        raw = row.get("name_similarity")
    if raw is None:
        return None
    value = float(raw)
    if value <= 1.0:
        value *= 100.0
    return round(max(0.0, min(100.0, value)), 2)


def context_of(row: dict[str, Any]) -> dict[str, Any]:
    """The proposal's own evidence record, plus the name-variant facts a reviewer needs."""
    context: dict[str, Any] = {}
    evidence = row.get("evidence")
    if isinstance(evidence, dict):
        context.update(_plain(evidence))
    for field in (
        "a_aliases",
        "b_aliases",
        "a_asset_count",
        "b_asset_count",
        "name_similarity",
        "structural_score",
        "scope",
        "assignment_id",
        "subject",
        "agreements",
        "agreement_bases",
        "agreement_name_hours",
        "agreement_rev",
        "auto_blocked",
    ):
        if row.get(field) is not None:
            context[field] = _plain(row[field])
    return context


def opened_event(
    tenant_id: str, row: dict[str, Any], *, team_id: str | None
) -> IdentityProposalOpened:
    return IdentityProposalOpened(
        tenant_id=tenant_id,
        proposal_kind=proposal_kind(row),
        proposal_id=proposal_id(row),
        subjects=subjects_of(row),
        score=score_of(row),
        evidence=evidence_of(row),
        context=context_of(row),
        created_at=str(row.get("created_at") or ""),
        team_id=team_id or None,
    )


# ---------------------------------------------------------------------------
# Publishing
# ---------------------------------------------------------------------------


def review_team_id(tenant_id: str) -> str | None:
    """The tenant's ``identityReviewTeamId`` (one read per publish batch)."""
    try:
        row = (
            _control()
            .get_item(Key={"PK": ek.tenant_pk(tenant_id), "SK": keys.face_settings_sk()})
            .get("Item")
        ) or {}
    except ClientError:
        logger.warning(
            "Could not read the identity review team; the item is created unassigned",
            extra={"tenant_id": tenant_id},
            exc_info=True,
        )
        return None
    return str(row.get("identity_review_team_id") or "") or None


def publish_open(
    tenant_id: str, row: dict[str, Any], *, team_id: str | None | object = ...
) -> bool:
    """Publish ``IdentityProposalOpened`` for *row*, then mark it published.

    Never raises: a proposal write must not fail because the queue is unreachable. A failed
    publish logs a WARNING and leaves ``review_published_at`` unset for sweeper pass 8.
    """
    kind = proposal_kind(row)
    if kind not in PROPOSAL_KINDS or not proposal_id(row):
        logger.warning(
            "Not publishing an identity proposal with an unknown kind or no id",
            extra={"tenant_id": tenant_id, "kind": kind, "proposal_id": proposal_id(row)},
        )
        return False
    team = review_team_id(tenant_id) if team_id is ... else team_id
    try:
        event_id = publish_event(opened_event(tenant_id, row, team_id=team))  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 - see docstring
        event_id = None
        logger.warning("IdentityProposalOpened publish raised", exc_info=True)
    if event_id is None:
        logger.warning(
            "IdentityProposalOpened was not published; sweeper pass 8 will retry",
            extra={"tenant_id": tenant_id, "kind": kind, "proposal_id": proposal_id(row)},
        )
        return False
    try:
        _control().update_item(
            Key={"PK": row["PK"], "SK": row["SK"]},
            UpdateExpression="SET review_published_at = :now",
            ConditionExpression="attribute_exists(SK)",
            ExpressionAttributeValues={":now": _now()},
        )
    except ClientError as exc:
        # A row deleted since (a purge) or a transient failure: the event is out, and a
        # duplicate publish later is a no-op on the Reviews side (deterministic item id).
        logger.warning(
            "Published an identity proposal but could not mark the row",
            extra={"tenant_id": tenant_id, "proposal_id": proposal_id(row), "error": str(exc)},
        )
    return True


def publish_closed(
    tenant_id: str, row: dict[str, Any], outcome: str, *, decided_by: str = ""
) -> bool:
    """Publish ``IdentityProposalClosed``. Returns whether the bus accepted it."""
    event_id = publish_event(
        IdentityProposalClosed(
            tenant_id=tenant_id,
            proposal_kind=proposal_kind(row),
            proposal_id=proposal_id(row),
            outcome=outcome,
            decided_by=decided_by,
        )
    )
    if event_id is None:
        logger.warning(
            "IdentityProposalClosed was not published",
            extra={"tenant_id": tenant_id, "proposal_id": proposal_id(row), "outcome": outcome},
        )
        return False
    return True


#: Set on a proposal row in the same conditional update that closes it, and removed once
#: ``IdentityProposalClosed`` is on the bus, so a close whose publish failed is published
#: again by sweeper pass 8 rather than lost (the row is no longer ``open``).
CLOSE_PENDING = "close_pending"


def publish_close_and_confirm(
    tenant_id: str, row: dict[str, Any], outcome: str, *, decided_by: str = ""
) -> bool:
    """Publish ``IdentityProposalClosed`` for a just-closed row and clear its pending marker.

    Never raises: the close is committed. A failed publish leaves ``close_pending`` set
    for sweeper pass 8 (:func:`publish_pending_closes`).
    """
    try:
        published = publish_closed(tenant_id, row, outcome, decided_by=decided_by)
    except Exception:  # noqa: BLE001 - see docstring
        logger.warning("IdentityProposalClosed publish raised", exc_info=True)
        published = False
    if not published:
        return False
    try:
        _control().update_item(
            Key={"PK": row["PK"], "SK": row["SK"]},
            UpdateExpression="REMOVE close_pending",
            ConditionExpression="attribute_exists(SK)",
        )
    except ClientError as exc:
        # The event is out; a later republish is a no-op on the Reviews side.
        logger.warning(
            "Published a proposal close but could not clear its marker",
            extra={"tenant_id": tenant_id, "proposal_id": proposal_id(row), "error": str(exc)},
        )
    return True


def publish_pending_closes(tenant_id: str, *, limit: int = SWEEP_PUBLISH_LIMIT) -> dict[str, int]:
    """Sweeper pass 8: publish every closed row still marked ``close_pending``."""
    pending: list[dict[str, Any]] = []
    for prefix in keys.IDENTITY_PROPOSAL_PREFIXES:
        pending.extend(_rows(tenant_id, prefix, FilterExpression=Attr(CLOSE_PENDING).eq(True)))
    published = 0
    for row in pending[:limit]:
        outcome = str(row.get("status") or "decided")
        if publish_close_and_confirm(
            tenant_id, row, outcome, decided_by=str(row.get("decided_by") or "")
        ):
            published += 1
    return {"pending": len(pending), "published": published}


def _rows(tenant_id: str, prefix: str, **extra: Any) -> Iterator[dict[str, Any]]:
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(ek.tenant_pk(tenant_id))
        & Key("SK").begins_with(prefix),
        **extra,
    }
    while True:
        response = _control().query(**kwargs)
        yield from response.get("Items", [])
        last = response.get("LastEvaluatedKey")
        if not last:
            return
        kwargs["ExclusiveStartKey"] = last


def names_person(row: dict[str, Any], entity_id: str) -> bool:
    """Whether a proposal row names *entity_id* among its subjects."""
    return any(s.get("entity_id") == entity_id for s in subjects_of(row))


def open_rows(
    tenant_id: str, prefixes: Iterable[str], *, subject: str | None = None
) -> list[dict[str, Any]]:
    """Every open proposal row under *prefixes* (optionally only those naming *subject*)."""
    found: list[dict[str, Any]] = []
    for prefix in prefixes:
        for row in _rows(tenant_id, prefix, FilterExpression=Attr("status").eq("open")):
            if subject is None or names_person(row, subject):
                found.append(row)
    return found


def close_all_open(
    tenant_id: str,
    prefixes: Iterable[str] = keys.IDENTITY_PROPOSAL_PREFIXES,
    *,
    outcome: str = "purged",
    subject: str | None = None,
) -> int:
    """Publish ``IdentityProposalClosed`` for every open row, BEFORE the caller deletes them.

    Raises :class:`ProposalPublishError` when a publish fails, so the purge's own retry
    runs it again (rows already deleted then publish nothing). Returns how many.
    """
    rows = open_rows(tenant_id, prefixes, subject=subject)
    failed = 0
    for row in rows:
        if not publish_closed(tenant_id, row, outcome, decided_by="system"):
            failed += 1
    if failed:
        raise ProposalPublishError(
            f"{failed} IdentityProposalClosed event(s) for tenant {tenant_id} could not be "
            "published; nothing was deleted"
        )
    return len(rows)


def publish_unpublished(tenant_id: str, *, limit: int = SWEEP_PUBLISH_LIMIT) -> dict[str, int]:
    """Sweeper pass 8: publish every open row with no ``review_published_at``, oldest first."""
    pending = [
        row
        for row in open_rows(tenant_id, keys.IDENTITY_PROPOSAL_PREFIXES)
        if not row.get("review_published_at")
    ]
    pending.sort(key=lambda r: str(r.get("created_at") or ""))
    team = review_team_id(tenant_id)
    published = 0
    for row in pending[:limit]:
        if publish_open(tenant_id, row, team_id=team):
            published += 1
    return {"pending": len(pending), "published": published}
