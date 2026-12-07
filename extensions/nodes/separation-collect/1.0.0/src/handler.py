"""Collect a completed source-separation job.

Runs after ``wait-for-async-job`` resumes the execution. Reads the job's result
manifest and turns it into two things the rest of the pipeline consumes:

* ``stem_items`` — one entry per region×stem, each carrying the source URI,
  purpose and technical block a downstream ``map-items`` → ``s3-copy`` →
  ``representation-register`` chain needs. This node deliberately **copies
  nothing and registers nothing**: the established pattern (see
  ``mediaconvert-proxy-finalize``) is that a producer emits locations, an
  explicit ``s3-copy`` step moves the bytes into the managed Derived bucket, and
  ``representation-register`` records the representation. Keeping that split
  means every byte movement and every metadata write stays visible in the DAG
 instead of hiding inside a collector.
* ``vocal_stems`` — the per-region vocal URIs the lyrics path transcribes, with
  their asset-relative offsets so cues can be rebased to asset time.

**Region offsets are the load-bearing detail.** The serving container crops to
the detected music regions, so a stem's own timeline starts at zero while the
music it came from starts somewhere else in the asset. Every emitted item
carries ``region_start_ms``; dropping it would put every lyric cue and every
structure boundary at the wrong place in a multi-song asset.

**Producer-aware (1.1.0).** The manifest may name its ``producer`` (``audioshake``;
absent for the internal Demucs endpoint). The producer and the job id ride every stem
item, and speaker tracks (``speaker_01`` …) are marked ``runScoped``, so
``stem-register`` 1.1.0 can give two producers' stems of one asset different
identities instead of versioning one over the other (design F5). An item without a
producer is exactly what 1.0.0 emitted apart from those three keys, so Demucs stems
keep their representation ids.

**Partial results are visible (1.1.0).** A provider job succeeds when at least one
target completed; the targets that failed are listed in ``missing_stems`` and
journalled as ``SEPARATION_TARGETS_FAILED``. A consumer that needs a particular stem
fails there, naming it, instead of reading its absence as "this asset has no vocals".

A skipped upstream (no music detected) yields empty lists and
``status="skipped"``, so the map fan-out iterates nothing and the register step
no-ops.

"""

from __future__ import annotations

import logging
import os
import re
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
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = [
    "STEM_PURPOSE",
    "diarization_from_manifest",
    "handler",
    "is_run_scoped_stem",
    "manifest_producer",
    "missing_stems_from_manifest",
    "resolve_job_id",
    "stem_items_from_manifest",
]

logger = logging.getLogger(__name__)

#: The representation purpose every separated stem carries.
#:
#: The Asset Service purpose vocabulary is a CLOSED registry
#: (`assets/domain/purposes.py`) validated at the boundary, and ``stem/audio`` —
#: "One separated audio track" — is its only stem subtype. Every stem therefore
#: registers under the same purpose, and the thing that tells vocals from drums is
#: the ROLE (`rep_identity.stem_role`) plus the filename, not the purpose.
#:
#: That split is deliberate rather than a limitation: a representation id is derived
#: from the role, so pinning identity to the purpose would have re-addressed every
#: representation the next time the vocabulary was re-spelled (see the note at the
#: top of `medialake_node_core/rep_identity.py`). Purpose was never a unique key
#: here anyway — one asset can carry many stem representations, which is why
#: playback hands over an exact representation/component/URI instead of re-resolving
#: by purpose.
STEM_PURPOSE: str = "stem/audio"

#: What a producer may call itself. The producer becomes part of every stem's role (and
#: so of its representation id), so it is held to the same token shape as a stem id: a
#: ``.`` or ``:`` in it would make ``{producer}.{stem}`` ambiguous, and a path or prose
#: has no business in an identity.
_PRODUCER = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")

#: Speaker tracks of a ``multi_voice`` target (``speaker_01``, ``speaker_02`` …).
#: AudioShake numbers speakers per TASK, so ``speaker_01`` of one run and ``speaker_01``
#: of the next need not be the same person; such a stem is identified per job.
_RUN_SCOPED_STEM = re.compile(r"speaker_[0-9]+")

#: The per-target status a provider reports for a target that produced nothing.
_TARGET_FAILED = "error"


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _clean_ref(value: Any) -> str | None:
    """A configured id, or ``None`` when absent or left as an unsubstituted template.

    An unresolved ``{{nodes.x.output.y}}`` is treated as absent rather than raised,
    unlike ``assetId``: without an asset there is nothing to register at all, whereas
    without lineage the stems still register and the registering node warns. Passing the
    literal template through would be worse than either — it would record a
    representation whose parent is the string ``"{{nodes...}}"``.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or "{{" in text:
        return None
    return text


def resolve_job_id(data: dict[str, Any]) -> str | None:
    """The job id from a resumed ``wait-for-async-job`` payload.

    Returns ``None`` for a skipped upstream — the caller distinguishes "nothing
    ran" from "something ran and we cannot find it", because the first is a
    normal outcome and the second is a wiring fault.
    """
    handle = _as_record(data.get("job_handle"))
    job_id = handle.get("job_id") or handle.get("jobId")
    return job_id if isinstance(job_id, str) and job_id else None


def manifest_producer(manifest: dict[str, Any]) -> str | None:
    """The manifest's ``producer``, lower-cased, or ``None`` when it names none.

    Absent, null and blank all mean "no producer" — the internal Demucs endpoint writes
    no such field, and its stems must keep the identities 1.0.0 gave them.

    A producer that is present but unusable is REFUSED rather than treated as absent.
    Dropping it would register a provider's stems under the unqualified roles Demucs
    owns, so they would version over the Demucs stems of the same asset — the overwrite
    producer qualification exists to prevent — and nothing downstream would notice.

    Raises:
        ValueError: ``producer`` is not a string, or not a 1-64 character token of
            a-z, 0-9, ``_`` and ``-``.
    """
    value = manifest.get("producer")
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(
            f"separation manifest producer must be a string; got {type(value).__name__} {value!r}"
        )
    producer = value.strip().lower()
    if not producer:
        return None
    if not _PRODUCER.fullmatch(producer):
        raise ValueError(
            f"separation manifest producer {value!r} is not a producer token (1-64 "
            "characters of a-z, 0-9, '_' and '-'); it would become part of every stem's "
            "representation identity"
        )
    return producer


def is_run_scoped_stem(stem_name: str) -> bool:
    """Whether a stem is identified per job rather than per asset (a speaker track)."""
    return bool(_RUN_SCOPED_STEM.fullmatch(stem_name.strip().lower()))


def _region_indices(regions: list[Any]) -> list[int]:
    """The identity index of each region: its declared ``index``, else its position.

    1.0.0 numbered regions by list position, which is all a Demucs manifest offers. A
    manifest that numbers its regions (``regions[].index`` — AudioShake runs one task per
    region keyed by it, and ``targets[].regionIndex`` refers to it) is taken at its word,
    so a stem's identity does not depend on the order the writer listed the regions in.
    The declared numbering is used only when EVERY region carries a distinct
    non-negative integer; a partial or duplicated numbering cannot carry identity, and
    position is what 1.0.0 used.
    """
    declared = [_as_record(region).get("index") for region in regions]
    usable = all(
        isinstance(index, int) and not isinstance(index, bool) and index >= 0 for index in declared
    )
    if usable and len(set(declared)) == len(declared):
        return declared
    return list(range(len(regions)))


def stem_items_from_manifest(
    manifest: dict[str, Any],
    *,
    asset_id: str,
    model_version: str | None = None,
    derived_from_representation_id: str | None = None,
    job_id: str | None = None,
) -> list[dict[str, Any]]:
    """Flatten a separation result manifest into per-region, per-stem items.

    One item per region×stem, each a complete instruction for the copy+register
    chain. Every stem carries the same ``stem/audio`` purpose (the registry's only
    stem subtype); the stem name rides along in ``stem`` and in the role the
    registering node derives, so an unknown stem name from a model variant that adds
    guitar/piano still surfaces rather than being silently lost.

    Every item also carries ``producer`` (the manifest's, ``None`` for Demucs),
    ``jobId`` and ``runScoped`` — the inputs ``stem-register`` 1.1.0 builds the role
    from. ``technical`` gains ``separation_producer``, ``separation_target`` and
    ``speaker_label`` only when the manifest reports them, so a Demucs stem's technical
    block is exactly 1.0.0's.

    ``derived_from_representation_id`` is stamped onto every item as ``derivedFrom``.
    It is carried IN the item rather than configured on the registering node because
    that node runs as a ``map-items`` processor, and inside a Map the compiler's
    ``ItemSelector`` exposes only ``{chunk_index, context, map}`` — ``$.nodes`` is out of
    scope there, so a ``{{nodes.*}}`` reference cannot resolve. This node is an ordinary
    DAG node, so it resolves the reference and passes the answer along.

    Raises:
        ValueError: The manifest names an unusable ``producer`` (see
            :func:`manifest_producer`).
    """
    items: list[dict[str, Any]] = []
    regions = manifest.get("regions")
    if not isinstance(regions, list):
        return items

    sample_rate = manifest.get("sampleRate")
    model_name = manifest.get("model")
    producer = manifest_producer(manifest)

    for index, region_entry in zip(_region_indices(regions), regions, strict=True):
        region = _as_record(region_entry)
        start_ms = region.get("startMs")
        end_ms = region.get("endMs")
        stems = _as_record(region.get("stems"))
        for stem_name, stem_entry in sorted(stems.items()):
            stem = _as_record(stem_entry)
            uri = stem.get("uri")
            if not isinstance(uri, str) or not uri.startswith("s3://"):
                # A stem without a usable URI is not registerable. Skipped with a
                # counter rather than raised: one bad entry in a twelve-stem
                # manifest should not discard the other eleven.
                continue
            purpose = STEM_PURPOSE
            technical: dict[str, Any] = {
                "mediaType": "audio",
                "stem": stem_name,
                "regionIndex": index,
            }
            if isinstance(sample_rate, int):
                technical["sample_rate"] = sample_rate
            if isinstance(stem.get("sizeBytes"), int):
                technical["size_bytes"] = stem["sizeBytes"]
            if isinstance(stem.get("sha256"), str):
                technical["sha256"] = stem["sha256"]
            if isinstance(start_ms, int) and isinstance(end_ms, int):
                technical["region_start_ms"] = start_ms
                technical["region_end_ms"] = end_ms
            if model_name:
                technical["separation_model"] = model_name
            if model_version:
                technical["separation_model_version"] = model_version
            if producer:
                technical["separation_producer"] = producer
            # The provider target that produced this stem: `multi_voice` for
            # `speaker_01`, `drum_kit` for `kick`. It is how a reader tells a
            # stem from the separation that made it when the two names differ.
            target = stem.get("target")
            if isinstance(target, str) and target.strip():
                technical["separation_target"] = target.strip()
            speaker = stem.get("speaker")
            if isinstance(speaker, str) and speaker.strip():
                technical["speaker_label"] = speaker.strip()

            items.append(
                {
                    "assetId": asset_id,
                    "sourceUri": uri,
                    "destinationPlane": "managed",
                    "purpose": purpose,
                    "stem": stem_name,
                    "regionIndex": index,
                    "region_start_ms": start_ms,
                    "region_end_ms": end_ms,
                    "technical": technical,
                    # Identity inputs for stem-register 1.1.0. Present on every item —
                    # null producer included — so the item says outright which
                    # identity it gets: no producer means the 1.0.0 role.
                    "producer": producer,
                    "jobId": job_id,
                    "runScoped": is_run_scoped_stem(stem_name),
                    # Omitted entirely rather than set to None when unknown: the
                    # registering node treats a falsy value as "no lineage" and warns, and
                    # a key present-but-null would read as a deliberate empty parent.
                    **(
                        {"derivedFrom": {"representationId": derived_from_representation_id}}
                        if derived_from_representation_id
                        else {}
                    ),
                }
            )
    return items


def missing_stems_from_manifest(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """The provider targets that failed, as ``{model, regionIndex, error}``.

    A provider job succeeds when at least one target completed, so a succeeded job can
    still lack stems that were asked for. Only ``status == "error"`` counts: the job is
    terminal, so no target is still processing. Empty when every target completed and
    when the manifest has no ``targets`` at all (the internal Demucs endpoint reports
    none). Malformed entries are skipped, matching how a malformed stem is skipped.
    """
    targets = manifest.get("targets")
    if not isinstance(targets, list):
        return []
    missing: list[dict[str, Any]] = []
    for entry in targets:
        target = _as_record(entry)
        if target.get("status") != _TARGET_FAILED:
            continue
        missing.append(
            {
                "model": target.get("model"),
                "regionIndex": target.get("regionIndex"),
                "error": target.get("error"),
            }
        )
    return missing


def diarization_from_manifest(manifest: dict[str, Any]) -> dict[str, Any] | None:
    """The first region's ``diarization`` block, or ``None`` when it has none.

    Returned with the region it describes — ``regionIndex``, ``region_start_ms`` and
    ``region_end_ms`` — because its segment times are relative to that region's audio,
    exactly like a stem's timeline. "First" is the first region listed, the same region
    ``primary_vocal_uri`` comes from; a multi-region asset's other blocks stay in the
    manifest at ``stems_manifest_uri``.
    """
    regions = manifest.get("regions")
    if not isinstance(regions, list) or not regions:
        return None
    region = _as_record(regions[0])
    block = region.get("diarization")
    if not isinstance(block, dict):
        return None
    return {
        **block,
        "regionIndex": _region_indices(regions)[0],
        "region_start_ms": region.get("startMs"),
        "region_end_ms": region.get("endMs"),
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Read the finished separation job and emit copy/register instructions."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    handle_meta = _as_record(_as_record(data.get("job_handle")).get("metadata"))

    asset_id = (
        (config.get("assetId") or "").strip() or data.get("asset_id") or handle_meta.get("asset_id")
    )
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.assetId or place this "
            "node after separate-stems-submit."
        )

    job_id = resolve_job_id(data)
    if job_id is None:
        # The submit step skipped (no music). Empty lists mean the map fan-out
        # iterates nothing and registration no-ops.
        log.info(
            "SEPARATION_COLLECT_SKIPPED",
            extra={
                "journal_event": "SEPARATION_COLLECT_SKIPPED",
                "reason": "no_upstream_job",
                "asset_id": asset_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "asset_id": asset_id,
                "stem_items": [],
                "vocal_stems": [],
                # Present and null on the skip path too. Every key the success path
                # emits has to exist here or a downstream `{{nodes...}}` reference
                # resolves to the LITERAL placeholder string, which a consumer then
                # treats as a URI.
                "primary_vocal_uri": None,
                "primary_vocal_region_start_ms": None,
                "vocal_stem_count": 0,
                "stems_manifest_uri": None,
                # 1.0.0 emitted `separation` on success only, breaking the rule above
                # for one key. Null here closes that.
                "separation": None,
                "missing_stems": [],
                "diarization": None,
                "skipped": {
                    "reason": "no_upstream_job",
                    "detail": (
                        "Separation was skipped upstream (no music detected), so "
                        "there is no result to collect."
                    ),
                },
            },
            status="skipped",
        )

    job = ctx.models.get_job(job_id)
    status = job.get("status")
    if status != "succeeded":
        # The router only resumes on a terminal event, so a non-succeeded status
        # here means the job failed — surface it rather than emitting an empty
        # result that reads downstream as "this asset has no music".
        raise RuntimeError(
            f"Separation job {job_id} is '{status}', not 'succeeded': "
            f"{job.get('error') or job.get('result')}"
        )

    result = _as_record(job.get("result"))
    result_uri = result.get("resultUri")
    if not isinstance(result_uri, str) or not result_uri.startswith("s3://"):
        raise RuntimeError(
            f"Separation job {job_id} succeeded without an S3 resultUri "
            f"(result keys: {sorted(result)})."
        )

    manifest = ctx.s3.get_json(result_uri)
    provenance = _as_record(manifest.get("provenance"))
    producer = manifest_producer(manifest)
    items = stem_items_from_manifest(
        manifest,
        asset_id=asset_id,
        model_version=provenance.get("modelVersion"),
        derived_from_representation_id=_clean_ref(config.get("derivedFromRepresentationId")),
        job_id=job_id,
    )
    missing_stems = missing_stems_from_manifest(manifest)
    diarization = diarization_from_manifest(manifest)

    if missing_stems:
        # A warning, not a failure: the job succeeded with what it could produce, and
        # the stems that did separate are worth registering. The consumer that needs a
        # missing stem is the one that fails, naming it.
        log.warning(
            "SEPARATION_TARGETS_FAILED",
            extra={
                "journal_event": "SEPARATION_TARGETS_FAILED",
                "asset_id": asset_id,
                "job_id": job_id,
                "producer": producer,
                "failed_target_count": len(missing_stems),
                "missing_stems": missing_stems,
                "result_uri": result_uri,
                "correlation_id": ctx.correlation_id,
            },
        )

    # The vocal stems the lyrics path reads, with their offsets so region-relative
    # cues can be rebased to asset time.
    vocal_stems = [
        {
            "uri": item["sourceUri"],
            "regionIndex": item["regionIndex"],
            "region_start_ms": item["region_start_ms"],
            "region_end_ms": item["region_end_ms"],
        }
        for item in items
        if item["stem"] in ("vocals",)
    ]

    log.info(
        "SEPARATION_COLLECTED",
        extra={
            "journal_event": "SEPARATION_COLLECTED",
            "asset_id": asset_id,
            "job_id": job_id,
            "producer": producer,
            "stem_item_count": len(items),
            "vocal_stem_count": len(vocal_stems),
            "missing_stem_count": len(missing_stems),
            "has_diarization": diarization is not None,
            "result_uri": result_uri,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "stem_items": items,
            "vocal_stems": vocal_stems,
            # The first vocal stem as a SCALAR, because a pipeline template cannot
            # reach inside a list: the `{{nodes.x.output.path}}` resolver walks dicts
            # only and its own pattern forbids `[0]`, so `vocal_stems` — the field
            # documented as what the lyrics path transcribes — is unreferenceable from
            # a template without this. That is why lyrics were wired to the full-mix
            # ASR derivative instead, which is the wrong audio for a Whisper model.
            #
            # The offset travels with it. A stem's own timeline starts at zero while
            # the music it came from starts somewhere else in the asset, so whoever
            # transcribes this must rebase by exactly this number or every cue lands
            # in the wrong place.
            #
            # "primary" is honest about the limitation: on a multi-region asset this is
            # the FIRST region only, and a full multi-region lyrics path still needs
            # the list. Single-region is the common case and the one this unblocks.
            "primary_vocal_uri": vocal_stems[0]["uri"] if vocal_stems else None,
            "primary_vocal_region_start_ms": (
                vocal_stems[0]["region_start_ms"] if vocal_stems else None
            ),
            "vocal_stem_count": len(vocal_stems),
            # Passed to the structure analyzer so All-In-One reuses these stems
            # instead of demixing again — Demucs is the dominant cost in the
            # pipeline, so this is a v1 requirement rather than an optimization.
            "stems_manifest_uri": result_uri,
            "separation": {
                "resultUri": result_uri,
                "model": manifest.get("model"),
                "modelVersion": provenance.get("modelVersion"),
                "regionCount": len(manifest.get("regions") or []),
            },
            "missing_stems": missing_stems,
            "diarization": diarization,
        }
    )
