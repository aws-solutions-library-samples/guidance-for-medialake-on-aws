"""``speaker-identify`` — bind identities to diarized speakers.

Voice binding is **evidence-based, never biometric**. No voiceprint is computed, stored or
compared — that is a stated non-goal — so there is no collection here, no vector, and no
similarity. What there is instead is a name lifted from the transcript ("Hi, I'm Sarah
Chen") and a deliberately conservative set of rules about when such a claim may name a
person. Those rules live in ``node_middleware.voices`` and are shared, not restated here.

**Why this consumes an existing lane rather than producing one.** ``audio.speaker-turns``
is written today by ``ext-diarization-ver2``, the platform's one remaining external
dependency, which this design deliberately does not retire. Voice binding therefore
*consumes* a lane whoever wrote it: when diarization goes native the lane's producer
changes and no identity code does. That is the whole point of binding to the lane rather
than to a provider's output.

**Extraction is a prompt on the existing Models Service text path**, not a new model and
not a new node type. The extractor's ref and version ride on every evidence block, so
a prompt change is visible in provenance and a name can be re-judged when the prompt
improves.

**Resolution matches by NAME, not by vector**, which is the substantive difference from the
face path. With no biometric there is nothing to search a collection with, so an accepted
name is looked up among the tenant's existing identities and reused if found — otherwise a
new one is minted. Reuse is what stops one person becoming one identity per programme.

The output is an ``identity-overlay`` artifact in exactly the shape the face path emits, so
``appearance-identify`` writes the speaker-turn lane with no second implementation of the
join or of the provenance-rank rule.

"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import (  # noqa: E402
    ArtifactReference,
    read_artifact,
    write_artifact,
)
from node_middleware.faces import (  # noqa: E402
    REVIEW_MODE_REQUIRED,
    ROUTE_ACCEPT,
    ROUTE_EVIDENCE,
    config_number,
    mint_key,
)
from node_middleware.voices import (  # noqa: E402
    NAME_SOURCE_TRANSCRIPT,
    TRANSCRIPT_NAME_MIN_CONFIDENCE,
    evidence_problems,
    route_transcript_name,
    summarize_speakers,
    transcript_excerpt_limit,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_SPEAKERS_IDENTIFIED = "SPEAKER_IDENTIFY_COMPLETE"

#: The verification ceiling a transcript-derived name may claim. Machine-derived like a
#: celebrity vote, and for the same reason: nobody looked at it. ``human_confirmed`` is
#: unreachable from here and the transition route enforces that independently.
VERIFICATION_MACHINE_NAMED = "machine_named"

#: The authorizing policy reference on every unattended write. A stable identifier rather
#: than free text: it is what an auditor filters on to find every identity a machine named
#: from a transcript, which is a materially weaker claim than a face match and worth being
#: able to isolate.
POLICY_REF = "voices/transcript-inference@v1"

#: What a minted voice identity is. The same kind the face path mints for a recurring
#: unnamed cluster — a real person the run could not name — except here the run usually CAN
#: name them, so this is the fallback rather than the normal case.
IDENTITY_KIND_HUMAN = "human_person"

ENV_UNATTENDED_IDENTITIES = "FACES_UNATTENDED_IDENTITIES"


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Extract speaker names, route them, and resolve the accepted ones.

    Returns:
        NodeOutput with ``candidates`` and ``resolutions`` artifact references,
        ``speaker_count``, ``accepted_count``, ``review_count``, ``evidence_count`` and
        ``minted_count``.

    Raises:
        ValueError: the speaker-turn rows could not be resolved, or the asset id is absent.
        RuntimeError: a governed route refused a write, or the deployment does not permit
            unattended identities while the mode asks for them.
    """
    log = ctx.logger or logger
    config = ctx.config or {}
    data = inputs.data or {}

    asset_id = _asset_id(config, data)
    review_mode = str(config.get("reviewMode") or REVIEW_MODE_REQUIRED)
    floor = config_number(
        config, "transcriptNameMinConfidence", TRANSCRIPT_NAME_MIN_CONFIDENCE
    )

    turns = _speaker_turns(ctx, config, data)
    speakers = summarize_speakers(turns)
    evidence_by_label = _evidence_by_label(config, data)

    candidates: list[dict[str, Any]] = []
    accepted: list[dict[str, Any]] = []
    counts = {"accept": 0, "review": 0, "evidence": 0}

    for speaker in speakers:
        evidence = evidence_by_label.get(speaker.speaker_label)
        route = ROUTE_EVIDENCE
        problems: list[str] = []
        if evidence is not None:
            problems = evidence_problems(evidence, speaker_label=speaker.speaker_label)
            route = route_transcript_name(
                evidence,
                speaker_label=speaker.speaker_label,
                review_mode=review_mode,
                turn_count=speaker.turn_count,
                review_floor=floor,
            )
        counts[route] = counts.get(route, 0) + 1

        candidate = {
            "run_id": ctx.node_run_id,
            "asset_id": asset_id,
            "speaker_label": speaker.speaker_label,
            "turn_count": speaker.turn_count,
            "total_duration_ms": speaker.total_duration_ms,
            "first_start_ms": speaker.first_start_ms,
            "last_end_ms": speaker.last_end_ms,
            "recurring": speaker.recurring,
            "route": route,
            # Retained whatever the route: below the floor, defective, or cross-speaker,
            # the block is still the evidence a reviewer or an audit reads (the retention rule,
            # applied to the audio modality).
            "transcript_evidence": _trimmed(evidence),
            "evidence_problems": problems,
        }
        candidates.append(candidate)
        if route == ROUTE_ACCEPT:
            accepted.append(candidate)

    resolutions: list[dict[str, Any]] = []
    minted = 0
    if accepted:
        _require_unattended_permitted(review_mode)
        entities_url = _entities_url()
        for candidate in accepted:
            outcome = _resolve_speaker(
                ctx,
                candidate,
                asset_id=asset_id,
                entities_url=entities_url,
                log=log,
            )
            resolutions.append(outcome)
            minted += int(outcome["action"] == "minted")

    candidates_ref = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="candidate",
        items=candidates,
        producer={"node_id": ctx.node_id, "version": ctx.version, "asset_id": asset_id},
        attempt="voice",
    )
    resolutions_ref = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="identity-overlay",
        items=resolutions,
        producer={"node_id": ctx.node_id, "version": ctx.version, "asset_id": asset_id},
        attempt="voice",
    )

    log.info(
        JOURNAL_SPEAKERS_IDENTIFIED,
        extra={
            "journal_event": JOURNAL_SPEAKERS_IDENTIFIED,
            "asset_id": asset_id,
            "speaker_count": len(speakers),
            "accepted_count": counts.get(ROUTE_ACCEPT, 0),
            "review_count": counts.get("review", 0),
            "evidence_count": counts.get(ROUTE_EVIDENCE, 0),
            "minted_count": minted,
            "review_mode": review_mode,
            "candidates_artifact": candidates_ref.uri,
            "resolutions_artifact": resolutions_ref.uri,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "candidates": candidates_ref.to_payload()["artifact"],
            "resolutions": resolutions_ref.to_payload()["artifact"],
            "segments_namespace": "audio.speaker-turns",
            "speaker_count": len(speakers),
            "accepted_count": counts.get(ROUTE_ACCEPT, 0),
            "review_count": counts.get("review", 0),
            "evidence_count": counts.get(ROUTE_EVIDENCE, 0),
            "minted_count": minted,
            "review_mode": review_mode,
        }
    )


# ---------------------------------------------------------------------------
# Resolution — match by NAME, then mint
# ---------------------------------------------------------------------------


def _resolve_speaker(
    ctx: NodeContext,
    candidate: dict[str, Any],
    *,
    asset_id: str,
    entities_url: str,
    log: Any,
) -> dict[str, Any]:
    """Reuse an existing identity of that name, else mint one; then classify.

    **Matched by name because there is nothing else to match on.** The face path searches a
    collection of vectors; a voice binding has no vector by design, so the only available
    join is the name the transcript gave up. That is weaker, and it is why the ceiling here
    is ``machine_named`` and why the policy ref is distinct from the face one — an auditor
    can isolate every identity named this way.

    Reuse is not an optimisation: without it the same anchor becomes a new identity in every
    programme they present, which is exactly the duplication a canonical id exists to stop.
    """
    evidence = candidate["transcript_evidence"] or {}
    name = str(evidence.get("inferred_name") or "").strip()
    existing = _find_by_name(ctx, name, entities_url=entities_url)

    if existing:
        entity_id = existing
        action = "linked"
    else:
        entity_id = _mint(
            ctx,
            candidate,
            name=name,
            asset_id=asset_id,
            entities_url=entities_url,
            log=log,
        )
        action = "minted"
        _promote(ctx, entity_id, entities_url=entities_url)

    _verify(ctx, entity_id, entities_url=entities_url)

    log.info(
        "speaker-identify: bound a voice to an identity",
        extra={
            "speaker_label": candidate["speaker_label"],
            "entity_id": entity_id,
            "action": action,
            "pattern": evidence.get("pattern"),
            "confidence": evidence.get("confidence"),
            "policy_ref": POLICY_REF,
        },
    )

    return {
        # `cluster_id` is the join key the overlay contract uses, whatever the modality
        # names it. Carrying the speaker label under that key is what lets one join node
        # serve both lanes instead of two implementations of the same fold.
        "cluster_id": candidate["speaker_label"],
        "speaker_label": candidate["speaker_label"],
        "person_id": entity_id,
        "action": action,
        "name_source": NAME_SOURCE_TRANSCRIPT,
        "verification_state": VERIFICATION_MACHINE_NAMED,
        "policy_ref": POLICY_REF,
        "run_id": ctx.node_run_id,
        "transcript_evidence": evidence,
    }


def _find_by_name(ctx: NodeContext, name: str, *, entities_url: str) -> str:
    """An active identity already called this, or "".

    A read failure returns "" rather than raising, and that is a deliberate trade: it means
    a search outage mints a duplicate instead of failing the run. The duplicate is
    recoverable through the merge route; a failed run in the middle of naming speakers is
    not, and the alternative bias — refusing to mint — loses the binding entirely.
    """
    if not name:
        return ""
    try:
        response = ctx.http.get(
            f"{entities_url}/v1/entities",
            params={"search": name, "entityTypeId": "person", "pageSize": 5},
        )
    except Exception:  # noqa: BLE001 - see docstring
        return ""
    if getattr(response, "status_code", 500) >= 300:
        return ""
    payload = _unwrap(response)
    for item in payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        # Exact, case-insensitive. A fuzzy match here would bind "Sarah Chen" to
        # "Sarah Chen-Williams", which is a different person with a similar name — the
        # error a name-only join is most prone to and the one worth refusing.
        if str(item.get("name") or "").strip().casefold() == name.casefold():
            return str(item.get("entityId") or item.get("entity_id") or "")
    return ""


def _mint(
    ctx: NodeContext,
    candidate: dict[str, Any],
    *,
    name: str,
    asset_id: str,
    entities_url: str,
    log: Any,
) -> str:
    """``POST /entities`` keyed on (tenant, asset, run, speaker label).

    Stable across retries because the speaker label is stable within a run, so a retried
    invocation converges on the same person rather than minting a second one.
    """
    key = mint_key(ctx.tenant_id, asset_id, ctx.node_run_id, candidate["speaker_label"])
    evidence = candidate["transcript_evidence"] or {}
    body = {
        "entityTypeId": "person",
        "name": name,
        "identityKind": IDENTITY_KIND_HUMAN,
        "mintKey": key,
        "metadata": {
            "source": "speaker-identify",
            "assetId": asset_id,
            "runId": ctx.node_run_id,
            "speakerLabel": candidate["speaker_label"],
            "turnCount": candidate["turn_count"],
            "speakingTimeMs": candidate["total_duration_ms"],
            # The utterance that produced the name, on the entity itself. A name whose
            # evidence lives only in an expiring run artifact cannot be re-judged later.
            "transcriptPattern": evidence.get("pattern", ""),
            "transcriptExcerpt": evidence.get("excerpt", ""),
        },
    }
    payload = _ok(
        ctx.http.post(f"{entities_url}/v1/entities", json=body), "mint an identity"
    )
    entity_id = str(payload.get("entityId") or payload.get("entity_id") or "")
    if not entity_id:
        raise RuntimeError(
            f"POST /entities returned no entity id for mintKey {key!r}; the classify step "
            "has nothing to act on"
        )
    log.info(
        "speaker-identify: minted an identity from a transcript name",
        # `entity_name`, not `name` — `name` is a reserved LogRecord attribute and
        # `logging` raises rather than dropping it, which would fail this node
        # AFTER its mint succeeded.
        extra={"entity_id": entity_id, "entity_name": name, "mint_key": key},
    )
    return entity_id


def _promote(ctx: NodeContext, entity_id: str, *, entities_url: str) -> None:
    _ok(
        ctx.http.post(
            f"{entities_url}/v1/entities/{entity_id}/promote",
            json={
                "identityKind": IDENTITY_KIND_HUMAN,
                "authorization": {"policyRef": POLICY_REF, "runId": ctx.node_run_id},
            },
        ),
        "promote an identity",
    )


def _verify(ctx: NodeContext, entity_id: str, *, entities_url: str) -> None:
    _ok(
        ctx.http.post(
            f"{entities_url}/v1/entities/{entity_id}/verify",
            json={
                "verificationState": VERIFICATION_MACHINE_NAMED,
                "authorization": {"policyRef": POLICY_REF, "runId": ctx.node_run_id},
            },
        ),
        "verify an identity",
    )


# ---------------------------------------------------------------------------
# Input resolution
# ---------------------------------------------------------------------------


def _speaker_turns(
    ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]
) -> list[dict[str, Any]]:
    """The diarized turns, from an artifact or inline.

    An artifact for the bulk case and an inline list for a short interview, mirroring
    ``update-asset-metadata``'s exactly-one-of. An EMPTY turn set is not an error: an asset
    with no speech legitimately has no speakers, and the right outcome is an empty candidate
    artifact rather than a failed run.

    ``data["segments"]`` is accepted as an inline source because that is what
    ``transcribe-audio`` calls its cues, and a DIARIZED cue list is exactly a turn set —
    each cue carries the provider's ``speaker`` tag and an OTIO range, which is everything
    ``summarize_speakers`` folds on. Accepting it is what lets a native voice pipeline run
    transcription straight into this node with no adapter in between; the alternative was a
    node whose only job was renaming a key.
    """
    reference = config.get("speakerTurnsArtifact") or data.get("speaker_turns")
    if reference:
        return list(read_artifact(ctx.s3.client, _resolve_reference(reference)))
    # Presence, not truthiness: an EMPTY list is a legitimate answer ("no speech in this
    # asset") and `or` would let it fall through to the refusal below, turning a silent
    # documentary into a failed run.
    for source in (config.get("speakerTurns"), data.get("turns"), data.get("segments")):
        if isinstance(source, list):
            return [turn for turn in source if isinstance(turn, dict)]
    raise ValueError(
        "speaker-identify: no speaker turns. Provide 'speakerTurnsArtifact' (or wire an "
        "upstream 'speaker_turns' output), or 'speakerTurns' inline for a short asset. A "
        "diarized transcript works too — 'transcribe-audio' emits its cues as 'segments' "
        "and each carries the speaker tag this node groups by. The turns otherwise come "
        "from the audio.speaker-turns lane, whoever wrote it."
    )


def _evidence_by_label(
    config: dict[str, Any], data: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Extracted name evidence, keyed by the speaker label it belongs to.

    The extraction itself is a prompt on the existing Models Service text path over the
    ``audio.transcript`` lane — this node consumes its output rather than owning the
    prompt, so a prompt change is a configuration change and not a node release.

    A block naming a label with no turns is DROPPED rather than kept: it would be evidence
    about a speaker the diarizer never produced, which is a contradiction rather than a
    weak claim.
    """
    raw = config.get("transcriptEvidence") or data.get("transcript_evidence") or []
    if isinstance(raw, dict):
        raw = [raw]
    by_label: dict[str, dict[str, Any]] = {}
    for block in raw:
        if not isinstance(block, dict):
            continue
        label = str(
            block.get("speaker_label") or block.get("speakerLabel") or ""
        ).strip()
        if not label:
            continue
        # First block per label wins: the extractor emits its best per speaker, and
        # silently preferring a later one would make the choice depend on list order.
        by_label.setdefault(label, _normalize(block))
    return by_label


def _normalize(block: dict[str, Any]) -> dict[str, Any]:
    """camelCase → the snake_case shape the design specifies, so either wire form works."""
    normalized = dict(block)
    for camel, snake in (
        ("inferredName", "inferred_name"),
        ("speakerLabel", "speaker_label"),
        ("excerptTimeMs", "excerpt_time_ms"),
    ):
        if camel in normalized and snake not in normalized:
            normalized[snake] = normalized.pop(camel)
    return normalized


def _trimmed(evidence: dict[str, Any] | None) -> dict[str, Any] | None:
    """The evidence with its excerpt bounded, so a long utterance is stored rather than
    rejected at the write."""
    if not evidence:
        return None
    limit = transcript_excerpt_limit()
    excerpt = str(evidence.get("excerpt") or "")
    if len(excerpt) <= limit:
        return evidence
    return {**evidence, "excerpt": excerpt[:limit]}


def _require_unattended_permitted(review_mode: str) -> None:
    """The same unattended-permission gate the face path enforces, for the same reason.

    Naming a person without a human is naming a person without a human, whichever modality
    produced the claim — and a transcript name is the weaker of the two, so exempting it
    would be exactly backwards.
    """
    if review_mode == REVIEW_MODE_REQUIRED:
        raise RuntimeError(
            "speaker-identify accepted a transcript name while review_mode is 'required', "
            "which should be unreachable: under that mode every name routes to review. "
            "Failing rather than resolving, because the alternative writes an identity the "
            "policy said a person must confirm."
        )
    if os.environ.get(ENV_UNATTENDED_IDENTITIES, "").strip().lower() != "true":
        raise RuntimeError(
            "this deployment does not permit unattended identities "
            "(faces.unattended_identities is off), so speaker-identify cannot mint or "
            "name. The transition routes refuse a policyRef independently — this is the "
            "same gate, enforced earlier and with a clearer message."
        )


def _asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    asset_id = config.get("assetId") or data.get("asset_id")
    if not asset_id:
        raise ValueError(
            "speaker-identify: missing asset_id — provide 'assetId' in config or wire an "
            "upstream output that carries it"
        )
    return str(asset_id)


def _entities_url() -> str:
    url = os.environ.get("ENTITIES_SERVICE_URL") or os.environ.get("ASSET_SERVICE_URL")
    if not url:
        raise RuntimeError(
            "ENTITIES_SERVICE_URL is required: every durable thing this node creates is "
            "created by calling the route that owns it, because a pipeline node cannot "
            "write a row"
        )
    return url


def _resolve_reference(value: Any) -> ArtifactReference:
    if isinstance(value, ArtifactReference):
        return value
    if isinstance(value, dict):
        return ArtifactReference.from_payload(value)
    if isinstance(value, str) and value.strip():
        return ArtifactReference(uri=value.strip())
    raise ValueError(
        "an artifact reference is required (the {uri, sha256, ...} block or a manifest "
        f"s3:// URI); got {type(value).__name__}"
    )


def _unwrap(response: Any) -> dict[str, Any]:
    try:
        payload = response.json() or {}
    except Exception:  # noqa: BLE001
        return {}
    return payload.get("data") or payload


def _ok(response: Any, action: str) -> dict[str, Any]:
    """Unwrap a governed-route response, raising on any non-2xx.

    Raising rather than absorbing: these are the writes that create and name a person, and a
    silently failed one leaves the lane referring to an identity that does not exist.
    """
    status = getattr(response, "status_code", 500)
    if status >= 300:
        body = ""
        try:
            body = str(response.json())
        except Exception:  # noqa: BLE001 - the status is the actionable part
            body = "<unreadable body>"
        raise RuntimeError(f"could not {action} (HTTP {status}): {body}")
    return _unwrap(response)
