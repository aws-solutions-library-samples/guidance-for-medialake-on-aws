"""``appearance-identify`` — put the resolved ``personId`` onto the appearance rows.

This node exists because the two halves of an identified appearance are produced by
different nodes and nothing was joining them. ``face-name`` writes lane-ready rows keyed by
``clusterId`` and **deliberately no ``personId``** — a cluster id is never a canonical
entity id, and writing one into that field would break both erasure (which enumerates by
entity) and the rollups (which fold by entity). The identity writers — ``face-suggest`` for
an accepted collection match, ``face-resolve`` for an unattended resolution,
``identity-apply`` for a reviewed one — each emit an ``identity-overlay`` artifact saying
which cluster became which person. Until this node, that overlay was written and read by
nobody, so ``personId`` on ``appearances.people`` was never populated at all.

**Why it is its own node rather than part of the resolver.** ``update-asset-metadata`` takes
exactly one ``itemsSourceUri``, so somebody has to produce the joined artifact. It cannot be
the resolver: under ``map-items`` each resolver invocation sees only its own chunk of
clusters, so no single invocation has the whole mapping, and none of them can see the
appearance rows. Only a node downstream of the fan-out can fold N per-chunk overlays
together — which is exactly what ``face-track`` already does for ``face-detect``'s outputs,
by the same map-manifest route.

**A human's decision always wins.** Overlays are merged by provenance rank, not by arrival
order: a ``human`` binding beats a ``collection_match`` beats a ``machine_recurrence``. Order
would otherwise decide, and in the review-gated pipeline the machine's overlay and the
reviewer's overlay can both name the same cluster — with the reviewer's arriving second only
by convention. Ranking makes "automation never overwrites a person" true by construction
instead of by wiring.

**An unmatched cluster keeps no ``personId`` key at all** — absent, not null. That is
``face-name``'s own rule and the schema's: the field is absent-or-a-real-id, and a null
would have to be special-cased by every consumer that reads the lane.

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

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_APPEARANCES_IDENTIFIED = "APPEARANCE_IDENTIFY_ROWS_JOINED"

#: The lane's closed ``nameSource`` vocabulary, ranked by how much authority the binding
#: carries. Highest wins when two overlays name the same cluster.
#:
#: ``human`` first because that is the whole point: a reviewer's decision must not be
#: overwritten by a later machine pass.
#:
#: Then the machine claims, ordered by how well measured they are:
#:
#: * ``collection_match`` — a calibrated similarity between two vectors, produced by a model
#:   with a published version, against an identity the tenant curated.
#: * ``transcript_inference`` — a name an extractor lifted from an utterance, gated at 0.9
#:   but on the extractor's own uncalibrated confidence. A real name, weaker evidence.
#: * ``celebrity_vote`` — a name ``face-resolve`` takes from a Rekognition celebrity vote
#:   when it mints a new identity. A real name, but from an external model's uncalibrated
#:   confidence and with no identity the tenant curated behind it.
#: * ``machine_recurrence`` — no name at all: a placeholder minted because a face recurred.
NAME_SOURCE_RANK = {
    "human": 5,
    "collection_match": 4,
    "transcript_inference": 3,
    "celebrity_vote": 2,
    "machine_recurrence": 1,
}

#: Written when an overlay names a cluster but says nothing about provenance. Ranked below
#: everything named, so a well-formed overlay always wins over a vague one.
UNKNOWN_RANK = 0

#: The payload field the join matches on, per lane. ``appearances.people`` rows carry
#: ``clusterId`` (a face cluster); ``audio.speaker-turns`` rows carry ``speaker`` (a
#: provider label). Both are the same KIND of thing — a run-local grouping key that an
#: overlay maps to a canonical identity — so one join serves both, and the provenance-rank
#: rule has one implementation rather than one per modality.
DEFAULT_JOIN_KEY = "clusterId"
DEFAULT_NAMESPACE = "appearances.people"


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Join the identity overlays onto the appearance rows and write the lane artifact.

    Returns:
        NodeOutput with ``segments`` (the artifact reference for
        ``update-asset-metadata``'s ``itemsSourceUri``), ``segments_namespace``,
        ``row_count``, ``identified_count`` and ``unidentified_count``.

    Raises:
        ValueError: no appearances artifact, or a map manifest whose chunk outputs are
            missing.
    """
    log = ctx.logger or logger
    config = ctx.config or {}
    data = inputs.data or {}

    source_rows = _inline_rows(config, data)
    appearances_ref = (
        None
        if source_rows is not None
        else _resolve_reference(
            config.get("appearancesArtifact") or data.get("appearances"),
            what="appearances artifact (face-name's output)",
        )
    )
    overlay_refs = _overlay_references(ctx, config, data)
    asset_id = _asset_id(config, data)
    join_key = str(config.get("joinKey") or DEFAULT_JOIN_KEY)
    namespace = str(config.get("segmentsNamespace") or DEFAULT_NAMESPACE)

    overlays = _merge_overlays(ctx, overlay_refs)

    rows: list[dict[str, Any]] = []
    identified = 0
    incoming = (
        source_rows if source_rows is not None else read_artifact(ctx.s3.client, appearances_ref)
    )
    for row in incoming:
        joined, was_identified = _identify_row(row, overlays, join_key=join_key)
        rows.append(joined)
        identified += int(was_identified)

    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="segments",
        items=rows,
        producer={
            "node_id": ctx.node_id,
            "version": ctx.version,
            "asset_id": asset_id,
            "overlay_count": len(overlay_refs),
            "join_key": join_key,
            "segments_namespace": namespace,
        },
    )

    log.info(
        JOURNAL_APPEARANCES_IDENTIFIED,
        extra={
            "journal_event": JOURNAL_APPEARANCES_IDENTIFIED,
            "asset_id": asset_id,
            "join_key": join_key,
            "segments_namespace": namespace,
            "row_count": len(rows),
            "identified_count": identified,
            "unidentified_count": len(rows) - identified,
            "overlay_artifacts": len(overlay_refs),
            "distinct_people": len({entry["person_id"] for entry in overlays.values()}),
            "segments_artifact": reference.uri,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "segments": reference.to_payload()["artifact"],
            "segments_namespace": namespace,
            "row_count": len(rows),
            "identified_count": identified,
            "unidentified_count": len(rows) - identified,
        }
    )


# ---------------------------------------------------------------------------
# The join — pure, so the precedence rule is testable without S3
# ---------------------------------------------------------------------------


def merge_overlay_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Fold overlay rows into one binding per cluster, highest authority winning.

    Ranked rather than last-write-wins because in the review-gated pipeline a machine
    overlay and a reviewer's overlay can both name the same cluster, and which arrives
    second is an accident of wiring. Ranking makes "automation never overwrites a person"
    a property of this function instead of a property of the graph.

    Ties keep the FIRST row. Two overlays of equal authority naming one cluster with
    different people is a contradiction upstream, and picking the later one would hide it
    behind whichever artifact happened to be listed last.
    """
    merged: dict[str, dict[str, Any]] = {}
    for row in rows:
        cluster_id = str(row.get("cluster_id") or "")
        person_id = str(row.get("person_id") or "")
        if not cluster_id or not person_id:
            # An overlay row naming no person is what `reject_not_person` produces — it is
            # a real outcome and it must NOT bind anything.
            continue
        candidate = {
            "person_id": person_id,
            "name_source": str(row.get("name_source") or ""),
            "rank": NAME_SOURCE_RANK.get(str(row.get("name_source") or ""), UNKNOWN_RANK),
        }
        held = merged.get(cluster_id)
        if held is None or candidate["rank"] > held["rank"]:
            merged[cluster_id] = candidate
    return merged


def _identify_row(
    row: dict[str, Any], overlays: dict[str, dict[str, Any]], *, join_key: str = DEFAULT_JOIN_KEY
) -> tuple[dict[str, Any], bool]:
    """One lane row with ``personId``/``nameSource`` filled in, if it has a binding.

    ``join_key`` is the payload field holding the run-local grouping key — ``clusterId`` on
    ``appearances.people``, ``speaker`` on ``audio.speaker-turns``.

    The row is copied rather than mutated: the source artifact is also the evidence a later
    re-run reads, and a node that edited it in place would make the join non-repeatable.
    """
    payload = dict(row.get("payload") or {})
    group_id = str(payload.get(join_key) or "")
    binding = overlays.get(group_id)
    if binding is None:
        # No personId key at all — absent, not null. That is face-name's rule and the
        # schema's: the field is absent-or-a-real-id.
        return {**row, "payload": payload}, False

    payload["personId"] = binding["person_id"]
    if binding["name_source"]:
        # Overwrites the producer's own `celebrity_vote`/`none` deliberately: that records
        # how a NAME was guessed, while this records how the row was bound to a canonical
        # identity, and the binding is the stronger statement. The guess itself survives
        # beside it (`celebrityVote`, `label`), so nothing is lost.
        payload["nameSource"] = binding["name_source"]
    return {**row, "payload": payload}, True


def _merge_overlays(
    ctx: NodeContext, references: list[ArtifactReference]
) -> dict[str, dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for reference in references:
        rows.extend(read_artifact(ctx.s3.client, reference))
    return merge_overlay_rows(rows)


# ---------------------------------------------------------------------------
# Input resolution
# ---------------------------------------------------------------------------


def _overlay_references(
    ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]
) -> list[ArtifactReference]:
    """Every identity overlay to apply, from whichever wiring the pipeline used.

    Three shapes, because the three identity writers are reached three different ways:

    * ``overlayArtifacts`` — an explicit list, for a graph that names them.
    * ``mapManifestUri`` — the fan-out case. ``map-items`` keeps per-chunk outputs OUT of
      its own output (its ``concat`` reduce reads keys the resolvers do not emit), so the
      manifest is the only route to them. Same mechanism ``face-track`` uses.
    * a single overlay on the upstream output — the un-fanned-out case, which is what the
      review-gated pipeline produces.

    **An empty set is allowed and is not an error.** An asset whose faces all appeared once,
    or a deployment with suggestion off, legitimately resolves nobody — and the right
    outcome is the appearances lane written with no ``personId``, not a failed run. Refusing
    here would make "nobody was identified" indistinguishable from a broken wire, and the
    lane is useful either way.
    """
    explicit = config.get("overlayArtifacts")
    if isinstance(explicit, list) and explicit:
        return [_resolve_reference(entry, what="overlay artifact") for entry in explicit]

    manifest_uri = str(config.get("mapManifestUri") or data.get("manifest_uri") or "")
    if manifest_uri:
        return _chunk_overlays(ctx, manifest_uri)

    for source in (
        config.get("identityOverlay"),
        data.get("resolutions"),
        data.get("identity_overlay"),
    ):
        if source:
            return [_resolve_reference(source, what="overlay artifact")]
    return []


def _chunk_overlays(ctx: NodeContext, manifest_uri: str) -> list[ArtifactReference]:
    """The overlay each map chunk produced, from the manifest's chunk list.

    A chunk whose output document is missing RAISES. Under the default ``fail_fast`` policy
    map-items already failed the run if a chunk failed, so a missing output means the
    manifest and the map run disagree — and skipping it would publish a lane in which a
    whole group of people is silently unnamed, which is the failure this node exists to
    prevent rather than to cause.
    """
    manifest = ctx.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks") if isinstance(manifest, dict) else None
    if not isinstance(chunks, list) or not chunks:
        # Distinct from "nobody was identified": a manifest with no chunks means the map
        # never ran, which is a wiring fault.
        raise ValueError(
            f"map manifest {manifest_uri} lists no chunks; the fan-out over the resolve "
            "plan produced nothing, which is a broken wire rather than an asset in which "
            "nobody was identified"
        )

    references: list[ArtifactReference] = []
    for chunk in sorted(chunks, key=lambda entry: int(entry.get("index") or 0)):
        output_uri = str(chunk.get("output_uri") or "")
        if not output_uri:
            raise ValueError(
                f"map manifest {manifest_uri} chunk {chunk.get('index')} names no output "
                "document"
            )
        try:
            document = ctx.s3.get_json(output_uri)
        except Exception as exc:
            raise ValueError(
                f"map chunk {chunk.get('index')} has no output at {output_uri}: that "
                "group's identity bindings are missing, and continuing would publish a "
                f"lane in which those people are silently unnamed ({exc})"
            ) from exc
        payload = document.get("data") if isinstance(document, dict) else None
        if not isinstance(payload, dict):
            raise ValueError(
                f"map chunk output {output_uri} carries no 'data' envelope; a node output "
                "document is always {data, source_instance_id, ...}"
            )
        overlay = payload.get("resolutions") or payload.get("identity_overlay")
        if overlay:
            references.append(_resolve_reference(overlay, what="overlay artifact"))
    return references


def _inline_rows(config: dict[str, Any], data: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Rows carried inline, or None when they arrive as an artifact.

    The face lane always writes an artifact — `face-name` produces thousands of rows and a
    Step Functions payload caps at 256 KB. The VOICE lane does not: `transcribe-audio`
    emits its cues inline on the node output, so requiring an artifact would mean inserting
    a node whose only job was to write one.

    Presence, not truthiness: an empty list is a legitimate answer (an asset with no cues)
    and must not fall through to the artifact path, which would then fail for a missing
    reference and report the wrong cause.
    """
    for source in (config.get("appearances"), data.get("segments")):
        if isinstance(source, list):
            return [row for row in source if isinstance(row, dict)]
    return None


def _asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    asset_id = config.get("assetId") or data.get("asset_id")
    if not asset_id:
        raise ValueError(
            "appearance-identify: missing asset_id — provide 'assetId' in config or wire "
            "an upstream output that carries it"
        )
    return str(asset_id)


def _resolve_reference(value: Any, *, what: str) -> ArtifactReference:
    if isinstance(value, ArtifactReference):
        return value
    if isinstance(value, dict):
        return ArtifactReference.from_payload(value)
    if isinstance(value, str) and value.strip():
        return ArtifactReference(uri=value.strip())
    raise ValueError(
        f"appearance-identify: a {what} is required (the {{uri, sha256, ...}} block or a "
        f"manifest s3:// URI); got {type(value).__name__}"
    )
