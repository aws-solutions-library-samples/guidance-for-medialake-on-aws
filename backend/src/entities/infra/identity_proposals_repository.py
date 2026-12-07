"""Name-variant and evidence-conflict proposal rows.

``NAMEPROPOSAL#{pairKey}`` holds one ``name.variant`` question per person pair (the two ids
sorted and joined with ``~``); ``EVIDENCEPROPOSAL#{scope}#{subject}`` one ``evidence.conflict``
question per scope (hour or asset) and subject (written by a later release). Both follow the voice
registry's proposal rules: a conditional put raises a proposal once, a conditional update
closes it, and both go through the outbox hooks (``publish_open`` after the put,
``publish_closed`` after the close). ``HUMANDECISION#`` rows record a reviewer's choice for
one subject under one assignment id.

The rows live on ``entities-control`` under the tenant partition.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from shared_utilities import entity_keys as ek

from . import identity_keys as keys
from . import proposal_outbox

_resource: Any = None


def _dynamodb() -> Any:
    global _resource  # noqa: PLW0603
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource


def _control() -> Any:
    return _dynamodb().Table(ek.control_table_name())


def _pk(tenant_id: str) -> str:
    return ek.tenant_pk(tenant_id)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _dec(value: Any) -> Any:
    if isinstance(value, float):
        return Decimal(str(round(value, 6)))
    if isinstance(value, dict):
        return {k: _dec(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [_dec(v) for v in value]
    return value


def _conditional_failed(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def evidence_proposal_id(scope: str, subject: str) -> str:
    """A deterministic id for an evidence proposal (the review item's proposal id)."""
    digest = hashlib.sha256(f"{scope}|{subject}".encode()).hexdigest()
    return f"ep{digest[:22]}"


def _first_agreement_fields(agreement: dict[str, Any] | None) -> dict[str, Any]:
    """The agreement fields of a new ``name.variant`` row (``agreement_rev`` 1)."""
    if not agreement:
        return {}
    hour = str(agreement.get("hour") or "")
    basis = str(agreement.get("basis") or "")
    if not (hour and basis):
        return {}
    fields: dict[str, Any] = {
        "agreements": [hour],
        "agreement_bases": [basis],
        "agreement_evidence": [
            {"asset_id": hour, "text": f"{agreement.get('subject') or ''}: {basis}"}
        ],
        "agreement_name_hours": [hour] if agreement.get("name_evidence") else [],
        "agreement_rev": 1,
    }
    if agreement.get("two_cards"):
        fields["auto_blocked"] = "two_cards"
    return fields


#: Read-modify-write rounds :meth:`IdentityProposalsRepository.record_agreement` tries.
AGREEMENT_ATTEMPTS = 4


class IdentityProposalsRepository:
    """``NAMEPROPOSAL#``, ``EVIDENCEPROPOSAL#`` and ``HUMANDECISION#`` rows."""

    # ------------------------------------------------------------------ name.variant

    def put_name_proposal(
        self,
        tenant_id: str,
        *,
        a: str,
        b: str,
        name_similarity: float,
        structural_score: float | None,
        a_name: str,
        b_name: str,
        a_aliases: list[str],
        b_aliases: list[str],
        a_asset_count: int | None,
        b_asset_count: int | None,
        source: str = "identity_resolution",
        first_agreement: dict[str, Any] | None = None,
    ) -> str | None:
        """Raise a ``name.variant`` proposal once. Returns its pair key, or ``None``.

        ``first_agreement`` (``{hour, basis, subject, two_cards, name_evidence}``, the
        evidence-agreements
        route) is written into the new row before it is published, so the review item opens
        with the card and biometric agreement that raised it.
        """
        pair = keys.name_pair_key(a, b)
        first, second = pair.split("~", 1)
        # Keep each side's facts with its id after sorting.
        facts = {
            a: (a_name, a_aliases, a_asset_count),
            b: (b_name, b_aliases, b_asset_count),
        }
        item = _dec(
            {
                "PK": _pk(tenant_id),
                "SK": keys.name_proposal_sk(pair),
                "item_type": "name_proposal",
                "proposal_kind": "name.variant",
                "tenant_id": tenant_id,
                "proposal_id": pair,
                "a": first,
                "b": second,
                "a_name": facts[first][0],
                "b_name": facts[second][0],
                "a_aliases": list(facts[first][1] or [])[:20],
                "b_aliases": list(facts[second][1] or [])[:20],
                "a_asset_count": facts[first][2],
                "b_asset_count": facts[second][2],
                "name_similarity": float(name_similarity),
                "structural_score": (
                    float(structural_score) if structural_score is not None else None
                ),
                "source": source,
                "status": "open",
                "created_at": _now(),
                **_first_agreement_fields(first_agreement),
            }
        )
        try:
            _control().put_item(Item=item, ConditionExpression="attribute_not_exists(SK)")
        except ClientError as exc:
            if _conditional_failed(exc):
                return None
            raise
        proposal_outbox.publish_open(tenant_id, item)
        return pair

    def get_name_proposal(self, tenant_id: str, pair_key: str) -> dict[str, Any] | None:
        response = _control().get_item(
            Key={"PK": _pk(tenant_id), "SK": keys.name_proposal_sk(pair_key)},
            ConsistentRead=True,
        )
        return response.get("Item")

    def record_agreement(
        self,
        tenant_id: str,
        pair_key: str,
        *,
        hour: str,
        basis: str,
        subject: str,
        two_cards: bool,
        name_evidence: bool = False,
    ) -> dict[str, Any] | None:
        """Record that *hour* saw card and biometric evidence agree on the pair.

        ``agreements`` holds each distinct hour once, ``agreement_name_hours`` each hour
        whose report had a name-evidence basis (*name_evidence*; condition 3 counts these),
        and
        ``agreement_evidence`` the basis and subject of each, capped at the item's 24
        evidence entries. A pair both carded in one hour is marked ``auto_blocked:
        two_cards`` for good. Only an open proposal is written; returns the row after the
        write, or ``None`` when the proposal is gone or closed.

        The lists are rebuilt from a read, so the write is conditioned on the row's
        ``agreement_rev`` still being the one read (optimistic concurrency): two hours
        reporting at once cannot replace each other's agreement. A lost race re-reads and
        tries again.

        A write that changed the row republishes ``IdentityProposalOpened`` with the new
        ``agreement_rev``; the Reviews worker replaces the open item's evidence and context
        with it (an older revision is refused there), so the reviewer sees every agreement.
        """
        sk = keys.name_proposal_sk(pair_key)
        for _attempt in range(AGREEMENT_ATTEMPTS):
            row = self.get_name_proposal(tenant_id, pair_key)
            if row is None or row.get("status") != "open":
                return None
            hours = [str(h) for h in row.get("agreements") or []]
            name_hours = [str(h) for h in row.get("agreement_name_hours") or []]
            evidence = [e for e in row.get("agreement_evidence") or [] if isinstance(e, dict)]
            old_bases = sorted(str(b) for b in row.get("agreement_bases") or [])
            bases = sorted(set(old_bases) | {basis})
            changed = bases != old_bases
            if hour not in hours:
                hours.append(hour)
                evidence = (evidence + [{"asset_id": hour, "text": f"{subject}: {basis}"}])[-24:]
                changed = True
            if name_evidence and hour not in name_hours:
                name_hours.append(hour)
                changed = True
            block = two_cards and row.get("auto_blocked") != "two_cards"
            if not (changed or block):
                return row
            rev = int(row.get("agreement_rev") or 0)
            sets = [
                "agreements = :h",
                "agreement_evidence = :e",
                "agreement_bases = :b",
                "agreement_name_hours = :nh",
                "agreement_rev = :next",
            ]
            values: dict[str, Any] = {
                ":h": hours,
                ":e": evidence,
                ":b": bases,
                ":nh": name_hours,
                ":open": "open",
                ":rev": rev,
                ":next": rev + 1,
            }
            if block:
                sets.append("auto_blocked = :blocked")
                values[":blocked"] = "two_cards"
            try:
                response = _control().update_item(
                    Key={"PK": _pk(tenant_id), "SK": sk},
                    UpdateExpression="SET " + ", ".join(sets),
                    ConditionExpression=(
                        "#s = :open AND (attribute_not_exists(agreement_rev) OR agreement_rev = :rev)"
                    ),
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues=_dec(values),
                    ReturnValues="ALL_NEW",
                )
            except ClientError as exc:
                if _conditional_failed(exc):
                    continue  # closed meanwhile, or another hour wrote first: re-read
                raise
            written = response.get("Attributes") or row
            proposal_outbox.publish_open(tenant_id, written)
            return written
        raise RuntimeError(
            f"the agreement on {pair_key} kept changing; the caller's retry records it"
        )

    def mark_auto_merge_intent(
        self, tenant_id: str, pair_key: str, *, survivor: str, loser: str
    ) -> bool:
        """Record the automatic merge about to run on the open proposal.

        Written before the merge, so a retry after a merge that committed and a close that
        did not can finish the close. ``False`` when the proposal is gone or closed.
        """
        try:
            _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.name_proposal_sk(pair_key)},
                UpdateExpression="SET auto_merge_intent = :i",
                ConditionExpression="#s = :open",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":i": {"survivor": survivor, "loser": loser, "at": _now()},
                    ":open": "open",
                },
            )
        except ClientError as exc:
            if _conditional_failed(exc):
                return False
            raise
        return True

    def clear_auto_merge_intent(self, tenant_id: str, pair_key: str) -> None:
        """Remove the intent after the merge itself refused (the proposal stays open)."""
        try:
            _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.name_proposal_sk(pair_key)},
                UpdateExpression="REMOVE auto_merge_intent",
                ConditionExpression="attribute_exists(SK)",
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise

    # ------------------------------------------------------------------ evidence.conflict

    def put_evidence_proposal(
        self,
        tenant_id: str,
        *,
        scope: str,
        assignment_id: str,
        subject: str,
        person_ids: list[str],
        score: float | None = None,
        evidence_refs: list[dict[str, Any]] | None = None,
    ) -> str | None:
        """Raise an ``evidence.conflict`` proposal once per (scope, subject, persons)."""
        persons = sorted({p for p in person_ids if p})
        key_subject = f"{assignment_id}#{subject}#{'~'.join(persons)}".replace("#", ":")
        pid = evidence_proposal_id(scope, key_subject)
        item = _dec(
            {
                "PK": _pk(tenant_id),
                "SK": keys.evidence_proposal_sk(scope, key_subject),
                "item_type": "evidence_proposal",
                "proposal_kind": "evidence.conflict",
                "tenant_id": tenant_id,
                "proposal_id": pid,
                "scope": scope,
                "assignment_id": assignment_id,
                "subject": subject,
                "subjects": [{"role": "candidate", "entity_id": p} for p in persons][:4],
                "evidence_refs": list(evidence_refs or [])[:24],
                "score": score,
                "status": "open",
                "created_at": _now(),
            }
        )
        try:
            _control().put_item(Item=item, ConditionExpression="attribute_not_exists(SK)")
        except ClientError as exc:
            if _conditional_failed(exc):
                return None
            raise
        proposal_outbox.publish_open(tenant_id, item)
        return pid

    def find_evidence_proposal(self, tenant_id: str, proposal_id: str) -> dict[str, Any] | None:
        """An evidence proposal by id (paged scan of the tenant's evidence proposals)."""
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_pk(tenant_id))
            & Key("SK").begins_with(keys.EVIDENCEPROPOSAL),
        }
        while True:
            response = _control().query(**kwargs)
            for row in response.get("Items", []):
                if str(row.get("proposal_id") or "") == proposal_id:
                    return row
            last = response.get("LastEvaluatedKey")
            if not last:
                return None
            kwargs["ExclusiveStartKey"] = last

    # ------------------------------------------------------------------ closing

    def decide(self, tenant_id: str, row: dict[str, Any], *, status: str, decided_by: str) -> bool:
        """Close an open name or evidence proposal. ``False`` when it was already closed."""
        try:
            response = _control().update_item(
                Key={"PK": row["PK"], "SK": row["SK"]},
                # close_pending until IdentityProposalClosed is published (outbox).
                UpdateExpression=(
                    "SET #s = :s, decided_by = :by, decided_at = :now, close_pending = :t"
                ),
                ConditionExpression="#s = :open",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":s": status,
                    ":by": decided_by,
                    ":now": _now(),
                    ":open": "open",
                    ":t": True,
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if _conditional_failed(exc):
                return False
            raise
        proposal_outbox.publish_close_and_confirm(
            tenant_id, response.get("Attributes") or row, status, decided_by=decided_by
        )
        return True

    def delete_prefixes(self, tenant_id: str, prefixes: tuple[str, ...]) -> int:
        """Delete every row of the tenant under each prefix (after ``close_all_open``)."""
        deleted = 0
        with _control().batch_writer() as batch:
            for prefix in prefixes:
                kwargs: dict[str, Any] = {
                    "KeyConditionExpression": Key("PK").eq(_pk(tenant_id))
                    & Key("SK").begins_with(prefix),
                    "ProjectionExpression": "PK, SK",
                }
                while True:
                    response = _control().query(**kwargs)
                    for row in response.get("Items", []):
                        batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
                        deleted += 1
                    last = response.get("LastEvaluatedKey")
                    if not last:
                        break
                    kwargs["ExclusiveStartKey"] = last
        return deleted

    # ------------------------------------------------------------------ human decisions

    def put_human_decision(
        self,
        tenant_id: str,
        *,
        scope: str,
        assignment_id: str,
        subject: str,
        person_id: str,
        decided_by: str,
        review_id: str = "",
    ) -> dict[str, Any]:
        """Record a reviewer's ``confirmed`` choice for one subject (idempotent overwrite)."""
        item = {
            "PK": _pk(tenant_id),
            "SK": keys.human_decision_sk(scope, assignment_id, subject),
            "item_type": "human_decision",
            "tenant_id": tenant_id,
            "scope": scope,
            "assignment_id": assignment_id,
            "subject": subject,
            "person_id": person_id,
            "via": "confirmed",
            "decided_by": decided_by,
            "review_id": review_id,
            "decided_at": _now(),
        }
        _control().put_item(Item=item)
        return item
