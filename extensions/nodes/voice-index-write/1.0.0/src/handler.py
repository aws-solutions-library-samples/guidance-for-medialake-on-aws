"""voice-index-write node handler (1.0.1).

Shapes labelled sentence voiceprints into the envelope `store-embeddings` consumes, so
they land in ``vidx-audio-speaker-segment`` (physical index ``vec-s3-0010``) through the
route layer.

WHY THIS SHAPES RATHER THAN WRITES

`store-embeddings` owns vector writes: it resolves a route per vector, honours
``replaceAssetVectors``, and is the only node that knows the route layer exists. A node
that called the index directly would be a second place the target is decided, and the
route indirection exists precisely so a physical index can move without editing every
producer. So this node produces ``vectors`` and hands them on.

WHAT IT ADDS THAT NEITHER UPSTREAM HAS

Three things, and each is the reason this is a node rather than a config change:

* **The join.** `voice-embed` has the vectors and times; `cluster-speakers` has the
  speaker labels. Joined BY ID — a positional join looks right on every run where
  nothing was skipped and mis-attributes every vector after the first gap, and gaps are
  normal here.
* **`embeddingOption: speaker`.** That tag is what routes these to the voiceprint index
  instead of the audio CONTENT index. A speaker encoder keeps timbre and discards
  content, so a voiceprint in an ``audio`` space returns confident nonsense on a match
  rather than a poor result.
* **The identity metadata.** ``speaker_id`` and ``tenant_id`` on every vector. The
  tenant is mandatory from the first write because ``vec-s3-0010`` is an S3 Vectors
  target and S3 Vectors has no alias concept — per-tenant reads are a query-side
  metadata filter, so a vector written without a tenant is a vector no filtered query
  can ever exclude, and there is no backfill that fixes it retroactively.

WHAT IT DELIBERATELY DOES NOT DO

Mint or link a persona. ``person_id`` is left absent rather than guessed: binding a
voice to an identity is the entities domain's decision, and a provisional link written
here would be indistinguishable from a confirmed one. The vectors carry
``speaker_id`` + ``asset_id``, which is exactly what a later matching step needs to
propose a link.

"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    *([".."] * 5),
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)
from node_middleware.artifact_io import read_artifact, write_artifact  # noqa: E402

__all__ = [
    "ARTIFACT_STAGE",
    "EMBEDDING_OPTION",
    "EMBEDDING_SCOPE",
    "EXPECTED_DIMENSION",
    "build_vectors",
    "handler",
]

log = logging.getLogger(__name__)

#: The artifact stage the shaped vectors are written under.
ARTIFACT_STAGE = "voice-vectors"

#: The family tag `store-embeddings` routes on. Not ``audio``: that is the content space,
#: and a voiceprint there matches on what was said rather than who said it.
EMBEDDING_OPTION = "speaker"

#: One vector per sentence, so every vector is a clip rather than a whole asset.
EMBEDDING_SCOPE = "clip"

#: WeSpeaker ResNet34-LM's fixed width. Checked here as well as in `voice-embed`, because
#: this is the last point before the vectors become durable: the index is sized for 256 and
#: a wrong width corrupts it in a way no later read detects.
EXPECTED_DIMENSION = 256


def _resolve(data: dict[str, Any], path: str) -> Any:
    cursor: Any = data
    for part in path.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


def _seconds_to_ms(value: Any) -> int | None:
    try:
        return int(round(float(value) * 1000.0))
    except (TypeError, ValueError):
        return None


def build_vectors(
    embeddings: Any,
    labels: Any,
    *,
    tenant_id: str,
    asset_id: str,
    require_label: bool = True,
    origin: str = "embeddings",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Shape voiceprints into ``store-embeddings``' inline vector records.

    Returns ``(vectors, skipped)``. A voiceprint with no speaker label is skipped by
    default and reported: an unlabelled vector is not wrong, it is unattributable, and
    writing it would put a row in the index that no ``speaker_id`` query can find and no
    later run can distinguish from a labelled one it failed to match.

    Raises:
        NodeContractError: On a missing tenant, a vector of the wrong width, or a row that
            is not an object. The tenant is fatal rather than defaulted because
            ``vec-s3-0010`` has no alias concept — per-tenant reads are a query-side
            metadata filter, so an untenanted vector is permanently unfilterable.
    """
    if not tenant_id:
        raise NodeContractError(
            "no tenant_id — every voiceprint must carry one from the first write. "
            "vec-s3-0010 is an S3 Vectors target with no alias concept, so per-tenant "
            "reads are a query-side metadata filter and an untenanted vector is one no "
            "filtered query can exclude. There is no backfill that fixes it afterwards."
        )
    if not isinstance(embeddings, list) or not embeddings:
        raise NodeContractError(
            f"{origin} resolved to no voiceprints — this node runs downstream of "
            "voice-embed and cluster-speakers"
        )

    # Speaker labels, by id. See the module docstring on why this is not positional.
    by_id: dict[str, str] = {}
    for row in labels if isinstance(labels, list) else []:
        if not isinstance(row, dict):
            continue
        speaker = row.get("speaker_id")
        key = row.get("id", row.get("turn_id"))
        if key is not None and isinstance(speaker, str) and speaker:
            by_id[str(key)] = speaker

    vectors: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for index, row in enumerate(embeddings):
        if not isinstance(row, dict):
            raise NodeContractError(f"{origin}[{index}] is not an object")
        uid = row.get("id", index)
        vector = row.get("embedding")
        if vector is None:
            # `voice-embed` already reports these in `unembeddable`; a caller that passed
            # the whole list rather than the embedded subset should not be punished.
            skipped.append({"id": uid, "reason": "no voiceprint"})
            continue
        if not isinstance(vector, list) or len(vector) != EXPECTED_DIMENSION:
            raise NodeContractError(
                f"voiceprint for id {uid!r} has width "
                f"{len(vector) if isinstance(vector, list) else type(vector).__name__}, "
                f"expected {EXPECTED_DIMENSION}. vidx-audio-speaker-segment is sized for "
                f"{EXPECTED_DIMENSION} and another width corrupts it undetectably."
            )

        speaker_id = by_id.get(str(uid), "")
        if not speaker_id and require_label:
            skipped.append(
                {
                    "id": uid,
                    "reason": (
                        "no speaker label — the sentence's cluster was dissolved or it "
                        "was never clustered, so the voiceprint is unattributable"
                    ),
                }
            )
            continue

        start_ms = _seconds_to_ms(row.get("start"))
        end_ms = _seconds_to_ms(row.get("end"))
        vectors.append(
            {
                "vector": [float(x) for x in vector],
                "metadata": {
                    # `store-embeddings` reads these two to build the vector key's
                    # `#seg:` axis and the document's searchable timecode.
                    #
                    # NO `key` IS EMITTED HERE, DELIBERATELY. `store-embeddings`
                    # owns key construction — its own contract is that the inline,
                    # artifact and asynchronous paths all call one `vector_key`,
                    # because the first copy of that function to disagree with the
                    # others duplicates every vector on a re-run instead of
                    # replacing it. A keyless record carrying `metadata` is the
                    # shape it converts itself; supplying a key here would make
                    # this the third copy.
                    "startMs": start_ms,
                    "endMs": end_ms,
                    # The routing tag. See EMBEDDING_OPTION.
                    "embeddingOption": EMBEDDING_OPTION,
                    "scope": EMBEDDING_SCOPE,
                    # Identity. tenant_id is mandatory; person_id is deliberately
                    # absent. `store-embeddings` sets tenant_id and asset_id on the
                    # document from the execution context and ignores the copies
                    # here — a producer that could set the tenant could write into
                    # another tenant's vectors — but they stay on this envelope
                    # because `voice-index-match` reads it directly, without a
                    # round trip through the index.
                    "tenant_id": tenant_id,
                    "asset_id": asset_id,
                    # THE FIELD THIS NODE EXISTS TO ADD. Carried onto the indexed
                    # document by `store-embeddings`' metadata passthrough; a
                    # voiceprint written without it is one no `speaker_id` query
                    # can find and one `voice-index-match` cannot attribute.
                    "speaker_id": speaker_id,
                    "sentence_id": uid,
                    "retained_sec": row.get("retained_sec"),
                },
            }
        )

    return vectors, skipped


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}

    embeddings_path = str(config.get("embeddingsPath") or "embeddings")
    # An artifact reference wins over both an inline list and a path, for the reason
    # given in the module docstring: the voiceprints are ~1.3 KB each and there is one
    # per sentence, so neither end of this node can carry them inline on real content.
    embeddings_artifact = config.get("embeddingsArtifact")
    if isinstance(embeddings_artifact, str) and "{{" in embeddings_artifact:
        raise NodeContractError(
            f"the 'embeddingsArtifact' reference {embeddings_artifact!r} did not "
            "resolve — the referenced upstream output was not present. Falling back "
            "would report 'no voiceprints' and blame voice-embed for sending nothing."
        )
    if isinstance(embeddings_artifact, dict):
        embeddings: Any = list(read_artifact(ctx.s3.client, embeddings_artifact))
        embeddings_path = "config.embeddingsArtifact"
    else:
        embeddings = (
            config["embeddingsRef"]
            if isinstance(config.get("embeddingsRef"), list)
            else _resolve(data, embeddings_path)
        )
    labels = (
        config["labelsRef"]
        if isinstance(config.get("labelsRef"), list)
        else _resolve(data, str(config.get("labelsPath") or "utterances"))
    )

    asset_id = str(config.get("assetId") or data.get("asset_id") or "").strip()
    if not asset_id:
        raise NodeContractError(
            "no assetId — the vector key and the cross-asset query both need it"
        )

    vectors, skipped = build_vectors(
        embeddings,
        labels,
        # From the execution context, never from config: a tenant supplied as a pipeline
        # value could be edited to write into another tenant's vectors.
        tenant_id=str(ctx.tenant_id or ""),
        asset_id=asset_id,
        require_label=bool(config.get("requireSpeakerLabel", True)),
        origin=embeddings_path,
    )

    # Written even when there are no vectors (1.0.1). With ``None`` here, every node that
    # names ``{{nodes.<this>.output.vectors_artifact}}`` failed before it ran — the reference
    # did not resolve — although `store-embeddings` (``failOnEmpty: false``) and
    # `voice-index-match` both have an honest answer for nothing to do. An asset whose only
    # sentence could not be clustered failed its whole diarization run at voice_index
    # that way. An empty artifact says "this ran and found no
    # voiceprint", which is the truth.
    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage=ARTIFACT_STAGE,
        items=vectors,
        producer={
            "node_id": ctx.node_id,
            "version": ctx.version,
            "asset_id": asset_id,
            "embedding_option": EMBEDDING_OPTION,
        },
    )

    log.info(
        "VOICE_INDEX_PREPARED",
        extra={
            "journal_event": "VOICE_INDEX_PREPARED",
            "asset_id": asset_id,
            "vectors": len(vectors),
            "skipped": len(skipped),
            "artifact": reference.uri,
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(
        data={
            # The shape `store-embeddings` reads on its ARTIFACT path, which it already
            # supported before this node existed — see its `_artifact_reference`. Named
            # `vectors_artifact`, its canonical spelling.
            #
            # NOT `vectors`: the inline form is 1322 bytes per second of audio (measured
            # on a 65 s clip: 15 vectors, 85 KB), which overflows a 256 KB Step Functions
            # payload at about 194 seconds.
            "vectors_artifact": reference.to_payload(),
            "asset_id": asset_id,
            "modality": "audio",
            "representation_id": config.get("representationId") or data.get("representation_id"),
            "model": {
                "modelId": "wespeaker-voxceleb-resnet34-lm-onnx",
                "modelVersion": "1.0.0",
            },
            # Named so `store-embeddings`' single-family refusals do not fire: it treats an
            # untagged vector as a collision only when more than one family was requested.
            "embedding_options": [EMBEDDING_OPTION],
            "embedding_scopes": [EMBEDDING_SCOPE],
            "num_vectors": len(vectors),
            "skipped": skipped,
            "num_skipped": len(skipped),
        }
    )
