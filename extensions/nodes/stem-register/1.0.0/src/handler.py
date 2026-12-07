"""Copy one separation stem into the managed plane and register it.

Runs as the ``map-items`` processor over ``separation-collect``'s ``stem_items`` — one
stem per invocation — and does the two things that turn a model output sitting in the
pipeline bucket into something the catalog can serve: move the bytes into the Derived
plane under an identity-addressed representation prefix, then register a derived
representation carrying the stem's purpose, technical block and lineage.

WHY THIS NODE EXISTS RATHER THAN s3-copy → representation-register
-----------------------------------------------------------------
That pair is what the workplan named, and it cannot run under a Map. Three independent
reasons, each sufficient:

* Neither declares ``write_scope``. Map processor eligibility fails CLOSED —
  undeclared means ``shared_resource``, which is rejected at deploy — so a Map naming
  either as its processor does not compile.
* Both read ``assetId`` and ``sourceUri`` from their own configuration, which is static
  per canvas instance. A fan-out needs those values to differ per item.
* A Map processor's configuration cannot carry a runtime ``{{nodes.*}}`` reference to
  supply them either: the compiler's ``ItemSelector`` threads only
  ``{chunk_index, context, map}`` into the iterator, so ``$.nodes`` is not in scope
  inside a Map at all.

So this node takes every per-stem value from the CHUNK ITEM instead of from
configuration. That is not a workaround, it is what makes the fan-out safe: each
invocation derives its own ``rep-*`` prefix and writes only there, so ``item_isolated``
is a property of the data rather than a promise in a manifest.

The alternative considered and rejected was making ``s3-copy`` and
``representation-register`` chunk-aware and Map-eligible. Both are used by the default
video pipeline and several persona pipelines; teaching two shared nodes a second input
convention to serve one feature is a wider blast radius than adding one node that reads
the item.

LINEAGE RIDES IN THE ITEM
-------------------------
``derivedFrom`` is stamped by ``separation-collect`` (which, being an ordinary node, CAN
resolve ``{{nodes.register_master.output.representation_id}}``) for exactly the
``$.nodes``-not-in-scope reason above. If it is absent the stem still registers, with a
warning: an unparented representation is recoverable, a lost stem is not.

PRODUCER-QUALIFIED IDENTITY (1.1.0, design F5)
----------------------------------------------
Two providers' separations of one asset are different essences: AudioShake's vocals are
not a newer version of Demucs' vocals, and versioning one over the other would mark a
valid result as superseded. So an item that names its ``producer`` (stamped by
``separation-collect`` 1.1.0 from the manifest) registers under a producer-qualified role,
``stem:{producer}.{stem}:r{region}``.

A speaker track is also scoped to its JOB. AudioShake numbers the speakers of a
``multi_voice`` target per task, so ``speaker_01`` of a re-run need not be the same
person, and an identity shared across runs would version one voice over another's. An
item with ``runScoped: true`` and a ``jobId`` therefore registers as
``stem:{producer}.{stem}.{jobId}:r{region}``.

An item WITHOUT a producer — every internal Demucs separation — keeps exactly the 1.0.0
role, ``stem:{stem}:r{region}``, so no existing representation id moves.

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
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    node_handler,
    rep_identity,
)

__all__ = ["chunk_item", "derived_key", "handler", "stem_filename", "stem_role_for"]

logger = logging.getLogger(__name__)

#: Default content type. The separation container writes WAV, and WAV is what the
#: structure and lyrics stages read — a lossy stem would reintroduce the quality loss
#: the analysis master exists to avoid.
DEFAULT_CONTENT_TYPE = "audio/wav"
DEFAULT_COMPONENT_FORMAT = "wav"


def chunk_item(data: dict[str, Any]) -> dict[str, Any]:
    """The single stem item in this Map chunk.

    A chunk of more than one is REFUSED rather than partly processed. This node
    registers exactly one representation per invocation, so a chunk of four would
    register the first stem and silently drop three — and the asset would read
    downstream as a track that separated into one stem, which is indistinguishable from
    a model that only produced one.
    """
    items = data.get("items")
    if not isinstance(items, list):
        raise ValueError(
            "stem-register expects a map-items chunk document ({items: [...]}) and got "
            f"keys {sorted(data)!r}. This node is a Map PROCESSOR — place it as "
            "map-items' processor.node_instance_id, not directly in the DAG."
        )
    if len(items) != 1:
        raise ValueError(
            f"this chunk carries {len(items)} stem items; stem-register registers "
            "exactly one representation per invocation, so set the map-items chunking "
            "to {strategy: size, chunk_size: 1} — a larger chunk would register the "
            "first stem and drop the rest"
        )
    item = items[0]
    if not isinstance(item, dict):
        raise ValueError(f"chunk item is {type(item).__name__}, expected an object")
    return item


def stem_filename(stem: str, component_format: str) -> str:
    """Destination filename for a stem.

    Named after the stem rather than left as the source basename so the managed key is
    self-describing: an operator listing the Derived prefix sees ``vocals.wav``, not a
    UUID. The stem name is constrained to the characters a model can produce for a
    source name; anything else would be a key-injection surface via the manifest.
    """
    safe = "".join(char for char in stem.lower() if char.isalnum() or char in "-_")
    if not safe:
        raise ValueError(f"stem name {stem!r} has no usable characters for a filename")
    return f"{safe}.{component_format}"


def _optional_text(item: dict[str, Any], key: str) -> str | None:
    """An optional string field of the stem item, stripped; ``None`` when absent or blank.

    Present-but-not-a-string is refused rather than read as absent. For ``producer``
    absent means "the 1.0.0 role", so a mangled producer silently treated as absent would
    register a provider's stem under the identity a Demucs stem owns and version over it.

    Raises:
        ValueError: The field is present, not null, and not a string.
    """
    value = item.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"stem item {key} must be a string; got {type(value).__name__} {value!r}")
    return value.strip() or None


def stem_role_for(
    stem: str,
    region_index: int,
    *,
    producer: str | None = None,
    job_id: str | None = None,
    run_scoped: bool = False,
) -> str:
    """The role a stem's representation id is derived from.

    * no producer — ``stem:{stem}:r{n}``, the 1.0.0 role, byte for byte, so the internal
      Demucs endpoint's representation ids do not move;
    * a producer — ``stem:{producer}.{stem}:r{n}``, so a second producer's ``vocals``
      is a second representation rather than a new version of the first's;
    * a producer, ``run_scoped`` and a job id — ``stem:{producer}.{stem}.{job_id}:r{n}``,
      for speaker tracks whose numbering is only meaningful within one job.

    ``run_scoped`` without a job id falls back to the producer-qualified role; the caller
    warns, because a re-run will then version over that speaker. ``run_scoped`` without a
    producer changes nothing: the no-producer role is fixed.

    The region index stays part of every form — two regions' stems are different audio.
    """
    if not producer:
        return rep_identity.stem_role(stem, region_index)
    name = f"{producer}.{stem}"
    if run_scoped and job_id:
        name = f"{name}.{job_id}"
    return rep_identity.stem_role(name, region_index)


def derived_key(
    tenant_id: str,
    asset_id: str,
    representation_id: str,
    filename: str,
    content_hash: str = "",
) -> str:
    """Identity-addressed Derived key for one stem.

    The final segment is content-addressed rather than the estate's hardcoded ``v1`` (see
    ``rep_identity.content_segment``). Stems are identity-addressed on (asset, stem,
    region), so a re-separation targets the representation the previous run produced; on a
    fixed key that means overwriting the bytes the current version's record still describes,
    and any version history would point at content that no longer exists.

    This no longer matches ``s3-copy._derived_base_prefix`` exactly, which the previous
    docstring here deliberately mirrored so the plane's key structure stayed predictable for
    anything reading it by convention. That reasoning still holds for producers that cannot
    version — uuid4-addressed ones write a fresh ``representations/{id}/`` prefix per run —
    so they keep ``v1`` and the layout stays predictable where it matters. What changed is
    that this node CAN version, and a predictable key that overwrites its own history is the
    more expensive kind of consistency. Nothing reads these prefixes by convention;
    consumers resolve bytes through the catalog's location rows.
    """
    segment = rep_identity.content_segment(content_hash)
    return (
        f"tenant/{tenant_id}/assets/{asset_id}"
        f"/representations/{representation_id}/{segment}/{filename}"
    )


def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
    if not isinstance(s3_uri, str) or not s3_uri.startswith("s3://"):
        raise ValueError(f"not an s3:// URI: {s3_uri!r}")
    bucket, _, key = s3_uri[5:].partition("/")
    if not bucket or not key:
        raise ValueError(f"invalid S3 URI (empty bucket or key): {s3_uri!r}")
    return bucket, key


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Copy and register this chunk's stem."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    item = chunk_item(data)

    asset_id = str(item.get("assetId") or "").strip()
    source_uri = str(item.get("sourceUri") or "").strip()
    purpose = str(item.get("purpose") or "").strip()
    stem = str(item.get("stem") or "").strip()
    if not asset_id:
        raise ValueError("stem item is missing assetId")
    if not source_uri:
        raise ValueError(f"stem item for {stem or '<unnamed>'} is missing sourceUri")
    if not purpose:
        raise ValueError(f"stem item for {stem or '<unnamed>'} is missing purpose")
    # Required, not defaulted. The stem name is now the ONLY thing that separates one
    # stem representation from another: every stem registers under the same
    # ``stem/audio`` purpose, and the identity is derived from the role built out of
    # this name. Defaulting it would give all four stems one role, one representation
    # id, and four sets of bytes overwriting each other under a catalog entry
    # describing whichever landed first. It used to be recoverable from the purpose
    # (``stem_vocals`` -> ``vocals``); the closed purpose registry no longer encodes it.
    if not stem:
        raise ValueError("stem item is missing stem (the stem name identifies the representation)")

    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise RuntimeError(
            "DERIVED_BUCKET is not configured on this node (ctx.derived_bucket empty); "
            "a managed representation cannot be written to the pipeline bucket"
        )

    src_bucket, src_key = _parse_s3_uri(source_uri)
    component_format = str(config.get("componentFormat") or DEFAULT_COMPONENT_FORMAT)
    content_type = str(config.get("contentType") or DEFAULT_CONTENT_TYPE)

    # Identity-addressed on (asset, stem, region) rather than uuid4. The previous comment
    # here argued for uuid4 because "colliding their ids would have the second silently
    # overwrite the first's bytes under a representation the catalog still describes with
    # the first's technical metadata". That hazard is real but it is not what uuid4 fixed:
    # it bought a fresh representation on EVERY run, so twenty runs left twenty
    # representations of the same stem — measured at 15 per stem and 1.19 GB of
    # byte-identical duplicates on one 2-minute asset, with nothing ever reaching v2
    # because nothing was ever recognised as the same thing twice.
    #
    # What closes the stale-metadata window is the `register_representation` call a few
    # lines below: it re-registers THIS id with the technical block of the bytes just
    # written, so the catalog and the object move together in the same operation. The part
    # of the old reasoning that survives is the region index, which is in the role — two
    # regions' vocals are different audio and must not share an id.
    # Region 0 when absent: a single-region separation is the ordinary case and it must
    # address the same representation every run rather than a different one each time.
    try:
        region_index = int(item.get("regionIndex") or 0)
    except (TypeError, ValueError):
        region_index = 0

    # Producer-qualified when the item names a producer (1.1.0, design F5); exactly the
    # 1.0.0 role otherwise. See the module docstring and `stem_role_for`.
    producer = _optional_text(item, "producer")
    job_id = _optional_text(item, "jobId")
    run_scoped = item.get("runScoped") is True
    role = stem_role_for(
        stem, region_index, producer=producer, job_id=job_id, run_scoped=run_scoped
    )
    if producer and run_scoped and not job_id:
        log.warning(
            "stem-register: run-scoped stem without a jobId — registering under the "
            "producer-qualified role, so a re-run will version over this speaker track. "
            "separation-collect 1.1.0 stamps jobId on every item; check what built this one.",
            extra={
                "asset_id": asset_id,
                "stem": stem,
                "producer": producer,
                "role": role,
                "tenant_id": ctx.tenant_id,
                "correlation_id": ctx.correlation_id,
            },
        )

    representation_id = rep_identity.role_representation_id(ctx.tenant_id, asset_id, role)
    filename = stem_filename(stem, component_format)
    # The stem's own content hash, computed by the separator and carried through by
    # separation-collect. Read here — before the key — because the key is content-addressed.
    # Read rather than recomputed: this node copies bytes server-side and never holds them,
    # so hashing would mean downloading a 21 MB stem to learn what the producer already
    # measured and reported.
    _reported_technical = item.get("technical")
    stem_sha256 = (
        _reported_technical.get("sha256") if isinstance(_reported_technical, dict) else None
    )
    stem_sha256 = stem_sha256 if isinstance(stem_sha256, str) and stem_sha256 else None
    dst_key = derived_key(ctx.tenant_id, asset_id, representation_id, filename, stem_sha256 or "")
    dst_uri = f"s3://{derived_bucket}/{dst_key}"

    log.info(
        "stem-register: copying stem into the managed plane",
        extra={
            "asset_id": asset_id,
            "stem": stem,
            "purpose": purpose,
            "region_index": item.get("regionIndex"),
            "producer": producer,
            "role": role,
            "representation_id": representation_id,
            "source_uri": source_uri,
            "destination_uri": dst_uri,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # Server-side managed copy (auto-multipart): a full-length stem is tens of
    # megabytes, and streaming it through this Lambda would burn memory and time for
    # bytes that never need to be in userspace. Raw client for the same reason s3-copy
    # uses one — the Derived bucket is a legitimate managed-plane write, tenant-scoped
    # by the key, not an execution-prefix write.
    ctx.s3.client.copy(
        {"Bucket": src_bucket, "Key": src_key},
        derived_bucket,
        dst_key,
        ExtraArgs={"ContentType": content_type},
    )

    technical = item.get("technical")
    technical = dict(technical) if isinstance(technical, dict) else {}
    # Recorded so a reader can rebase this stem's timeline without re-reading the
    # separation manifest. separation-collect already puts these in `technical`; they are
    # re-asserted from the item's own fields when absent because they are the one part of
    # a stem's metadata whose loss is silent — a cue at the wrong timestamp still plays.
    for key, value in (
        ("region_start_ms", item.get("region_start_ms")),
        ("region_end_ms", item.get("region_end_ms")),
        ("regionIndex", item.get("regionIndex")),
    ):
        if key not in technical and value is not None:
            technical[key] = value

    derived_from = item.get("derivedFrom")
    if not isinstance(derived_from, dict) or not derived_from:
        derived_from = None
        log.warning(
            "stem-register: no derivedFrom on the stem item — registering without "
            "lineage. Set separation-collect's derivedFromRepresentationId to the "
            "analysis master's representation id to record it.",
            extra={
                "asset_id": asset_id,
                "stem": stem,
                "purpose": purpose,
                "representation_id": representation_id,
                "tenant_id": ctx.tenant_id,
                "correlation_id": ctx.correlation_id,
            },
        )

    size_bytes = technical.get("size_bytes")

    result = ctx.assets.register_representation(
        asset_id,
        purposes=[purpose],
        structure="single_file",
        technical=technical,
        derived_from=derived_from,
        components=[
            {
                "kind": "audio",
                "format": component_format,
                # The separator already reports a SHA-256 per stem and separation-collect
                # carries it through on `technical.sha256`. Forwarding it as the component's
                # content hash is what lets the Asset Service tell "same stem, nothing to
                # do" from "these bytes changed, so this is a new version". Without it every
                # re-registration looks like a change.
                **(
                    {"contentHash": stem_sha256, "checksumAlgorithm": "SHA256"}
                    if stem_sha256
                    else {}
                ),
                "locations": [ctx.assets.location(dst_uri)],
            }
        ],
        produced_by={"kind": "node_run", "nodeRunId": ctx.execution_id or ""},
        representation_id=representation_id,
        size_bytes=size_bytes if isinstance(size_bytes, int) else None,
    )

    registered_id = result.get("representation_id") or representation_id
    log.info(
        "stem-register: registered stem representation",
        extra={
            "asset_id": asset_id,
            "stem": stem,
            "purpose": purpose,
            "representation_id": registered_id,
            "size_bytes": size_bytes,
            # What the Asset Service did, not just that it answered. Stems are
            # identity-addressed, so every re-run re-registers the same representation and
            # this is the only signal distinguishing "re-separated to different audio"
            # (superseded) from "re-ran and nothing moved" (version unchanged). Reading it
            # from a log line is how an operator confirms a pipeline change had an effect.
            "representation_version_id": result.get("version_id"),
            "superseded_from": result.get("superseded_from"),
            "tenant_id": ctx.tenant_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "representation_id": registered_id,
            "purpose": purpose,
            "stem": stem,
            "region_index": item.get("regionIndex"),
            "uri": dst_uri,
            "origin": "managed",
            "size_bytes": size_bytes,
        }
    )
