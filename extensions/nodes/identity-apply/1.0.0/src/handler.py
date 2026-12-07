"""``identity-apply`` — turn a reviewer's decision into identity state.

The Review Service records *what was decided*; this node makes it *true*. That split is
deliberate and it is a security property: naming, minting and merging happen through the
governed Entity Service routes under the **pipeline's** identity, so the Review Service
holds one narrow capability (recording a keep-distinct suppression) and a compromised
review surface cannot rename people.

**Nothing here re-derives the decision.** The typed ``IdentityDecision`` arrives on the
Step Functions callback and is the sole input. A payload this node cannot parse fails the
run loudly rather than being guessed at — decision and effect are never allowed to drift,
which is the whole reason the callback is typed.

**Four kinds, three of which do work here:**

* ``name`` — link to an existing identity, or mint a new one and name it. The reviewer's
  ``verificationState`` ceiling is ``human_confirmed``: a person looked at the face, which
  is precisely what an unattended run can never claim.
* ``merge_into`` — call the merge transition. A naming review may conclude "this is
  actually that existing person", so this is not merge-review-only.
* ``reject_not_person`` — records nothing about an identity. The suppression, where there
  is one, was already written by the Review Service: it must survive a pipeline that
  is no longer listening, and this node only runs when one is.
* ``defer`` — cannot reach here. A deferral is non-terminal and sends no callback, so the
  execution stays suspended. Arriving with one means the contract changed underneath us and
  is refused rather than treated as a rejection.

**The output is an identity overlay, exactly like ``face-resolve``'s.** That is what lets
the same ``update-asset-metadata`` step write the appearances lane whether the identity was
named by a person or by a policy — one lane writer, two upstream paths, no second
implementation of the segment protocol.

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
from node_middleware.faces import mint_key  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_DECISION_APPLIED = "IDENTITY_APPLY_DECISION_APPLIED"

#: What a reviewer's decision may claim. Unreachable from an unattended run, which tops
#: out at ``machine_named`` — a person looked at this face.
VERIFICATION_HUMAN_CONFIRMED = "human_confirmed"

#: The lane's ``nameSource`` value for a reviewed binding. It is the LANE vocabulary
#: (``celebrity_vote | collection_match | transcript_inference | human |
#: machine_recurrence | none``), not a vocabulary of this node's own, because the overlay
#: exists to feed the lane and the lane's enum is closed — a value of our own invention
#: would be rejected by the segment write with nothing here to explain why.
NAME_SOURCE_HUMAN = "human"

#: Default identity kind for a newly named person, when the decision does not say. The
#: reviewer's form does say; this is the floor for a caller that omits it.
DEFAULT_IDENTITY_KIND = "human_person"

ENV_ENROLLMENT_ENABLED = "FACES_ENROLLMENT_ENABLED"


def _is_true(value: Any) -> bool:
    """Whether a config value means true, tolerating the string a template may substitute.

    A variable resolved from another node's output arrives as a real boolean, but the same
    field written by hand — or round-tripped through a template substitution — arrives as
    ``"true"``. Treating only ``bool`` as authoritative would make a hand-wired pipeline
    behave differently from a generated one. Follows `conditional-branch`'s convention,
    except that an unrecognised value is FALSE rather than an error: this flag only ever
    selects a fast path, and the paths it does not select still validate their own inputs.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


def _apply_from_manifest(
    ctx: NodeContext, config: dict[str, Any], manifest_uri: str, *, log: Any
) -> NodeOutput:
    """Apply every decision a fanned-out review produced, into ONE overlay artifact.

    Each chunk output is a node output document whose ``data`` is the review's task-token
    CALLBACK payload — `identity-review`'s own return value carries only the review id, so
    the decision only exists on the callback, which Step Functions makes the step's result.

    A chunk with no decision is SKIPPED rather than fatal: a reviewer may defer, and
    `ReviewOutcome.deferred` is a real non-terminal outcome. Failing the run because
    one of forty candidates was deferred would throw away thirty-nine good decisions. A
    chunk whose decision cannot be APPLIED still raises, because that is a contract error
    rather than a human choice.
    """
    manifest = ctx.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks") if isinstance(manifest, dict) else None
    if not isinstance(chunks, list) or not chunks:
        raise ValueError(
            f"map manifest {manifest_uri} lists no chunks; the review fan-out produced "
            "nothing, which is a broken wire rather than an asset in which nobody was "
            "reviewed"
        )

    entities_url = _entities_url()
    rows: list[dict[str, Any]] = []
    applied = 0
    skipped = 0
    asset_id = str(config.get("assetId") or "").strip()

    for chunk in sorted(chunks, key=lambda entry: int(entry.get("index") or 0)):
        output_uri = str(chunk.get("output_uri") or "")
        if not output_uri:
            raise ValueError(
                f"map manifest {manifest_uri} chunk {chunk.get('index')} names no output "
                "document; that reviewer's decision would be silently dropped"
            )
        document = ctx.s3.get_json(output_uri)
        payload = document.get("data") if isinstance(document, dict) else None
        if not isinstance(payload, dict):
            raise ValueError(
                f"map chunk output {output_uri} carries no 'data' envelope; a node output "
                "document is always {data, source_instance_id, ...}"
            )
        payload = _chunk_payload(payload)

        try:
            # Empty config on purpose: a config-level `identityDecision` would be the SAME
            # decision for every chunk, so consulting it here would apply one reviewer's
            # answer to every candidate.
            decision = _decision({}, payload)
        except ValueError:
            # Deferred, or a review that closed without a decision.
            skipped += 1
            log.info(
                "identity-apply: chunk carried no decision, skipping",
                extra={"chunk_index": chunk.get("index"), "output_uri": output_uri},
            )
            continue

        kind = str(decision.get("kind") or "")
        _assert_applicable(kind)
        cluster_id = _cluster_id({}, payload, decision)
        chunk_asset = _asset_id({}, payload) if not asset_id else asset_id
        asset_id = asset_id or chunk_asset
        review_id = _review_id({}, payload)

        outcome = _apply(
            ctx,
            kind=kind,
            decision=decision,
            cluster_id=cluster_id,
            asset_id=chunk_asset,
            entities_url=entities_url,
            review_id=review_id,
            config=config,
            log=log,
        )
        if outcome:
            rows.append(outcome)
        applied += 1

    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="identity-overlay",
        items=rows,
        producer={
            "node_id": ctx.node_id,
            "version": ctx.version,
            "asset_id": asset_id,
            "review_count": applied,
            "skipped_count": skipped,
            "map_manifest_uri": manifest_uri,
        },
        # No `attempt` discriminator: this is ONE invocation folding every decision, so
        # there is no concurrent writer of this stage to collide with. The per-cluster
        # attempt below exists for the opposite case, where each decision is its own
        # invocation.
    )

    log.info(
        JOURNAL_DECISION_APPLIED,
        extra={
            "journal_event": JOURNAL_DECISION_APPLIED,
            "review_count": applied,
            "skipped_count": skipped,
            "overlay_row_count": len(rows),
            "asset_id": asset_id,
            "resolutions_artifact": reference.uri,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return NodeOutput(
        data={
            # `.to_payload()["artifact"]` — the {uri, sha256, schema_version, ...} block,
            # never the ArtifactReference OBJECT. A node output is serialized to JSON, and
            # the object has no serializer, so emitting it here produced the literal string
            # `"ArtifactReference(uri='s3://...', schema_version=1, ...)"`. That string is
            # non-empty, so `appearance-identify`'s reference resolver accepted it as a URI
            # and only failed one call later with `Not an s3:// URI` naming a repr. The
            # single-decision path below already did this correctly; this path did not.
            "resolutions": reference.to_payload()["artifact"],
            "asset_id": asset_id,
            # Plural counts rather than a single action/person_id: with N decisions there is
            # no one action to report, and reporting the last one would read as the whole.
            "review_count": applied,
            "skipped_count": skipped,
            "overlay_row_count": len(rows),
        }
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Apply one reviewed identity decision.

    Returns:
        NodeOutput with ``resolutions`` (an identity-overlay artifact reference in the same
        shape ``face-resolve`` emits), ``action``, ``cluster_id``, ``person_id`` and
        ``attached``.

    Raises:
        ValueError: the callback carried no parseable decision, or a decision kind that
            cannot be applied.
        RuntimeError: a governed route refused a write.
    """
    log = ctx.logger or logger
    config = ctx.config or {}

    # FAN-OUT MODE. When a `map-items` manifest is supplied, the reviews were fanned out —
    # one blocking iteration per candidate — and this invocation applies every decision they
    # returned. The single-decision path below is unchanged and is still what runs when this
    # node is wired directly to one review, or is itself a `chunk_size: 1` map processor.
    #
    # Folding here rather than adding a second Map is what the platform actually supports:
    # `map-items` takes ONE processor, and a second Map cannot iterate the first one's
    # results (the `concat` reduce writes the combined list to S3 and returns only a count,
    # and `load-output`, the only node that re-reads an artifact, parses transcript shapes).
    # Folding a manifest is the established idiom — `appearance-identify` and `shot-detect`
    # both do it.
    #
    # `mapEmpty` is checked FIRST and is not redundant with an empty manifest URI. When the
    # review plan is empty — a landscape shot, an asset whose faces all appeared once, or
    # `review_mode: off` — `map-items` short-circuits before writing a manifest and returns
    # `manifest_uri: ""` with `empty: true`. Without this branch that empty string would be
    # falsy, this node would fall through to the single-decision path, and an asset in which
    # NOBODY needed reviewing would fail for carrying no decision. `face-suggest` documents
    # the empty plan as a legitimate outcome, so it must not fail the run.
    if _is_true(config.get("mapEmpty")):
        log.info(
            "identity-apply: review fan-out iterated nothing; no decisions to apply",
            extra={
                "asset_id": str(config.get("assetId") or ""),
                "tenant_id": ctx.tenant_id,
                "execution_id": ctx.execution_id,
            },
        )
        return NodeOutput(
            data={
                # No artifact: `appearance-identify` treats a missing overlay as "no
                # identities were bound", which is exactly true here. Writing an empty
                # artifact instead would cost a PUT to say the same thing.
                "resolutions": None,
                "asset_id": str(config.get("assetId") or ""),
                "review_count": 0,
                "skipped_count": 0,
                "overlay_row_count": 0,
                "empty": True,
            }
        )

    manifest_uri = str(config.get("mapManifestUri") or "").strip()
    if manifest_uri:
        return _apply_from_manifest(ctx, config, manifest_uri, log=log)

    data = _chunk_payload(inputs.data or {})

    decision = _decision(config, data)
    kind = str(decision.get("kind") or "")
    _assert_applicable(kind)
    cluster_id = _cluster_id(config, data, decision)
    asset_id = _asset_id(config, data)
    entities_url = _entities_url()
    review_id = _review_id(config, data)

    outcome = _apply(
        ctx,
        kind=kind,
        decision=decision,
        cluster_id=cluster_id,
        asset_id=asset_id,
        entities_url=entities_url,
        review_id=review_id,
        config=config,
        log=log,
    )

    rows = [outcome] if outcome else []
    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="identity-overlay",
        items=rows,
        producer={
            "node_id": ctx.node_id,
            "version": ctx.version,
            "asset_id": asset_id,
            "review_id": review_id,
        },
        # One review per invocation, so the cluster discriminates concurrent Map iterations
        # writing this stage. Without it two reviewed clusters would overwrite each other's
        # manifest and the lane would gain one personId instead of two.
        attempt=f"c{cluster_id}".replace("/", "-") if cluster_id else "",
    )

    log.info(
        JOURNAL_DECISION_APPLIED,
        extra={
            "journal_event": JOURNAL_DECISION_APPLIED,
            "kind": kind,
            "action": outcome.get("action") if outcome else "none",
            "cluster_id": cluster_id,
            "person_id": outcome.get("person_id") if outcome else "",
            "review_id": review_id,
            "asset_id": asset_id,
            "resolutions_artifact": reference.uri,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "cluster_id": cluster_id,
            "kind": kind,
            "action": outcome.get("action") if outcome else "none",
            "person_id": outcome.get("person_id") if outcome else "",
            "attached": bool(outcome and outcome.get("face_id")),
            # 1.1.0: whether the vote's celebrity id was bound as evidence (F1).
            # Reported so a run that named a public figure but bound nothing is
            # diagnosable from the output rather than only from a log line.
            "celebrity_evidence_attached": bool(
                outcome and outcome.get("celebrity_evidence_attached")
            ),
            "review_id": review_id,
            "resolutions": reference.to_payload()["artifact"],
            "resolved_count": len(rows),
        }
    )


def _apply(
    ctx: NodeContext,
    *,
    kind: str,
    decision: dict[str, Any],
    cluster_id: str,
    asset_id: str,
    entities_url: str,
    review_id: str,
    config: dict[str, Any],
    log: Any,
) -> dict[str, Any] | None:
    """Dispatch on kind. Returns the overlay row, or None when nothing is named."""
    if kind == "name":
        return _apply_name(
            ctx,
            decision,
            cluster_id=cluster_id,
            asset_id=asset_id,
            entities_url=entities_url,
            review_id=review_id,
            config=config,
            log=log,
        )
    if kind == "merge_into":
        return _apply_merge(
            ctx,
            decision,
            cluster_id=cluster_id,
            entities_url=entities_url,
            review_id=review_id,
            log=log,
        )
    if kind == "reject_not_person":
        # No identity, and no overlay row: the lane must NOT gain a personId for a poster
        # or a reflection. The suppression, where the decision implied one, was written by
        # the Review Service before this callback was sent.
        log.info(
            "identity-apply: the reviewer said this is not a person to name, so no "
            "identity is created and the lane gains no personId for this cluster",
            extra={"cluster_id": cluster_id, "review_id": review_id},
        )
        return None
    raise AssertionError(f"unreachable: _assert_applicable admitted {kind!r}")


APPLICABLE_KINDS = ("name", "merge_into", "reject_not_person")


def _assert_applicable(kind: str) -> None:
    """Refuse a kind this node cannot apply, before anything else is resolved.

    Checked first so the error names the contract problem rather than whatever field a
    malformed payload also happens to be missing — "this is a deferral" is actionable,
    "missing cluster_id" sends somebody to the wrong file.
    """
    if kind in APPLICABLE_KINDS:
        return
    if kind == "defer":
        raise ValueError(
            "identity-apply received a 'defer' decision, which is non-terminal and sends "
            "no callback — so this node should be unreachable for it. Treating it as a "
            "rejection would close a review nobody answered; failing says the contract "
            "changed."
        )
    raise ValueError(
        f"identity-apply cannot apply decision kind {kind!r}. A callback this node cannot "
        "parse fails the run rather than being guessed at, because a guess would put a "
        "name onto content nobody chose."
    )


def _apply_name(
    ctx: NodeContext,
    decision: dict[str, Any],
    *,
    cluster_id: str,
    asset_id: str,
    entities_url: str,
    review_id: str,
    config: dict[str, Any],
    log: Any,
) -> dict[str, Any]:
    """Link to an existing identity, or mint and name a new one.

    Exactly one of the two, decided by which field the reviewer filled — the API refuses
    both, so this only has to pick the branch.
    """
    target = decision.get("target") or {}
    existing = str(target.get("entity_id") or target.get("entityId") or "")
    authorization = {"reviewId": review_id}

    if existing:
        entity_id = existing
        action = "linked"
    else:
        name = str(target.get("name") or "").strip()
        if not name:
            raise ValueError(
                "a 'name' decision carried neither an existing entity id nor a new name; "
                "the API enforces exactly-one-of, so this callback is malformed"
            )
        identity_kind = str(
            target.get("identity_kind")
            or target.get("identityKind")
            or DEFAULT_IDENTITY_KIND
        )
        entity_id = _mint(
            ctx,
            name=name,
            identity_kind=identity_kind,
            cluster_id=cluster_id,
            asset_id=asset_id,
            entities_url=entities_url,
            review_id=review_id,
            log=log,
        )
        action = "minted"
        _promote(ctx, entity_id, identity_kind, entities_url, authorization)

    # A person decided, so the verification ceiling is human_confirmed — the one state an
    # unattended run can never reach. The route enforces that a reviewId is present for it.
    _verify(ctx, entity_id, entities_url, authorization)

    face_id = ""
    if _enrollment_enabled():
        face_id = _attach_face(
            ctx,
            entity_id,
            asset_id=asset_id,
            entities_url=entities_url,
            review_id=review_id,
            config=config,
            log=log,
        )

    # 1.1.0: bind the celebrity id as durable evidence when the reviewer
    # confirmed the vote's name on a MINT (person-evidence-bindings F1). A link
    # to an existing identity is excluded on purpose: the linked entity's name
    # was not part of this decision, so the vote is not evidence FOR it.
    celebrity_evidence = False
    if action == "minted":
        celebrity_evidence = _attach_celebrity_evidence(
            ctx,
            entity_id,
            decision=decision,
            confirmed_name=str(target.get("name") or ""),
            asset_id=asset_id,
            entities_url=entities_url,
            review_id=review_id,
            log=log,
        )

    return {
        "cluster_id": cluster_id,
        "person_id": entity_id,
        "action": action,
        "name_source": NAME_SOURCE_HUMAN,
        "verification_state": VERIFICATION_HUMAN_CONFIRMED,
        "review_id": review_id,
        "face_id": face_id,
        "celebrity_evidence_attached": celebrity_evidence,
        "run_id": ctx.node_run_id,
    }


def _apply_merge(
    ctx: NodeContext,
    decision: dict[str, Any],
    *,
    cluster_id: str,
    entities_url: str,
    review_id: str,
    log: Any,
) -> dict[str, Any]:
    """Call the merge transition, then point the cluster at the survivor.

    The overlay names the SURVIVOR, not the absorbed id. The lane is written after this, so
    writing the loser would leave rows pointing at a merged-away identity that default
    browse and search exclude — present in the data, invisible in the product.
    """
    target = str(
        decision.get("merge_target_entity_id")
        or decision.get("mergeTargetEntityId")
        or ""
    )
    if not target:
        raise ValueError(
            "a 'merge_into' decision carried no target identity; the API requires one, so "
            "this callback is malformed"
        )
    source = str(
        decision.get("source_entity_id") or decision.get("sourceEntityId") or ""
    )
    if source and source != target:
        _ok(
            ctx.http.post(
                f"{entities_url}/v1/entities/{source}/merge",
                json={
                    "targetEntityId": target,
                    "authorization": {"reviewId": review_id},
                },
            ),
            "merge an identity",
        )
        log.info(
            "identity-apply: merged on a reviewer's decision",
            extra={"source": source, "target": target, "review_id": review_id},
        )
    return {
        "cluster_id": cluster_id,
        "person_id": target,
        "action": "merged",
        "name_source": NAME_SOURCE_HUMAN,
        "verification_state": VERIFICATION_HUMAN_CONFIRMED,
        "review_id": review_id,
        "merged_from": source,
        "face_id": "",
        "run_id": ctx.node_run_id,
    }


def _mint(
    ctx: NodeContext,
    *,
    name: str,
    identity_kind: str,
    cluster_id: str,
    asset_id: str,
    entities_url: str,
    review_id: str,
    log: Any,
) -> str:
    """``POST /entities`` with an idempotency key derived from the REVIEW.

    Keyed on the review rather than the run, unlike ``face-resolve``: the durable fact is
    "this review created this identity", and a re-driven callback for the same review must
    converge on the same person rather than creating a second one with the same name.
    """
    key = mint_key(ctx.tenant_id, asset_id, review_id or ctx.node_run_id, cluster_id)
    body = {
        "entityTypeId": "person",
        "name": name,
        "identityKind": identity_kind,
        "mintKey": key,
        "metadata": {
            "source": "identity-review",
            "assetId": asset_id,
            "clusterId": cluster_id,
            "reviewId": review_id,
        },
    }
    payload = _ok(
        ctx.http.post(f"{entities_url}/v1/entities", json=body), "mint an identity"
    )
    entity_id = str(payload.get("entityId") or payload.get("entity_id") or "")
    if not entity_id:
        raise RuntimeError(
            f"POST /entities returned no entity id for mintKey {key!r}; the naming and "
            "verification steps have nothing to act on"
        )
    log.info(
        "identity-apply: minted an identity a reviewer named",
        # `entity_name`, not `name`: `name` is a reserved LogRecord attribute (the
        # logger's own name), and `logging` raises KeyError "Attempt to overwrite
        # 'name' in LogRecord" rather than dropping it. The mint had already
        # SUCCEEDED at this point, so the node failed after doing its work — and
        # the retry re-minted idempotently, logged, and failed again, until the
        # run failed with every reviewer's decision applied and reported as lost.
        extra={"entity_id": entity_id, "entity_name": name, "review_id": review_id},
    )
    return entity_id


def _promote(
    ctx: NodeContext,
    entity_id: str,
    identity_kind: str,
    entities_url: str,
    authorization: dict[str, str],
) -> None:
    _ok(
        ctx.http.post(
            f"{entities_url}/v1/entities/{entity_id}/promote",
            json={"identityKind": identity_kind, "authorization": authorization},
        ),
        "promote an identity",
    )


def _verify(
    ctx: NodeContext,
    entity_id: str,
    entities_url: str,
    authorization: dict[str, str],
) -> None:
    _ok(
        ctx.http.post(
            f"{entities_url}/v1/entities/{entity_id}/verify",
            json={
                "verificationState": VERIFICATION_HUMAN_CONFIRMED,
                "authorization": authorization,
            },
        ),
        "verify an identity",
    )


def _attach_face(
    ctx: NodeContext,
    entity_id: str,
    *,
    asset_id: str,
    entities_url: str,
    review_id: str,
    config: dict[str, Any],
    log: Any,
) -> str:
    """``POST /entities/{id}/faces`` — the same route the unattended path uses.

    One route, two callers, so the provenance record and the
    sweeper's reconciliation behave identically whichever party named the person.

    A failure is logged and swallowed. The identity exists and is named by a human; failing
    the step would discard that to retry a vector, and an identity with no vector is a real
    documented state — the same one every deployment with enrollment off is always in.
    """
    crop_key = str(config.get("cropKey") or "")
    if not crop_key:
        log.info(
            "identity-apply: no published crop was supplied, so no face vector is stored. "
            "The identity exists and is named; it will not be matched by a future run.",
            extra={"entity_id": entity_id, "review_id": review_id},
        )
        return ""
    response = ctx.http.post(
        f"{entities_url}/v1/entities/{entity_id}/faces",
        json={
            "cropKey": crop_key,
            "sourceAssetId": asset_id,
            "frameTimeMs": int(config.get("cropFrameTimeMs") or 0),
            "boundingBox": config.get("cropBox") or {},
            "authorization": {"reviewId": review_id},
        },
    )
    if getattr(response, "status_code", 500) >= 300:
        log.warning(
            "identity-apply: face attachment failed; the identity is still named by a "
            "human, it simply has no stored vector",
            extra={
                "entity_id": entity_id,
                "status_code": getattr(response, "status_code", 0),
            },
        )
        return ""
    payload = _unwrap(response)
    return str(payload.get("faceId") or payload.get("face_id") or "")


def _attach_celebrity_evidence(
    ctx: NodeContext,
    entity_id: str,
    *,
    decision: dict[str, Any],
    confirmed_name: str,
    asset_id: str,
    entities_url: str,
    review_id: str,
    log: Any,
) -> bool:
    """``POST /entities/{id}/evidence`` — bind the vote's celebrity id (F1).

    Three gates, each conservative on purpose, and every miss is a silent skip
    rather than a failure — the identity is named either way:

    * the candidate artifact must still resolve (``candidate_ref.artifactUri``
      is provenance the decision already carries; a 72-hour-old review whose run
      artifacts were swept simply has no evidence to bind);
    * the vote must carry ``celebrityId`` — a ``face-name`` before 1.1.0 does
      not, and a NAME alone is a display string, not a key;
    * the reviewer's confirmed name must equal the vote's name. A reviewer who
      typed a different person has REFUTED the vote, and binding the vote's id
      to the name they actually chose would attribute one person's evidence to
      another — the exact wrong answer this record exists to prevent.

    A 409 from the route is a finding, not a failure: the same celebrity id
    already binds a different identity, which is a merge candidate. It is logged
    with the refusal body so a human sees it; deciding a merge is not this
    node's authority.
    """
    candidate_ref = (
        decision.get("candidate_ref") or decision.get("candidateRef") or {}
    )
    artifact_uri = str(
        candidate_ref.get("artifact_uri") or candidate_ref.get("artifactUri") or ""
    )
    cluster_id = str(
        candidate_ref.get("cluster_id") or candidate_ref.get("clusterId") or ""
    )
    if not artifact_uri or not cluster_id:
        return False

    vote: dict[str, Any] = {}
    try:
        for row in read_artifact(ctx.s3.client, ArtifactReference(uri=artifact_uri)):
            if str(row.get("cluster_id") or "") == cluster_id:
                vote = row.get("celebrity_vote") or {}
                break
    except Exception as exc:  # noqa: BLE001 - swept artifacts are a normal state
        log.info(
            "identity-apply: the candidate artifact is no longer readable, so no "
            "celebrity evidence is bound. The identity is still named.",
            extra={"entity_id": entity_id, "artifact_uri": artifact_uri, "error": str(exc)},
        )
        return False

    celebrity_id = str(vote.get("celebrityId") or vote.get("celebrity_id") or "")
    vote_name = str(vote.get("name") or "")
    if not celebrity_id:
        return False
    if vote_name.strip().casefold() != confirmed_name.strip().casefold():
        log.info(
            "identity-apply: the reviewer named someone other than the celebrity "
            "vote, so the vote's id is not evidence for them and is not bound",
            extra={
                "entity_id": entity_id,
                "vote_name": vote_name,
                "review_id": review_id,
            },
        )
        return False

    response = ctx.http.post(
        f"{entities_url}/v1/entities/{entity_id}/evidence",
        json={
            "modality": "celebrity",
            "pointer": {"provider": "aws-rekognition", "celebrity_id": celebrity_id},
            "sourceAssetId": asset_id,
            "authorization": {"reviewId": review_id},
        },
    )
    status = getattr(response, "status_code", 500)
    if status >= 300:
        log.warning(
            "identity-apply: celebrity evidence attachment failed; the identity is "
            "still named by a human. A 409 means the id already binds a DIFFERENT "
            "identity — that is a merge candidate for a person to look at.",
            extra={
                "entity_id": entity_id,
                "celebrity_id": celebrity_id,
                "status_code": status,
                "review_id": review_id,
            },
        )
        return False
    return True


# ---------------------------------------------------------------------------
# Input resolution
# ---------------------------------------------------------------------------


def _decision(config: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """The typed decision from the callback, snake_case or camelCase.

    Refused rather than defaulted when absent. A missing decision means the callback shape
    changed or the node is wired to the wrong upstream, and inventing a default here would
    name somebody on the strength of a bug.
    """
    for source in (
        config.get("identityDecision"),
        data.get("identityDecision"),
        data.get("identity_decision"),
    ):
        if isinstance(source, dict) and source.get("kind"):
            return source
    raise ValueError(
        "identity-apply found no identityDecision on its input. It must be wired directly "
        "to identity-review's decision output, whose task-token callback carries the full "
        "typed decision — see PersonaIdentity item 5."
    )


def _chunk_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Unwrap a ``map-items`` chunk carrying exactly one review outcome."""
    items = data.get("items")
    if not isinstance(items, list):
        return data
    if len(items) != 1:
        raise ValueError(
            f"this chunk carries {len(items)} review outcomes; identity-apply applies "
            "exactly one decision per invocation, so set the map-items chunking to "
            "{strategy: size, chunk_size: 1}"
        )
    entry = items[0]
    if not isinstance(entry, dict):
        raise ValueError(
            f"chunk item must be a review outcome object, got {type(entry).__name__}"
        )
    return entry


def _cluster_id(
    config: dict[str, Any], data: dict[str, Any], decision: dict[str, Any]
) -> str:
    candidate_ref = decision.get("candidate_ref") or decision.get("candidateRef") or {}
    cluster_id = (
        config.get("clusterId")
        or data.get("cluster_id")
        or candidate_ref.get("cluster_id")
        or candidate_ref.get("clusterId")
    )
    if not cluster_id:
        raise ValueError(
            "identity-apply: missing cluster_id — without it the identity overlay cannot "
            "say which appearances this decision names, and the lane write would have "
            "nothing to join on"
        )
    return str(cluster_id)


def _asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    asset_id = config.get("assetId") or data.get("asset_id")
    if not asset_id:
        raise ValueError(
            "identity-apply: missing asset_id — provide 'assetId' in config or wire "
            "identity-review's output"
        )
    return str(asset_id)


def _review_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The review that authorizes every write this node makes.

    Required. It is the ``authorization.reviewId`` on each governed call, and without it
    the transition routes cannot tell a human decision from an unattended one — which is
    the distinction ``human_confirmed`` exists to record.
    """
    review_id = config.get("reviewId") or data.get("review_id") or data.get("reviewId")
    if not review_id:
        raise ValueError(
            "identity-apply: missing review_id. Every write it makes is authorized by the "
            "review that produced the decision, and without it the routes cannot tell a "
            "human decision from a policy one."
        )
    return str(review_id)


def _entities_url() -> str:
    url = os.environ.get("ENTITIES_SERVICE_URL") or os.environ.get("ASSET_SERVICE_URL")
    if not url:
        raise ValueError(
            "identity-apply: ENTITIES_SERVICE_URL is required — every durable thing this "
            "node creates is created by calling the route that owns it, because a pipeline "
            "node cannot write a row"
        )
    return url


def _enrollment_enabled() -> bool:
    return os.environ.get(ENV_ENROLLMENT_ENABLED, "").strip().lower() == "true"


def _unwrap(response: Any) -> dict[str, Any]:
    try:
        payload = response.json() or {}
    except Exception:  # noqa: BLE001
        return {}
    return payload.get("data") or payload


def _ok(response: Any, action: str) -> dict[str, Any]:
    """Unwrap a governed-route response, raising on any non-2xx.

    Raising rather than absorbing: these are the writes that make a reviewer's decision
    real, and a silently failed one leaves the lane naming an identity that does not exist.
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
