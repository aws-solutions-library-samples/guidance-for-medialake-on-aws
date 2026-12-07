"""voice-index-match node handler (1.0.2).

Asks the voiceprint index who each of this asset's speakers is, among the voices already
indexed, and returns PROPOSALS.

WHY PROPOSALS AND NOT LINKS

Binding a voice to a person is the entities domain's decision. This node produces a ranked
candidate per speaker with its evidence — how many of the speaker's sentences chose it, the
mean similarity, and the runners-up — and writes nothing. A pipeline that created the link
itself would make a guess that no later reader could distinguish from a confirmation, and
the wrong guess is worse than no guess: it attributes someone's words to another person.

WHY IT QUERIES SEVERAL SENTENCES PER SPEAKER

One query per speaker would need one vector per speaker, which means a centroid — and a
centroid over sentences of very different lengths is dominated by whichever happened to be
longest. Querying several sentences and letting them vote uses the evidence that exists
instead of averaging it away first. `sentencesPerSpeaker` bounds the cost; the longest
sentences go first because a voiceprint's reliability tracks how much clean audio built it.

THE QUERY IS A READ THROUGH THE ROUTE, AND THE TENANT IS NOT THIS NODE'S TO CHOOSE

`POST /v1/indexes/vector-routes/{alias}/query` scopes every query to the caller's tenant
inside the k-NN filter — `vector_store.query_vectors` refuses an unscoped query outright — so
this node neither sends nor can override a tenant. That is the property that makes a
cross-asset voice search safe to run at all.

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

from matching import (  # noqa: E402
    DEFAULT_MIN_SCORE,
    DEFAULT_MIN_VOTES,
    propose_matches,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)
from node_middleware.artifact_io import read_artifact  # noqa: E402

__all__ = ["ROUTE_ALIAS", "handler", "select_probes"]

log = logging.getLogger(__name__)

#: The route fronting `vidx-audio-speaker-segment`. A route alias, not an index id: reads
#: address the route's `read_target`, which is what makes a revision cutover invisible here.
ROUTE_ALIAS = "audio-speaker-segment"

#: Sentences queried per speaker, by default. Three is enough to corroborate (the floor is
#: two) with one to spare for a sentence whose neighbours are all self-hits.
DEFAULT_SENTENCES_PER_SPEAKER = 3

#: Neighbours requested per query. Deliberately larger than the number of candidates worth
#: considering: the asset's own vectors cannot be excluded by the query — S3 Vectors
#: metadata filtering has no negation — so self-hits consume part of the budget and are
#: dropped afterwards. A speaker with many sentences in the index would otherwise return
#: nothing but themselves.
DEFAULT_K = 25


def _indexes_base_url() -> str:
    base = (os.environ.get("INDEXES_SERVICE_URL") or "").rstrip("/")
    if not base:
        raise NodeContractError(
            "INDEXES_SERVICE_URL is not configured; this node cannot reach the Index "
            "Service to query the voiceprint route."
        )
    return base


def _resolve(data: dict[str, Any], path: str) -> Any:
    cursor: Any = data
    for part in path.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


def select_probes(vectors: Any, *, per_speaker: int) -> list[tuple[str, list[float]]]:
    """Pick which sentences to query, per speaker.

    Longest first, measured by the clean audio actually retained rather than the sentence's
    wall-clock span: a four-second sentence of which three were another speaker built its
    voiceprint from one second. Ties break on sentence id so a re-run probes the same
    sentences and proposes the same thing — an identity that changed between runs would look
    like a new person.

    Only vectors carrying a ``speaker_id`` are probed. An unattributed voiceprint has no
    speaker to propose a match FOR.
    """
    if not isinstance(vectors, list) or not vectors:
        raise NodeContractError(
            "no vectors to match — this node runs downstream of voice-index-write and "
            "reads the envelope it prepared"
        )
    if per_speaker < 1:
        raise NodeContractError(f"sentencesPerSpeaker must be at least 1, got {per_speaker}")

    by_speaker: dict[str, list[tuple[float, str, list[float]]]] = {}
    for index, row in enumerate(vectors):
        if not isinstance(row, dict):
            continue
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        speaker = str(metadata.get("speaker_id") or "")
        vector = row.get("vector")
        if not speaker or not isinstance(vector, list) or not vector:
            continue
        try:
            retained = float(metadata.get("retained_sec") or 0.0)
        except (TypeError, ValueError):
            retained = 0.0
        sentence_id = str(metadata.get("sentence_id", index))
        by_speaker.setdefault(speaker, []).append((retained, sentence_id, vector))

    probes: list[tuple[str, list[float]]] = []
    for speaker in sorted(by_speaker):
        ranked = sorted(by_speaker[speaker], key=lambda row: (-row[0], row[1]))
        probes.extend((speaker, vector) for _, _, vector in ranked[:per_speaker])
    return probes


def _query(ctx: NodeContext, alias: str, vector: list[float], k: int) -> list[dict[str, Any]]:
    """One nearest-neighbour query through the route.

    The tenant is NOT sent: the route scopes every query to the caller's tenant inside the
    k-NN filter, and `query_vectors` refuses an unscoped query. A tenant this node could
    supply would be a tenant it could get wrong.
    """
    response = ctx.http.post(
        f"{_indexes_base_url()}/v1/indexes/vector-routes/{alias}/query",
        json={"vector": vector, "k": k},
    )
    if response.status_code == 404:
        raise NodeContractError(
            f"no active vector route carries the alias '{alias}'. The voiceprint index is "
            "declared but may not have finished provisioning in this deployment."
        )
    if response.status_code != 200:
        body = ""
        try:
            body = str(response.json())
        except Exception:  # pragma: no cover - defensive
            body = getattr(response, "text", "")
        raise NodeContractError(
            f"querying the voiceprint route '{alias}' failed with {response.status_code}: {body}"
        )
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    hits = (data or {}).get("hits") if isinstance(data, dict) else None
    return hits if isinstance(hits, list) else []


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}

    asset_id = str(config.get("assetId") or data.get("asset_id") or "").strip()
    if not asset_id:
        raise NodeContractError(
            "no assetId — it is what excludes this asset's own voiceprints from its own "
            "match, and without it every speaker matches themselves"
        )

    vectors_artifact = config.get("vectorsArtifact")
    if isinstance(vectors_artifact, str) and "{{" in vectors_artifact:
        raise NodeContractError(
            f"the 'vectorsArtifact' reference {vectors_artifact!r} did not resolve — the "
            "referenced upstream output was not present. Falling back to the path would "
            "report 'no vectors to match' and blame voice-index-write."
        )
    if isinstance(vectors_artifact, dict):
        # From S3, for the same reason `voice-index-write` writes it there: 1322 bytes
        # per second of audio does not fit a Step Functions payload past ~194 seconds.
        vectors: Any = list(read_artifact(ctx.s3.client, vectors_artifact))
    else:
        vectors = (
            config["vectorsRef"]
            if isinstance(config.get("vectorsRef"), list)
            else _resolve(data, str(config.get("vectorsPath") or "vectors"))
        )
    per_speaker = int(config.get("sentencesPerSpeaker") or DEFAULT_SENTENCES_PER_SPEAKER)
    k = int(config.get("k") or DEFAULT_K)
    min_score = float(config.get("minScore", DEFAULT_MIN_SCORE))
    min_votes = int(config.get("minVotes") or DEFAULT_MIN_VOTES)
    alias = str(config.get("routeAlias") or ROUTE_ALIAS)

    # 1.0.2: an empty list is an answer, not a contract fault. voice-index-write 1.0.1 writes
    # an empty artifact when no voiceprint could be attributed, and "nothing to query" is the
    # same outcome as every voiceprint being unattributed below.
    probes = select_probes(vectors, per_speaker=per_speaker) if vectors else []
    if not probes:
        # Every voiceprint was unattributed. Not a failure: there is no speaker to propose a
        # match for, and the transcript is unaffected.
        log.info(
            "VOICE_MATCH_NOTHING_TO_QUERY",
            extra={
                "journal_event": "VOICE_MATCH_NOTHING_TO_QUERY",
                "asset_id": asset_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "asset_id": asset_id,
                "matches": [],
                "num_matched": 0,
                "num_unmatched": 0,
                "queries": 0,
            }
        )

    sentence_hits = [(speaker, _query(ctx, alias, vector, k)) for speaker, vector in probes]
    matches = propose_matches(
        sentence_hits, asset_id=asset_id, min_score=min_score, min_votes=min_votes
    )

    rows: list[dict[str, Any]] = []
    for match in matches:
        row: dict[str, Any] = {
            "speaker_id": match.speaker_id,
            "matched": match.matched,
            "sentences_considered": match.sentences_considered,
            # Every proposal carries its evidence, because the entities domain decides
            # whether to act on it and cannot do that from a bare boolean.
            "alternatives": [
                {
                    "asset_id": c.asset_id,
                    "speaker_id": c.speaker_id,
                    "votes": c.votes,
                    "mean_score": round(c.mean_score, 6),
                }
                for c in match.alternatives
            ],
        }
        if match.matched and match.candidate is not None:
            row["candidate"] = {
                "asset_id": match.candidate.asset_id,
                "speaker_id": match.candidate.speaker_id,
                "votes": match.candidate.votes,
                "mean_score": round(match.candidate.mean_score, 6),
                "best_score": round(match.candidate.best_score, 6),
            }
        else:
            row["reason"] = match.reason
        rows.append(row)

    matched = sum(1 for r in rows if r["matched"])
    log.info(
        "VOICE_MATCHED",
        extra={
            "journal_event": "VOICE_MATCHED",
            "asset_id": asset_id,
            "speakers": len(rows),
            "matched": matched,
            "queries": len(probes),
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(
        data={
            "asset_id": asset_id,
            # PROPOSALS. Nothing is linked — see the module docstring.
            "matches": rows,
            "num_matched": matched,
            "num_unmatched": len(rows) - matched,
            "queries": len(probes),
            "route_alias": alias,
        }
    )
