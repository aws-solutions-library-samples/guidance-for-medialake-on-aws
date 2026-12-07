"""Applying a reviewer's decision on an identity proposal.

One per-kind rule, read off the proposal row's shape, used by both the
``identity_review_apply`` worker (a decision made in the Reviews identity queue) and the
``POST /entities/voices/proposals/{id}/decide`` route (a decision made on the voices
surface), so the two never disagree about what a decision means:

==========================  ==============================================================
kind                        decisions and their effect
==========================  ==============================================================
``voice.same_voice``, ``merge`` (both ``vs_``) → ``merge_clusters`` under ``voice.merge_refused`` safeguards; ``keep_distinct`` → ``put_notsame``; ``dismiss``
``voice.name_conflict``     ``bind_to`` P → ``bind_cluster(a, P, via=confirmed)``; ``dismiss``
``voice.bind_conflict``     ``bind_to`` P; ``keep_distinct`` (only when ``b`` is ``vs_``) →
                            ``put_notsame``; ``dismiss``. Never ``merge``.
``voice.voice_tag_conflict``  ``choose`` (``a`` or ``b``) → bind the hour speaker's cluster to
                            the chosen person and write ``HUMANDECISION#``;
                            ``keep_distinct`` → a person match exclusion; ``dismiss``
``name.variant``            ``merge`` (``survivorId``) → ``identity_merge.merge_entities``
                            with the variant names as aliases; ``keep_distinct`` → a match
                            exclusion (both directions); ``dismiss``
``evidence.conflict``       ``choose`` → ``HUMANDECISION#{scope}#{assignmentId}#{subject}``;
                            ``dismiss``
``face.same_face`` ``merge`` (both ``fc_``) → ``merge_clusters``;
                            ``keep_distinct`` → ``FACENOTSAME``; ``dismiss``
``face.bind_conflict``,     ``bind_to`` P → bind the cluster ``confirmed`` and enroll;
``face.name_conflict``      ``keep_distinct`` (only when ``b`` is ``fc_``); ``dismiss``
``face.match``              ``confirm`` (the candidate) or ``bind_to`` P → bind the face's
                            cluster ``confirmed``, enroll, write ``HUMANDECISION#``;
                            ``reject`` → ``FACENOTPERSON#``; ``dismiss``
``face.voice_bind``         ``confirm`` → the voice binding becomes ``confirmed`` and is
                            enrolled; ``reject`` → unbind and ``FACENOTPERSON#``; ``dismiss``
==========================  ==============================================================

A safeguard refusal raises :class:`ApplyRefused` (its ``code`` is the reason the Reviews
item shows); a registry write that kept losing races raises so the caller retries.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from domain.activity import ActivityContext

from shared_utilities.provenance import stamp_for_write

from . import face_cluster_provisioner, face_enrollment, identity_merge
from . import face_registry_ops as face_ops
from . import voice_registry_ops as ops
from .face_registry_repository import FaceRegistryRepository
from .identity_proposals_repository import IdentityProposalsRepository
from .identity_repository import IdentityRepository
from .repositories import EntityRepository
from .voice_registry_repository import VoiceRegistryRepository

logger = logging.getLogger(__name__)

#: How long a reviewer's keep-distinct between two persons lasts (the match-exclusion
#: route's default, ``routes/match_exclusions.DEFAULT_CONSTRAINT_TTL_DAYS``).
EXCLUSION_TTL_DAYS = 180

_VOICE_PAIR_KINDS = frozenset({"voice.same_voice", "voice.merge_refused"})
_VOICE_BIND_KINDS = frozenset({"voice.name_conflict", "voice.bind_conflict"})

#: The proposal status each decision closes the row with.
CLOSED_STATUS = {
    "merge": "merged",
    "keep_distinct": "kept_distinct",
    "dismiss": "dismissed",
    "bind_to": "bound",
    "choose": "chosen",
    "confirm": "confirmed",
    "reject": "rejected",
}


class ApplyRefused(Exception):  # noqa: N818 - a refusal, not a programming error
    """A decision the row shape or a safeguard refuses. ``code`` names the reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def user_activity(user_id: str, service: str = "identity-review-apply") -> ActivityContext:
    """An Activity context whose actor is the deciding user (step 3)."""
    if not user_id:
        return ActivityContext.system(service)
    now = datetime.now(UTC).isoformat()
    return ActivityContext(
        stamp=stamp_for_write(
            principal_type="user",
            principal_id=user_id,
            user_id=user_id,
            run_id=None,
            verified_writer_run=None,
            written_at=now,
        ),
        occurred_at=now,
    )


def _speaker_subject(speaker: str) -> str:
    """The ``S{n}`` subject of a speaker: ``S3`` stays, a live hour speaker ``H3`` and a
    bare ``3`` become ``S3`` (a live ``H3`` was stored as ``SH3`` before person-faces, which no reader matched)."""
    if speaker.startswith("S"):
        return speaker
    if speaker.startswith("H") and speaker[1:].isdigit():
        return f"S{speaker[1:]}"
    return f"S{speaker}"


def _is_cluster(value: str) -> bool:
    return value.startswith("vs_")


def _is_face_cluster(value: str) -> bool:
    return value.startswith("fc_") and value[3:].isdigit()


_FACE_BIND_KINDS = frozenset({"face.bind_conflict", "face.name_conflict"})


def allowed_decisions(kind: str, row: dict[str, Any]) -> list[str]:
    """The decisions a proposal row's shape allows (the Reviews rule, entities side)."""
    a, b = str(row.get("a") or ""), str(row.get("b") or "")
    if kind in _VOICE_PAIR_KINDS:
        return (
            ["merge", "keep_distinct", "dismiss"]
            if _is_cluster(a) and _is_cluster(b)
            else ["dismiss"]
        )
    if kind == "voice.name_conflict":
        return ["bind_to", "dismiss"]
    if kind == "voice.bind_conflict":
        return ["bind_to", "keep_distinct", "dismiss"] if _is_cluster(b) else ["bind_to", "dismiss"]
    if kind == "voice.voice_tag_conflict":
        return ["choose", "keep_distinct", "dismiss"]
    if kind == "name.variant":
        return ["merge", "keep_distinct", "dismiss"]
    if kind == "evidence.conflict":
        return ["choose", "dismiss"]
    if kind == "face.same_face":
        both = _is_face_cluster(a) and _is_face_cluster(b)
        return ["merge", "keep_distinct", "dismiss"] if both else ["dismiss"]
    if kind in _FACE_BIND_KINDS:
        return (
            ["bind_to", "keep_distinct", "dismiss"]
            if _is_face_cluster(b)
            else [
                "bind_to",
                "dismiss",
            ]
        )
    if kind == "face.match":
        return ["confirm", "bind_to", "reject", "dismiss"]
    if kind == "face.voice_bind":
        return ["confirm", "reject", "dismiss"]
    return ["dismiss"]


def _persons(kind: str, row: dict[str, Any]) -> list[str]:
    if kind == "evidence.conflict":
        return [str(s.get("entity_id")) for s in row.get("subjects") or [] if s.get("entity_id")]
    return [p for p in (str(row.get("a") or ""), str(row.get("b") or "")) if p]


def check_decision(kind: str, row: dict[str, Any], decision: dict[str, Any]) -> str:
    """Validate *decision* against the row; return the decision verb. ``ApplyRefused`` if not."""
    verb = str(decision.get("decision") or "")
    allowed = allowed_decisions(kind, row)
    if verb not in allowed:
        raise ApplyRefused(
            "DECISION_NOT_ALLOWED",
            f"a {kind} proposal of this shape cannot be decided as {verb!r} "
            f"(allowed: {', '.join(allowed)})",
        )
    persons = _persons(kind, row)
    if (
        verb == "merge"
        and kind == "name.variant"
        and str(decision.get("survivor_id") or "") not in persons
    ):
        raise ApplyRefused("SURVIVOR_NOT_LISTED", "survivorId must be one of the two persons")
    if verb == "bind_to" and not str(decision.get("target_entity_id") or "").strip():
        raise ApplyRefused("TARGET_REQUIRED", "bind_to needs targetEntityId")
    if verb == "choose" and str(decision.get("chosen_entity_id") or "") not in persons:
        raise ApplyRefused("CHOICE_NOT_LISTED", "chosenEntityId must be one of the listed persons")
    return verb


class ProposalApplier:
    """Loads, applies and closes identity proposals for one decision."""

    def __init__(
        self,
        *,
        voices: VoiceRegistryRepository | None = None,
        proposals: IdentityProposalsRepository | None = None,
        identity: IdentityRepository | None = None,
        entities: EntityRepository | None = None,
        faces: FaceRegistryRepository | None = None,
    ) -> None:
        self.voices = voices or VoiceRegistryRepository()
        self.faces = faces or FaceRegistryRepository()
        self.proposals = proposals or IdentityProposalsRepository()
        self.identity = identity or IdentityRepository()
        self.entities = entities or EntityRepository()

    # ------------------------------------------------------------------ rows

    def load(self, tenant_id: str, kind: str, proposal_id: str) -> dict[str, Any] | None:
        """The proposal row, or ``None`` when it is gone (purged, erased, never written)."""
        if "#" in proposal_id or not proposal_id:
            return None
        if kind.startswith("voice."):
            return self.voices.get_proposal(tenant_id, proposal_id)
        if kind.startswith("face."):
            return self.faces.get_proposal(tenant_id, proposal_id)
        if kind == "name.variant":
            return self.proposals.get_name_proposal(tenant_id, proposal_id)
        if kind == "evidence.conflict":
            return self.proposals.find_evidence_proposal(tenant_id, proposal_id)
        return None

    def close(
        self, tenant_id: str, kind: str, row: dict[str, Any], status: str, decided_by: str
    ) -> bool:
        """Close the row (its repository hook publishes ``IdentityProposalClosed``)."""
        if kind.startswith("voice."):
            return self.voices.decide_proposal(
                tenant_id, str(row["proposal_id"]), status=status, decided_by=decided_by
            )
        if kind.startswith("face."):
            return self.faces.decide_proposal(
                tenant_id, str(row["proposal_id"]), status=status, decided_by=decided_by
            )
        return self.proposals.decide(tenant_id, row, status=status, decided_by=decided_by)

    # ------------------------------------------------------------------ apply

    def apply(
        self,
        tenant_id: str,
        kind: str,
        row: dict[str, Any],
        decision: dict[str, Any],
        *,
        user_id: str,
        review_id: str = "",
    ) -> str:
        """Apply *decision* (snake_case keys) to *row*; return the closing status.

        Does not close the row: the caller closes it once the effect is committed.
        """
        verb = check_decision(kind, row, decision)
        activity = user_activity(user_id)
        a, b = str(row.get("a") or ""), str(row.get("b") or "")
        if verb == "dismiss":
            return CLOSED_STATUS[verb]
        if kind in _VOICE_PAIR_KINDS or (kind == "voice.bind_conflict" and verb == "keep_distinct"):
            if verb == "merge":
                self._voice_merge(tenant_id, a, b, activity)
            else:
                self.voices.put_notsame(
                    tenant_id, a, b, decided_by=user_id or "reviewer", reason="keep_distinct"
                )
            return CLOSED_STATUS[verb]
        if kind in _VOICE_BIND_KINDS:
            person = self._live_person(tenant_id, str(decision["target_entity_id"]))
            ops.bind_cluster(self.voices, tenant_id, a, person, via="confirmed", ctx=activity)
            return CLOSED_STATUS[verb]
        if kind == "voice.voice_tag_conflict":
            if verb == "choose":
                self._choose_hour_speaker(
                    tenant_id, row, str(decision["chosen_entity_id"]), user_id, review_id, activity
                )
            else:
                self._exclude_persons(tenant_id, a, b, user_id, review_id, activity)
            return CLOSED_STATUS[verb]
        if kind == "name.variant":
            if verb == "merge":
                self._merge_persons(
                    tenant_id, row, str(decision["survivor_id"]), user_id, review_id
                )
            else:
                self._exclude_persons(tenant_id, a, b, user_id, review_id, activity)
            return CLOSED_STATUS[verb]
        if kind == "evidence.conflict":
            self.proposals.put_human_decision(
                tenant_id,
                scope=str(row.get("scope") or ""),
                assignment_id=str(row.get("assignment_id") or ""),
                subject=str(row.get("subject") or ""),
                person_id=self._live_person(tenant_id, str(decision["chosen_entity_id"])),
                decided_by=user_id,
                review_id=review_id,
            )
            return CLOSED_STATUS[verb]
        if kind.startswith("face."):
            self._apply_face(tenant_id, kind, row, verb, decision, user_id, review_id, activity)
            return CLOSED_STATUS[verb]
        raise ApplyRefused("KIND_NOT_APPLICABLE", f"{kind} decisions are not applied yet")

    # ------------------------------------------------------------------ face kinds

    def _apply_face(  # noqa: PLR0913
        self,
        tenant_id: str,
        kind: str,
        row: dict[str, Any],
        verb: str,
        decision: dict[str, Any],
        user_id: str,
        review_id: str,
        activity: ActivityContext,
    ) -> None:
        """Apply a ``face.*`` decision through the registry (person-faces)."""
        a, b = str(row.get("a") or ""), str(row.get("b") or "")
        collection = face_cluster_provisioner.active_collection(tenant_id)
        evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        if kind == "face.same_face":
            if verb == "merge":
                try:
                    face_ops.merge_clusters(self.faces, tenant_id, a, b, collection, ctx=activity)
                except face_ops.FaceMergeRefused as exc:
                    raise ApplyRefused(exc.code, str(exc)) from exc
            else:
                self.faces.put_notsame(
                    tenant_id, a, b, decided_by=user_id or "reviewer", reason="keep_distinct"
                )
            return
        if kind in _FACE_BIND_KINDS:
            if verb == "keep_distinct":
                self.faces.put_notsame(
                    tenant_id, a, b, decided_by=user_id or "reviewer", reason="keep_distinct"
                )
                return
            person = self._live_person(tenant_id, str(decision["target_entity_id"]))
            self._confirm_face(tenant_id, a, person, evidence, user_id, review_id, activity)
            return
        if kind == "face.match":
            if verb == "reject":
                if _is_face_cluster(a):
                    self.faces.put_not_person(tenant_id, a, b, decided_by=user_id or "reviewer")
                return
            chosen = b if verb == "confirm" else str(decision["target_entity_id"])
            person = self._live_person(tenant_id, chosen)
            if _is_face_cluster(a):
                self._confirm_face(tenant_id, a, person, evidence, user_id, review_id, activity)
            scope = str((evidence or {}).get("scope") or "")
            assignment = str((evidence or {}).get("assignmentId") or "")
            face = str((evidence or {}).get("f") or "")
            if scope and assignment and face:
                self.proposals.put_human_decision(
                    tenant_id,
                    scope=scope,
                    assignment_id=assignment,
                    subject=face,
                    person_id=person,
                    decided_by=user_id,
                    review_id=review_id,
                )
            return
        if kind == "face.voice_bind":
            if verb == "confirm":
                person = self._live_person(tenant_id, b)
                self._confirm_face(tenant_id, a, person, evidence, user_id, review_id, activity)
                return
            cluster = self.faces.get_cluster(tenant_id, a) or {}
            if str(cluster.get("person_id") or "") == b:
                face_ops.bind_cluster(self.faces, tenant_id, a, None, via="confirmed", ctx=activity)
            self.faces.put_not_person(tenant_id, a, b, decided_by=user_id or "reviewer")

    def _confirm_face(
        self,
        tenant_id: str,
        cluster_id: str,
        person: str,
        evidence: dict[str, Any],
        user_id: str,
        review_id: str,
        activity: ActivityContext,
    ) -> None:
        """Bind a face cluster ``confirmed`` and enroll its crops (once per person)."""
        live, cluster = self.faces.resolve_chain(tenant_id, cluster_id)
        if cluster is None or str(cluster.get("status")) not in face_ops.LIVE_STATUSES:
            raise ApplyRefused("FACE_NOT_FOUND", f"face cluster {cluster_id} no longer exists")
        face_ops.bind_cluster(self.faces, tenant_id, live, person, via="confirmed", ctx=activity)
        face_enrollment.enroll_bound_cluster(
            tenant_id,
            live,
            person,
            source="review",
            scope_asset_id=str((evidence or {}).get("scope") or ""),
            face=str((evidence or {}).get("f") or ""),
            authorized_by={"review_id": review_id or f"direct:{user_id or 'reviewer'}"},
            attached_by={"principal": user_id or "reviewer", "principal_type": "user"},
            ctx=activity,
            repo=self.faces,
        )

    # ------------------------------------------------------------------ effects

    def _live_person(self, tenant_id: str, entity_id: str) -> str:
        item = self.entities.get(tenant_id, entity_id, with_metadata=False)
        if item is None or str(item.get("status") or "") in {"deleted", "purging"}:
            raise ApplyRefused("PERSON_NOT_FOUND", f"person {entity_id} does not exist")
        if str(item.get("lifecycle_state") or "") == "merged":
            raise ApplyRefused(
                "PERSON_MERGED",
                f"person {entity_id} is merged into {item.get('merged_into')}; decide again",
            )
        return entity_id

    def _voice_merge(self, tenant_id: str, a: str, b: str, activity: ActivityContext) -> None:
        try:
            ops.merge_clusters(self.voices, tenant_id, a, b, ctx=activity)
        except ops.VoiceMergeRefused as exc:
            raise ApplyRefused(exc.code, str(exc)) from exc

    def _choose_hour_speaker(
        self,
        tenant_id: str,
        row: dict[str, Any],
        chosen: str,
        user_id: str,
        review_id: str,
        activity: ActivityContext,
    ) -> None:
        evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        hour = str((evidence or {}).get("hour") or "")
        assignment = str((evidence or {}).get("assignmentId") or "")
        speaker = str((evidence or {}).get("h") or "")
        if not (hour and assignment and speaker):
            raise ApplyRefused("EVIDENCE_INCOMPLETE", "the proposal names no hour speaker")
        person = self._live_person(tenant_id, chosen)
        hour_row = self.voices.get_hour_row(tenant_id, hour, assignment, speaker) or {}
        if hour_row.get("cluster_id") and hour_row.get("status") != "deleted":
            cluster_id, cluster = self.voices.resolve_chain(tenant_id, str(hour_row["cluster_id"]))
            if cluster is not None:
                ops.bind_cluster(
                    self.voices, tenant_id, cluster_id, person, via="confirmed", ctx=activity
                )
        # The decision point reads this for the subject under this assignment;
        # written even when the hour speaker no longer has a cluster.
        self.proposals.put_human_decision(
            tenant_id,
            scope=hour,
            assignment_id=assignment,
            subject=_speaker_subject(speaker),
            person_id=person,
            decided_by=user_id,
            review_id=review_id,
        )

    def _exclude_persons(
        self,
        tenant_id: str,
        a: str,
        b: str,
        user_id: str,
        review_id: str,
        activity: ActivityContext,
    ) -> None:
        self._live_person(tenant_id, a)
        self._live_person(tenant_id, b)
        self.identity.put_match_exclusion(
            tenant_id,
            entity_a=a,
            entity_b=b,
            scope="tenant",
            expires_at=(datetime.now(UTC) + timedelta(days=EXCLUSION_TTL_DAYS)).isoformat(),
            decided_by={"kind": "review", "reference": review_id, "actor": user_id},
            review_id=review_id or None,
            ctx=activity,
        )

    def _merge_persons(
        self, tenant_id: str, row: dict[str, Any], survivor: str, user_id: str, review_id: str
    ) -> None:
        a, b = str(row.get("a") or ""), str(row.get("b") or "")
        loser = b if survivor == a else a
        side = "b" if loser == b else "a"
        names = [
            str(row.get(f"{side}_name") or ""),
            *[str(x) for x in row.get(f"{side}_aliases") or []],
        ]
        actor = identity_merge.MergeActor(
            tenant_id=tenant_id, user_id=user_id, principal_type="user", principal_id=user_id
        )
        try:
            identity_merge.merge_entities(
                actor,
                loser,
                survivor,
                authorization=identity_merge.MergeAuthorization(review_id=review_id or None),
                activity=user_activity(user_id),
                extra_aliases=[n for n in names if n],
                entities=self.entities,
                identity=self.identity,
            )
        except Exception as exc:
            code = getattr(exc, "error_code", "") or type(exc).__name__
            status = getattr(exc, "status_code", 0)
            if status and int(status) < 500 and not getattr(exc, "retryable", False):
                # A refusal (merged elsewhere, purging, face index mismatch): the reviewer
                # sees it on the retry item rather than an endless retry.
                raise ApplyRefused(str(code), str(exc)) from exc
            raise
