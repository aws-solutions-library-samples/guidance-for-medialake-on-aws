"""cluster-speakers node handler (1.0.1).

The reduce step of the native diarization subgraph: every SENTENCE in the asset
arrives with a 256-d voiceprint, and this returns one **stable global speaker
label** per turn.

Runs once per asset, not per chunk. Global identity is the whole point, and nothing
upstream provides it: `diarize-segment` reports only HOW MANY people were speaking at a
time, because pyannote's local speaker indices are scoped to a 10-second window and must
never be stitched. Only a clustering over the asset's full set of voiceprints can say two
sentences were spoken by the same person.

The unit is the SENTENCE, which is m2cv6's — its observed run trimmed 7 outliers from
``num_sentences: 263``, and ``floor(263 * 0.03) = 7`` matches its
``outlier_global_percentile: 97.0`` exactly. So ``min_turns_per_speaker`` keeps m2cv6's
name and means a minimum number of SENTENCES per speaker.

The config defaults come from m2cv6's **runtime** ``clu_cfg``, read off a real
SUCCEEDED execution — not from pyannote's static ``pipeline_config.json``, whose
``min_cluster_size: 15`` would erase every secondary speaker in an interview.

Turns that cannot be clustered are reported, never dropped: m2cv6 refuses to embed
a turn shorter than 0.75 s, and such a turn still carries transcript text. It comes
back in ``unclusterable`` with no label, and the transcript keeps the words.
"""

from __future__ import annotations

import os
import sys
import time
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

from clustering import (  # noqa: E402
    QUALITY_HIGH,
    QUALITY_LOW,
    ClusterConfig,
    Turn,
    cluster_speakers,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)
from node_middleware.artifact_io import read_artifact  # noqa: E402

__all__ = ["handler"]

#: Clusterable-turn count above which the run is logged as approaching its time budget.
#:
#: Derived from measurement, not chosen: clustering is O(n^2.85) and at n=800 it already takes
#: ~31 s on a developer machine, which is roughly a tenth of the node's 300 s budget before the
#: Lambda's slower vCPU share is accounted for. So 800 is the last power-of-two-ish point where
#: the run is comfortably inside budget, and the first where the next doubling would not be.
#: This only warns — it does not refuse, because an asset that would have finished in 280 s
#: should still be allowed to.
_SLOW_CLUSTERING_TURNS: int = 800

#: Config keys that map straight onto :class:`ClusterConfig`, with the coercion
#: each needs. Kept as data so the manifest's ``config_schema`` and this mapping
#: cannot drift into disagreeing about a field's type.
_NUMERIC_FIELDS: tuple[tuple[str, type], ...] = (
    ("max_k", int),
    ("min_cluster_size", int),
    ("min_turns_per_speaker", int),
    ("sil_weight", float),
    ("ch_weight", float),
    ("outlier_global_percentile", float),
    ("single_speaker_threshold", float),
    # m2cv6 calls the rest "hidden": they are in its input_schema.py and it never logs
    # them, which is why an earlier port derived from its logs was missing all of them.
    ("max_outlier_fraction", float),
    ("single_speaker_mean_dist", float),
    ("k_penalty", float),
    ("unreliable_silhouette", float),
    ("elbow_plateau_pct", float),
    ("centroid_trim_percentile", float),
    ("min_turns_for_trim", int),
)


def _resolve(data: dict[str, Any], path: str) -> Any:
    cursor: Any = data
    for part in path.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


def _as_utterances(rows: Any, *, origin: str) -> list[Turn]:
    """Coerce `voice-embed`'s output into the clustering's own :class:`Turn` rows.

    The dataclass is still called ``Turn`` because it is the clustering module's vocabulary
    and renaming it there would touch the maths for no behavioural gain. What it holds is a
    SENTENCE — m2cv6's clustering unit, which its ``floor(263 * 0.03) = 7`` trimmed outliers
    over ``num_sentences: 263`` pins exactly.

    ``start``/``end`` are REQUIRED, and that is not incidental bookkeeping: the clustering
    orders its speaker labels by first utterance so SPEAKER_00 is stable across runs, and
    `collect-entities` keys personas on ``{assetId}:{speaker_id}`` — a label that moved
    between runs would mint a second persona for the same voice. `voice-embed` carries them
    in its output for this reason. Defaulting a missing one to 0.0 would make every
    utterance tie for "first" and the label order would fall back to dict iteration, which
    is exactly the instability the ordering exists to prevent.
    """
    if not isinstance(rows, list) or not rows:
        raise NodeContractError(
            f"{origin} resolved to no utterances — this node runs downstream of "
            "voice-embed and clusters the sentence voiceprints it emits"
        )
    turns: list[Turn] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise NodeContractError(f"{origin}[{index}] is not an object")
        try:
            start = float(row["start"])
            end = float(row["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise NodeContractError(
                f"{origin}[{index}] needs numeric start/end: {exc}. Speaker labels are "
                "ordered by first utterance so they stay stable across runs, which needs a "
                "time — voice-embed carries one per vector."
            ) from exc
        raw = row.get("embedding")
        embedding: list[float] | None = None
        if isinstance(raw, list) and raw:
            try:
                embedding = [float(x) for x in raw]
            except (TypeError, ValueError) as exc:
                # A malformed vector must not be treated as a *different* voice.
                # Refusing is safer than clustering on garbage coordinates.
                raise NodeContractError(
                    f"{origin}[{index}] carries a non-numeric embedding: {exc}"
                ) from exc
        # The TIER, carried from voice-embed. Absent means "high": every embedding this
        # node saw before the tiers existed was a high one, so defaulting that way keeps
        # an older upstream working instead of silently demoting all of its vectors to
        # assignment-only and reporting one speaker.
        quality = str(row.get("quality") or QUALITY_HIGH).strip().lower()
        if quality not in (QUALITY_HIGH, QUALITY_LOW):
            raise NodeContractError(
                f"{origin}[{index}] has quality={quality!r}; expected "
                f"{QUALITY_HIGH!r} (clustered) or {QUALITY_LOW!r} (assigned to the "
                "nearest centroid). An unknown tier would silently choose one of them."
            )
        turns.append(
            Turn(
                turn_id=str(row.get("id") or row.get("turn_id") or index),
                start=start,
                end=end,
                embedding=embedding,
                quality=quality,
            )
        )
    return turns


def _config_from(config: dict[str, Any]) -> ClusterConfig:
    kwargs: dict[str, Any] = {}
    for name, caster in _NUMERIC_FIELDS:
        if config.get(name) is not None:
            try:
                kwargs[name] = caster(config[name])
            except (TypeError, ValueError) as exc:
                raise NodeContractError(f"{name} must be a number: {exc}") from exc
    forced = config.get("num_speakers")
    if forced is not None:
        try:
            kwargs["num_speakers"] = int(forced)
        except (TypeError, ValueError) as exc:
            raise NodeContractError(f"num_speakers must be an integer: {exc}") from exc
        if kwargs["num_speakers"] < 1:
            raise NodeContractError("num_speakers must be at least 1")
    method = config.get("k_selection_method")
    if method is not None:
        kwargs["k_selection_method"] = str(method).strip().lower()
    snorm = config.get("apply_snorm")
    if snorm is not None:
        kwargs["apply_snorm"] = bool(snorm)
    try:
        return ClusterConfig(**kwargs)
    except ValueError as exc:
        # ClusterConfig's own validation, surfaced as a node contract error so the
        # pipeline author sees which key they set rather than a bare ValueError.
        raise NodeContractError(str(exc)) from exc


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    data = dict(inputs.data)
    # An artifact reference wins over a path. `voice-embed` writes its voiceprints to S3
    # because one 256-float vector per sentence is ~1.3 KB and the count follows the
    # content, so the inline form overflowed a Step Functions payload at about 200
    # seconds of audio. `utterancesPath` remains for a producer that still sends them
    # inline.
    artifact = ctx.config.get("utterancesArtifact")
    if isinstance(artifact, str) and "{{" in artifact:
        raise NodeContractError(
            f"the 'utterancesArtifact' reference {artifact!r} did not resolve — the "
            "referenced upstream output was not present. Falling back to the path would "
            "report 'no utterances' and blame the producer for sending nothing."
        )
    if isinstance(artifact, dict):
        utterances_path = "config.utterancesArtifact"
        rows: Any = list(read_artifact(ctx.s3.client, artifact))
    else:
        utterances_path = str(
            ctx.config.get("utterancesPath") or ctx.config.get("turnsPath") or "embeddings"
        )
        rows = _resolve(data, utterances_path)
    turns = _as_utterances(rows, origin=utterances_path)

    # Clustering is O(n^2.85) in the number of HIGH-quality turns, measured — the agglomeration
    # plus the k sweep over a pure-Python 256-d distance matrix. On one machine, post-memoisation:
    # n=400 4.3s, n=600 12.6s, n=800 30.9s, n=1200 100.8s. The node's budget is 300 s with two
    # retries, and a 1024 MB Lambda runs this perhaps 2-3x slower than that machine, which puts
    # the cliff somewhere around n=1100-1400 — roughly a 90-110 minute programme at the ~13
    # sentences/minute this corpus produces.
    #
    # Past the cliff there is no degradation path: the node times out three times and the asset
    # gets NO diarization at all. So the elapsed time and the turn count are published rather
    # than merely inferable, because the failure mode gives no warning otherwise — a 95-minute
    # programme succeeds slowly and a 130-minute one produces nothing, and until now the only
    # difference visible downstream was the absence.
    #
    # Deliberately not fixed here: the structural answer is to vectorise the distance matrix,
    # and this module is pure-stdlib on purpose ("No numpy, no sklearn, no I/O"). Adding numpy
    # changes float reduction order, so it changes speaker decisions and has to be scored on the
    # reference assets rather than slipped in as a speed-up.
    started = time.perf_counter()
    result = cluster_speakers(turns, _config_from(ctx.config))
    elapsed_sec = round(time.perf_counter() - started, 3)

    # Labelled utterances come back in input order with their times intact, so the merge
    # onto the transcript is a join on id and does not have to re-derive which sentence a
    # label belonged to.
    labelled = [
        {
            "id": turn.turn_id,
            "start": turn.start,
            "end": turn.end,
            "speaker_id": result.labels.get(turn.turn_id, ""),
        }
        for turn in turns
    ]

    clusterable = sum(1 for turn in turns if turn.is_clusterable)
    if clusterable >= _SLOW_CLUSTERING_TURNS:
        ctx.logger.warning(
            "clustering is approaching its time budget",
            extra={
                "journal_event": "CLUSTERING_SLOW",
                "utterances": len(turns),
                "clusterable": clusterable,
                "elapsed_sec": elapsed_sec,
            },
        )

    ctx.logger.info(
        "global speaker clustering complete",
        extra={
            "utterances": len(turns),
            "clusterable": clusterable,
            "elapsed_sec": elapsed_sec,
            "num_speakers": result.num_speakers,
            "method": result.method,
            "selection_reason": result.selection_reason,
            "outliers_removed": result.outliers_removed,
            "unclusterable": len(result.unclusterable),
            "assigned_by_cluster": result.assigned_by_cluster,
            "assigned_soft_by_centroid": result.assigned_soft_by_centroid,
            "assigned_outlier_by_centroid": result.assigned_outlier_by_centroid,
            "dissolved": len(result.dissolved),
            "assigned_by_overlap": result.assigned_by_overlap,
            "unattributed": sum(1 for turn in turns if turn.turn_id not in result.labels),
        },
    )
    return NodeOutput(
        data={
            "utterances": labelled,
            "num_global_speakers": result.num_speakers,
            "clustering": {
                "method": result.method,
                # m2cv6 keeps the k-selection narrative OUT of `clustering_method` and in
                # a diagnostics field, because the method string is compared across runs.
                "selection_reason": result.selection_reason,
                "k_selected": result.k_selected,
                "outliers_removed": result.outliers_removed,
                "single_speaker_detected": result.single_speaker_detected,
                "unreliable": result.unreliable,
                # HOW each label was reached. A transcript with no gaps is not evidence
                # of good clustering if most sentences were placed by temporal overlap,
                # so the provenance is published rather than merely logged.
                "assigned_by_cluster": result.assigned_by_cluster,
                "assigned_soft_by_centroid": result.assigned_soft_by_centroid,
                "assigned_outlier_by_centroid": result.assigned_outlier_by_centroid,
                "dissolved": len(result.dissolved),
                "assigned_by_overlap": result.assigned_by_overlap,
                # Keys are stringified: a JSON object cannot have integer keys, and
                # Step Functions would otherwise coerce them inconsistently.
                "scores": {str(k): v for k, v in result.scores.items()},
            },
            "unclusterable_ids": result.unclusterable,
            # HIGH-tier turns that clustered away from every speaker surviving the floor, so
            # they keep no label. Distinct from `unclusterable_ids`, which is the soft and
            # embedding-less tiers — those had no vector to cluster with, these did.
            # `build-diarization-output` must not fill these from a time-adjacent neighbour.
            "dissolved_ids": result.dissolved,
        }
    )
