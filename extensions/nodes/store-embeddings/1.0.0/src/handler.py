"""Store Embeddings node handler (2.1.0) — vectors → per-modality vector index.

2.1.0: SLICE writes (``timeOffsetSeconds``, ``sliceStartSeconds``/``sliceEndSeconds``).
A live producer embeds an asset one window at a time from a staged clip: its vectors are
moved onto the asset timeline, clipped to the window and re-keyed from the placed range
(:func:`_place_vectors`), and the asset's other windows are kept — a slice never runs
``replaceAssetVectors``' delete.

The "vector index node": takes embedding vectors and writes them into the
tenant's vector index for their modality, so semantic search can retrieve them.

Three boundaries are deliberate:

* **Writes go through the Index Service, never to a store directly.** Three
  reasons, all properties of this system rather than preferences. (1) OpenSearch
  fine-grained access control authorizes on the caller's role being mapped into a
  category, and per-pipeline IAM roles are minted at deploy time — their ARNs do
  not exist when FGAC mappings are built, so a node writing directly would need
  FGAC mappings mutated on every pipeline deploy. (2) Dimension, index status and
  tenant validation live in one place instead of being reimplemented per node and
  drifting. (3) Pipelines stay backend-agnostic: flipping an index from S3 Vectors
  to OpenSearch is an index-record change and no pipeline mentions a backend.

* **The index is resolved at run time, from the modality.** Which index holds
  image vectors for a tenant is tenant configuration that can change without
  touching a pipeline. Baking an index id into every pipeline would make that
  configuration change a pipeline migration.

* **Keys are deterministic, and stale vectors are cleared first.** Both backends
  upsert by key, so a same-shape re-embed replaces in place. But segment counts
  change between model versions — a 12-clip video re-embedded as 9 clips would
  leave 3 orphaned clip vectors that keep matching queries — so the asset's
  vectors are deleted before the write unless the author opts out.

* **Clips land in asset time.** ``timeOffsetMs`` moves vectors made from a
  clip of the asset (Streaming Transcode's analysis clips) onto the asset timeline
  before they are keyed, so one run per clip builds one coherent set of segments.
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import UTC, datetime
from typing import Any

# Add src to path for sibling module imports.
sys.path.insert(0, os.path.dirname(__file__))

# Add the node_middleware layer to path when running outside Lambda (tests).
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

from medialake_node_core.errors import (  # noqa: E402
    NodeThrottledError,
    NodeTransientError,
)
from node_middleware import (  # noqa: E402
    ArtifactReference,
    NodeContext,
    NodeInput,
    NodeOutput,
    node_handler,
    read_artifact,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

#: Vectors per Index Service request.
#:
#: The API accepts up to 500 (matching the S3 Vectors ``PutVectors`` cap), but a
#: 1024-dimension float vector serializes to roughly 8–13 KB of JSON, so 500 of
#: them approach 6 MB — uncomfortably close to API Gateway's 10 MB body limit once
#: metadata is added. 200 keeps a batch near 2.5 MB with real headroom, at the cost
#: of one extra call per 200 vectors.
BATCH_SIZE = 200

# ---------------------------------------------------------------------------
# Taxonomy — DUPLICATED from backend/src/indexes/domain/taxonomy.py
# ---------------------------------------------------------------------------
#
# Nodes are independently packaged and get no shared layer, so these two tables
# cannot be imported. They are drift-tested against the canonical module by
# `tests/test_handler.py::TestTaxonomyMatchesTheIndexesService`, which reads
# `taxonomy.py` from the repo and compares — the same discipline the duplicated
# `vector_key` uses.
#
# Why the indirection exists at all: the routing table in this node's config is
# keyed by CANONICAL REPRESENTATION, not by provider option name. A future encoder
# that calls its transcript family something other than `transcription` then needs
# no template edit — only an entry here.

#: Provider option name → canonical representation.
#:
#: ``transcription`` → ``text`` is the one non-identity Marengo mapping and the
#: reason this table is not just a passthrough: the representation is what the
#: vector IS (text derived from audio), not what the provider called the knob.
#:
#: A SUPERSET of the canonical ``REPRESENTATION_BY_MARENGO_OPTION``, deliberately.
#: Marengo is not the only producer that reaches this node — ``shot-detect`` tags its
#: DINOv2 centroids ``shot``, which is not a Marengo family at all. A shot centroid
#: is nonetheless a *visual* representation of video (exactly what the
#: ``video-visual-segment-shot`` index declares), so it maps to ``visual`` rather
#: than being refused. The extras are pinned by name in the drift test so adding one
#: stays a deliberate act.
REPRESENTATION_BY_MARENGO_OPTION: dict[str, str] = {
    "visual": "visual",
    "audio": "audio",
    "transcription": "text",
    "fused": "multimodal",
    # Non-Marengo producers:
    "shot": "visual",
    # `voice-index-write` tags WeSpeaker voiceprints `speaker`, and this is the one
    # extra that is NOT a re-description of an existing space. A speaker encoder keeps
    # timbre and discards content, which is the inverse of `text` and orthogonal to
    # `audio` — so `vidx-audio-speaker-segment` declares `representation: speaker` for
    # it, and matching a voiceprint against a neighbouring space returns confident
    # nonsense rather than a poor result. Mapping it to `audio` would do exactly that.
    "speaker": "speaker",
}

#: Marengo ``embeddingScope`` → canonical granularity.
#:
#: ``whole`` is accepted alongside ``asset`` because the Models Service normalizer
#: emits its own vocabulary (``metadata.scope`` is ``'clip' | 'whole'``) while
#: Marengo's wire field is ``'clip' | 'asset'``. Both reach this node depending on
#: which input path the vectors travelled, and a scope this table does not know is
#: a hard refusal — so omitting either spelling would break one path silently.
GRANULARITY_BY_MARENGO_SCOPE: dict[str, str] = {
    "clip": "segment",
    "asset": "asset",
    "whole": "asset",
}

#: Behaviours for a family with no routing rule.
#:
#: ``fail`` is the default because an arriving family with no rule is data being
#: silently dropped. ``skip`` exists for the deliberate case: request the model
#: default (three families) and route only two.
ON_UNMAPPED = frozenset({"fail", "skip"})


class StoreEmbeddingsError(ValueError):
    """Raised when vectors cannot be stored as given.

    A ``ValueError`` subclass so the middleware classifies it as non-retryable —
    a dimension mismatch or a missing index fails identically on every attempt.
    """


def _indexes_base_url() -> str:
    """Resolve the Index Service base URL injected by the deploy worker."""
    base = (os.environ.get("INDEXES_SERVICE_URL") or "").rstrip("/")
    if not base:
        raise StoreEmbeddingsError(
            "INDEXES_SERVICE_URL is not configured; this node cannot reach the Index "
            "Service to resolve or write a vector index."
        )
    return base


def _api_error(response: Any, action: str) -> str:
    """Extract a readable message from an Index Service error response."""
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - non-JSON error body
        body = {}
    error = body.get("error") if isinstance(body, dict) else None
    message = (error or {}).get("message") if isinstance(error, dict) else None
    code = (error or {}).get("code") if isinstance(error, dict) else None
    detail = message or f"HTTP {getattr(response, 'status_code', 'unknown')}"
    return f"{action} failed: {detail}" + (f" [{code}]" if code else "")


def _raise_for_service_response(response: Any, action: str) -> None:
    """Raise the correctly-classified error for a non-200 Index Service response.

    The split matters because ``StoreEmbeddingsError`` is a ``ValueError`` and
    therefore classifies as ``NodePermanentError`` — right for a dimension
    mismatch or a missing route, which fail identically on every attempt, and
    wrong for a 502/503/504, which is a fact about the service at one moment.
    Collapsing the two is how one overloaded OpenSearch ``_delete_by_query``
    (observed: concurrent embedding stores against a single-node dev domain)
    permanently failed a pipeline execution AFTER the Marengo job had been paid
    for, with Step Functions forbidden from retrying.

    ``ctx.http`` has already exhausted its own in-process 5xx backoff by the time
    a 5xx response is returned here, so classifying transient buys exactly one
    more bounded attempt at the Step Functions tier — the same reasoning as
    ``medialake_node_core.assets``' ``SubjectServiceError``. Both call sites are
    safe to re-run: the pre-write clear is idempotent, and writes upsert by
    deterministic key.
    """
    status = getattr(response, "status_code", 0)
    if status == 200:
        return
    message = _api_error(response, action)
    if status == 429:
        raise NodeThrottledError(message)
    if isinstance(status, int) and status >= 500:
        raise NodeTransientError(message)
    raise StoreEmbeddingsError(message)


def _unwrap(response: Any) -> dict[str, Any]:
    """Unwrap the service's ``{data, meta}`` envelope."""
    body = response.json()
    if isinstance(body, dict) and "data" in body:
        data = body["data"]
        return data if isinstance(data, dict) else {}
    return body if isinstance(body, dict) else {}


# ---------------------------------------------------------------------------
# Input normalization
# ---------------------------------------------------------------------------


def _job_id_from_completion(data: dict[str, Any]) -> str | None:
    """Find the Models Service job id inside a wait-node completion result.

    The completion router builds the resume payload, and its shape has varied
    across the sources it serves, so several nesting levels are checked rather
    than one. Returning ``None`` (not raising) lets the caller distinguish "this
    is not a completion payload" from "this completion payload is malformed".
    """
    for container in (
        data.get("job_handle"),
        data.get("completion_result", {}).get("job_handle")
        if isinstance(data.get("completion_result"), dict)
        else None,
        data,
    ):
        if isinstance(container, dict):
            job_id = container.get("job_id") or container.get("jobId")
            if job_id:
                return str(job_id)
    return None


def _parse_s3_ref(url: str) -> tuple[str, str]:
    """Recover ``(bucket, key)`` from an S3 object URL.

    Fallback for the case where a ``resultRef`` carries only a (presigned) ``url``
    and not the explicit ``bucket``/``key`` fields. Handles the virtual-hosted
    forms ``{bucket}.s3.{region}.amazonaws.com/{key}`` and
    ``{bucket}.s3.amazonaws.com/{key}``, and path-style
    ``s3.{region}.amazonaws.com/{bucket}/{key}``. The query string (presign
    params) is dropped and the key is URL-decoded, since we address the object
    directly rather than replaying the signed URL. Returns ``("", "")`` when the
    URL is not a recognizable S3 location.
    """
    from urllib.parse import unquote, urlsplit  # noqa: PLC0415

    parts = urlsplit(url)
    host = parts.netloc.lower()
    path = parts.path.lstrip("/")
    if not host or not path:
        return "", ""
    key = unquote(path)
    if ".s3." in host or host.endswith(".s3.amazonaws.com") or ".s3-" in host:
        bucket = host.split(".s3", 1)[0]
        if bucket and bucket != host:
            return bucket, key
    if host.startswith("s3.") or host.startswith("s3-"):
        segs = key.split("/", 1)
        if len(segs) == 2:
            return segs[0], segs[1]
    return "", ""


def _read_job_result(ctx: NodeContext, job: dict[str, Any], job_id: str) -> dict[str, Any]:
    """A finished embedding job's result payload, inline or offloaded to S3.

    Under the Models Service's inline limit (256 KB) the job read carries
    ``result`` directly; over it — a long video embeds into a thousand-plus clip
    vectors, easily megabytes (observed: a ~33-min video → 954 vectors → ~7.7 MB;
    8.5 MB seen live on ml2df) — DynamoDB cannot hold the item, so the service
    offloads the payload to S3 and answers with ``resultRef`` and ``result: null``.
    A caller that reads only ``result`` works right up until the video gets long
    enough to matter, then fails with "succeeded but carries no result payload".

    The offloaded object is read DIRECTLY from S3 with the node's own client
    (``ctx.s3.client``), not by fetching a presigned URL: the Models Service
    presigns with its own role and a cross-principal SigV4 presign round-trip is
    fragile (observed HTTP 403/400 in this account), while the node already reads
    its own S3. The current ``resultRef`` carries explicit ``bucket``/``key``, so
    those are used first; ``_parse_s3_ref`` on a ``url`` is a compatibility
    fallback. Requires the node's execution role to hold ``s3:GetObject`` on the
    models async-output bucket.
    """
    result = job.get("result")
    if isinstance(result, dict) and result:
        return result

    ref = job.get("resultRef")
    if not isinstance(ref, dict) or not ref:
        raise StoreEmbeddingsError(
            f"embedding job '{job_id}' succeeded but carries neither an inline "
            f"'result' nor a 'resultRef' (keys: {sorted(job)})."
        )

    bucket = str(ref.get("bucket") or "").strip()
    key = str(ref.get("key") or "").strip()
    if not (bucket and key):
        # Fallback: recover bucket/key from a (presigned) url on the ref.
        bucket, key = _parse_s3_ref(str(ref.get("url") or "").strip())
    if not (bucket and key):
        raise StoreEmbeddingsError(
            f"embedding job '{job_id}' resultRef does not resolve to an S3 object "
            f"(ref keys: {sorted(ref)}); cannot read the offloaded result."
        )

    import json  # noqa: PLC0415 — stdlib, imported where used

    try:
        obj = ctx.s3.client.get_object(Bucket=bucket, Key=key)
        body = json.loads(obj["Body"].read())
    except Exception as exc:  # noqa: BLE001 — surface a permanent, readable error
        raise StoreEmbeddingsError(
            f"embedding job '{job_id}' offloaded result could not be read from "
            f"s3://{bucket}/{key}: {exc}"
        ) from exc
    if not isinstance(body, dict):
        raise StoreEmbeddingsError(
            f"embedding job '{job_id}' offloaded result at s3://{bucket}/{key} "
            "was not a JSON object."
        )
    return body


def _fetch_job_vectors(
    ctx: NodeContext,
    job_id: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read a completed embedding job's vectors from the Models Service.

    Returns:
        ``(vector_entries, provider)`` where ``vector_entries`` are the service's
        raw ``embeddings`` entries.
    """
    job = ctx.models.get_job(job_id)
    status = str(job.get("status") or "").lower()
    if status not in {"succeeded", "completed"}:
        raise StoreEmbeddingsError(
            f"embedding job '{job_id}' is '{status}', not succeeded; nothing to store"
        )

    result = _read_job_result(ctx, job, job_id)

    embeddings = result.get("embeddings")
    if not isinstance(embeddings, list):
        embeddings = []
    provider = result.get("provider") if isinstance(result.get("provider"), dict) else {}
    return embeddings, provider


def _integral(value: Any) -> int | None:
    """Return ``value`` as an int when it is an integral number, else ``None``.

    Clip bounds arrive as JSON numbers. The Models Service normalizes them
    through ``Math.round``, so today they cross the wire as integers — but the
    key rule below is load-bearing enough that it should not depend on that.
    A ``6000.0`` or ``"6000"`` reaching ``isinstance(v, int)`` would be rejected,
    the ``#seg:`` axis would vanish, every clip of one representation would
    collapse onto one key, and the write would fail as "Request must not contain
    duplicate keys" — the exact failure this module documents.

    ``bool`` is excluded deliberately: it is an ``int`` subclass in Python, and a
    ``True`` silently keyed as ``1`` would be worse than a rejection.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        try:
            parsed = float(value)
        except ValueError:
            return None
        return int(parsed) if parsed.is_integer() else None
    return None


def vector_key(
    asset_id: str,
    representation_id: str | None,
    start_ms: Any,
    end_ms: Any,
    embedding_option: Any = None,
) -> str:
    """Build the vector-store key for one embedding.

    THE KEY IS THE IDENTITY OF A VECTOR. Two vectors that are genuinely
    different content must produce different keys, and re-embedding the same
    content must reproduce the same key — that is what makes a re-run overwrite
    in place instead of accumulating near-duplicates.

    Four axes, each appended only when it applies:

    * ``asset_id`` — the subject.
    * ``#rep:`` — which representation was embedded. A proxy and a master are
      different pixels and so different vectors.
    * ``#seg:`` — the clip's time range. Absent for a whole-asset embedding.
    * ``#opt:`` — WHICH EMBEDDING a clip-scoped model returned for that range.
      Marengo returns several per clip (``visual``, ``audio``,
      ``transcription``), all sharing one time range. Omitting this axis made
      every video write collapse onto one key per clip and the Indexes Service
      correctly rejected the batch with "Request must not contain duplicate
      keys" — found live on the first video run. Dropping the duplicates instead
      would have silently discarded the audio vector and made speech
      unsearchable.

    This function is duplicated verbatim in ``generate-embeddings`` and
    ``store-embeddings`` because nodes are independently packaged and share no
    code. The two copies MUST stay byte-identical: the inline path builds keys in
    one and the asynchronous path in the other, and a divergence would make
    switching a pipeline between paths duplicate every vector rather than
    replace it. Their agreement is asserted by a test in each node.
    """
    key = asset_id or "input"
    if representation_id:
        key = f"{key}#rep:{representation_id}"
    start = _integral(start_ms)
    end = _integral(end_ms)
    if start is not None and end is not None:
        key = f"{key}#seg:{start}-{end}"
    option = str(embedding_option or "").strip().lower()
    if option:
        key = f"{key}#opt:{option}"
    return key


def _artifact_reference(config: dict[str, Any], data: dict[str, Any]) -> ArtifactReference | None:
    """Resolve a vectors artifact reference from config, else from the input envelope.

    Config wins so an author can point the node at a specific artifact when the upstream
    envelope carries more than one; otherwise the reference is read off the incoming data
    under the handful of names a producer plausibly uses. `vectors_artifact` is the
    canonical spelling.

    Returns None when there is no reference at all, rather than raising — the caller has
    two other input paths to try, and "no artifact here" is not an error. An empty value
    (``{}``, ``""``) counts as no reference: ``{}`` is the parameter's declared default,
    and deploy writes defaults into the node config, so every pipeline that leaves the
    override unset receives it.

    A value that IS present and cannot be parsed does raise, and so does an unresolved
    ``{{...}}`` template string. Returning None for either would fall through to the
    asynchronous path, find no job, and write zero vectors — a successful run that
    indexed nothing, indistinguishable from a legitimately empty one. That is not
    hypothetical: this function checked only the BARE ``{"uri": ...}`` form while
    ``ArtifactReference.to_payload`` emits the WRAPPED ``{"artifact": {...}}`` block, so
    every artifact handed to it by a producer was silently ignored. With
    ``failOnEmpty: false`` the node then reported success having written nothing, and the
    live run that found it wrote 0 of 15 voiceprints.
    """
    candidates = (
        ("config.vectorsArtifact", config.get("vectorsArtifact")),
        ("vectors_artifact", data.get("vectors_artifact")),
        ("vectorsArtifact", data.get("vectorsArtifact")),
        ("centroids", data.get("centroids")),
        ("embeddings_artifact", data.get("embeddings_artifact")),
    )
    for origin, value in candidates:
        if value is None or value == {} or (isinstance(value, str) and not value.strip()):
            continue
        if isinstance(value, ArtifactReference):
            return value
        if isinstance(value, str):
            if "{{" in value:
                raise StoreEmbeddingsError(
                    f"the artifact reference in {origin} ({value!r}) did not resolve — "
                    "the referenced upstream output was not present. Continuing would "
                    "fall through to the asynchronous path, find no job, and report a "
                    "successful write of zero vectors."
                )
            if value.strip().startswith("s3://"):
                return ArtifactReference(uri=value.strip())
            raise StoreEmbeddingsError(
                f"the artifact reference in {origin} ({value!r}) is neither an s3:// URI "
                "nor a reference payload"
            )
        if isinstance(value, dict):
            # BOTH shapes, and the wrapped one is what a producer actually emits:
            # `to_payload` renders `{"artifact": {...}}`. `from_payload` accepts either,
            # so it is the one that decides — this branch must not pre-filter on a key
            # only the bare form has.
            try:
                return ArtifactReference.from_payload(value)
            except (KeyError, TypeError, ValueError) as exc:
                raise StoreEmbeddingsError(
                    f"the artifact reference in {origin} could not be parsed: {exc}. "
                    f"Expected an s3:// URI or a reference payload; got keys "
                    f"{sorted(value)}."
                ) from exc
    return None


#: Metadata spellings ``_records_from_service_entries`` reads into first-class record
#: fields. Excluded from the ``document_metadata`` passthrough so a vector cannot carry
#: both ``startMs`` and a derived ``start_ms`` that disagree with it.
_CONSUMED_METADATA_KEYS = frozenset(
    {
        "startMs",
        "start_ms",
        "endMs",
        "end_ms",
        "embeddingOption",
        "embedding_option",
        "scope",
        "embeddingScope",
        "embedding_scope",
    }
)

#: Fields THIS NODE owns on the L3 document. A producer's metadata may not set them.
#:
#: ``tenant_id`` is the reason this is a frozenset and not a comment. It is taken from
#: the execution context, and a producer able to overwrite it could write vectors into
#: another tenant's partition of an S3 Vectors index where per-tenant reads are a
#: query-side metadata filter — so the forged tenant would be indistinguishable from a
#: real one at read time. The rest are excluded because this node derives them from the
#: resolved route and the record's own geometry: a producer restating them could make a
#: vector's document disagree with the index it actually landed in.
_RESERVED_DOCUMENT_KEYS = frozenset(
    {
        "tenant_id",
        "asset_id",
        "modality",
        "embedding_representation",
        "embedding_granularity",
        "embedding_dimension",
        "representation_id",
        "status",
        "is_latest_version",
        "indexed_at",
        "start_ms",
        "end_ms",
        "segmentation_method",
        "segmentation_params",
        "model_id",
        "model_version",
    }
)


def _records_from_service_entries(
    entries: list[dict[str, Any]],
    asset_id: str,
    representation_id: str | None,
    *,
    carry_metadata: bool = False,
) -> list[dict[str, Any]]:
    """Build vector records from raw Models Service ``embeddings`` entries.

    Mirrors the key construction in ``generate-embeddings`` so the inline and
    asynchronous paths produce byte-identical keys for the same content. If they
    diverged, switching a pipeline between paths would duplicate every vector
    instead of replacing it.

    ``carry_metadata`` forwards the metadata this function does not itself consume
    under ``document_metadata``, so the write step can put it on the L3 document.
    A producer can know something about a vector that this node cannot re-derive —
    ``voice-index-write`` knows which diarized speaker a voiceprint belongs to —
    and a vector written without it is a vector the query that exists to find it
    cannot filter on. Dropping it silently was the original defect: the write
    succeeded and ``voice-index-match`` then had nothing to match on.

    IT DEFAULTS TO OFF, AND ONLY THE INLINE PATH TURNS IT ON. The OpenSearch
    vector mapping is ``dynamic: "strict"`` (see ``vector_mappings.py``:
    "An undeclared field is a bug, and failing the write is strictly better than
    minting a field nobody queries"), so an undeclared key does not ride along —
    it rejects the whole batch. The artifact and asynchronous rows carry
    PROVIDER-shaped metadata nobody curated against that mapping: ``shot-detect``
    stamps ``shotIndex``/``shotType`` on every centroid, neither of which is a
    declared property, so forwarding them would have broken every shot-centroid
    write to ``video-visual-segment-shot``. The inline path is opted in because its
    producer is a first-party node in this repo whose fields can be checked against
    the target it routes to.
    """
    records: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        vector = entry.get("vector")
        if not isinstance(vector, list) or not vector:
            continue

        metadata = entry.get("metadata") or {}
        start_ms = metadata.get("startMs", metadata.get("start_ms"))
        end_ms = metadata.get("endMs", metadata.get("end_ms"))
        embedding_option = metadata.get("embeddingOption", metadata.get("embedding_option"))
        # Scope travels alongside the option because granularity is READ, not
        # inferred from whether bounds parsed. A clip whose timing failed to parse
        # must not be reclassified as a whole-asset embedding — that would put it in
        # the one index nobody would look in. The Models Service normalizer spells
        # this `scope` (`clip` | `whole`); Marengo's own wire field is
        # `embeddingScope` (`clip` | `asset`). Both are read.
        embedding_scope = metadata.get("scope", metadata.get("embeddingScope"))
        if embedding_scope is None:
            embedding_scope = metadata.get("embedding_scope")

        record: dict[str, Any] = {
            "key": vector_key(asset_id, representation_id, start_ms, end_ms, embedding_option),
            "vector": vector,
            # Coerced through the same helper the key uses, so a vector's
            # metadata can never disagree with its own key's `#seg:` axis.
            "start_ms": _integral(start_ms),
            "end_ms": _integral(end_ms),
            "embedding_option": embedding_option,
            "embedding_scope": embedding_scope,
        }
        if carry_metadata:
            # Everything the four reads above did not consume. Kept as its own
            # field rather than merged here so the write step cannot accidentally
            # let a producer restate something this node derives.
            record["document_metadata"] = {
                key: value
                for key, value in metadata.items()
                if key not in _CONSUMED_METADATA_KEYS and value is not None
            }
        records.append(record)
    return records


def _validated_inline(records: list[Any]) -> list[dict[str, Any]]:
    """Check inline vector records before anything indexes into them.

    The inline path takes ``vectors`` verbatim from the upstream node's payload,
    so a malformed record is possible and reaches this node as data, not as a
    programming error. Indexing ``record["key"]`` on it would raise ``KeyError``,
    which is not a ``ValueError`` — so the middleware would classify it as
    RETRYABLE and re-run the node against the same permanently-broken payload
    until it exhausts its attempts. Rejecting here fails once, with the offending
    position named.
    """
    validated: list[dict[str, Any]] = []
    for position, record in enumerate(records):
        if not isinstance(record, dict):
            raise StoreEmbeddingsError(
                f"vectors[{position}] is {type(record).__name__}, not an object; the upstream "
                "node must emit one record per vector"
            )
        key = str(record.get("key") or "").strip()
        if not key:
            raise StoreEmbeddingsError(
                f"vectors[{position}] has no 'key'. The key is the vector's identity — "
                "without it a re-embed cannot replace this vector and would accumulate "
                "duplicates instead."
            )
        vector = record.get("vector")
        if not isinstance(vector, list) or not vector:
            raise StoreEmbeddingsError(
                f"vectors[{position}] (key '{key}') carries no 'vector' array"
            )
        validated.append(record)
    return validated


def _is_service_entry_shape(records: list[Any]) -> bool:
    """Is this inline list service-entry shaped rather than store-record shaped?

    True only when NO row carries a key and at least one carries a ``metadata``
    object. Both halves matter:

    * "no row carries a key" keeps a mixed list — a producer bug — out of this
      branch, so ``_validated_inline`` can name the position that is missing one
      instead of this node silently rebuilding the keys that were supplied.
    * "at least one has metadata" keeps a list of keyless, metadata-less junk out
      of it too. That is not a service entry, it is an unusable record, and it must
      still reach ``_validated_inline``'s refusal rather than be quietly converted
      into a vector keyed on nothing but the asset.
    """
    if any(str(row.get("key") or "").strip() for row in records if isinstance(row, dict)):
        return False
    return any(isinstance(row, dict) and isinstance(row.get("metadata"), dict) for row in records)


def _collect_input(
    ctx: NodeContext,
    data: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], str, str | None, str, dict[str, Any]]:
    """Normalize any input shape into ``(vectors, asset_id, rep_id, modality, provider)``."""
    config = config or {}
    asset_id = str(data.get("asset_id") or data.get("assetId") or "").strip()
    representation_id = data.get("representation_id") or data.get("representationId")
    representation_id = str(representation_id).strip() if representation_id else None
    modality = str(data.get("modality") or "").strip().lower()

    # Inline path: the embeddings envelope carries vectors directly.
    #
    # Two shapes arrive here, told apart by whether the producer built keys.
    #
    # `generate-embeddings` emits STORE-RECORD rows — `key` plus the flattened
    # `start_ms`/`end_ms`/`embedding_option` it derived while building that key — and
    # those are taken verbatim.
    #
    # A producer that shapes vectors WITHOUT calling the Models Service itself
    # (`voice-index-write`, whose voiceprints come from a preceding node) has no
    # business reimplementing `vector_key`: this module's own contract is that key
    # construction stays in one place, because the first copy to disagree duplicates
    # every vector on a re-run instead of replacing it. Such a producer emits
    # SERVICE-ENTRY rows — `vector` plus a `metadata` object — and the key is built
    # here, from the same function the artifact and asynchronous paths use.
    #
    # The discriminator requires EVERY row to be keyless, not just the first. A mixed
    # list is a producer bug, and sending it down this branch would silently rebuild
    # the keys it did supply; falling through to `_validated_inline` instead names the
    # offending position.
    inline = data.get("vectors")
    if isinstance(inline, list) and inline:
        provider = data.get("model") if isinstance(data.get("model"), dict) else {}
        if _is_service_entry_shape(inline):
            # Refused rather than skipped. `_records_from_service_entries` drops a
            # non-object row silently, which is right for an artifact part written by
            # a job this node did not run — but on the inline path the list came
            # straight off the upstream node's output, so a bad row is a producer bug
            # and dropping it would write fewer vectors than the producer counted with
            # nothing anywhere saying so.
            for position, row in enumerate(inline):
                if not isinstance(row, dict):
                    raise StoreEmbeddingsError(
                        f"vectors[{position}] is {type(row).__name__}, not an object; the "
                        "upstream node must emit one record per vector"
                    )
            return (
                _records_from_service_entries(
                    inline, asset_id, representation_id, carry_metadata=True
                ),
                asset_id,
                representation_id,
                modality,
                provider,
            )
        return _validated_inline(inline), asset_id, representation_id, modality, provider

    # Artifact path: the vectors are too large to travel inline.
    #
    # Checked AFTER inline so no existing caller's path can change — a producer that
    # sends `vectors` behaves exactly as before, whatever else is on the envelope.
    #
    # This path exists because a Step Functions payload caps at 256 KB and one 384-dim
    # vector record serializes to roughly 5 KB, so an inline batch overflows at about 52
    # records. Any producer whose vector count is a property of the CONTENT rather than of
    # its own configuration therefore cannot use the inline path at all: `shot-detect`
    # emits one centroid per shot, so a two-minute video already exceeds it. Sending them
    # inline would work in a demo and fail on real material.
    #
    # The rows are SERVICE-ENTRY shaped and go through `_records_from_service_entries`,
    # not through `_validated_inline`. That is deliberate: key construction stays inside
    # this node, so all three paths produce byte-identical keys for the same content. If
    # the artifact carried pre-built keys instead, every producer would reimplement
    # `vector_key`, and the first one to disagree would duplicate vectors on a re-run
    # rather than replacing them — the exact failure the key contract exists to prevent.
    artifact_ref = _artifact_reference(config, data)
    if artifact_ref is not None:
        entries = list(read_artifact(ctx.s3.client, artifact_ref))
        provider = data.get("model") if isinstance(data.get("model"), dict) else {}
        return (
            _records_from_service_entries(
                entries,
                asset_id,
                representation_id,
                # Opt-in, per template, and OFF by default — see
                # `_records_from_service_entries` for why forwarding provider-shaped
                # metadata into a `dynamic: "strict"` OpenSearch mapping rejects the
                # batch. A first-party producer that curated its fields against the
                # route it targets sets this; `voice-index-write` is the one that does,
                # because `speaker_id` is the field its index exists to be queried on.
                carry_metadata=bool(config.get("carryProducerMetadata", False)),
            ),
            asset_id,
            representation_id,
            modality,
            provider,
        )

    # Asynchronous path: fetch the finished job's vectors.
    job_id = _job_id_from_completion(data)
    if job_id:
        entries, provider = _fetch_job_vectors(ctx, job_id)
        # The completion payload carries the asset context the submit node
        # stamped into the handle's ``metadata`` — the only field the async
        # router carries from the pending-job record into the completion
        # ``job_handle`` (see async_job_router._build_success_output). Prefer it
        # over the envelope's top level, which the router does not populate.
        handle = data.get("job_handle") if isinstance(data.get("job_handle"), dict) else {}
        handle_meta = handle.get("metadata") if isinstance(handle.get("metadata"), dict) else {}
        asset_id = str(handle_meta.get("asset_id") or asset_id or "").strip()
        rep = handle_meta.get("representation_id") or representation_id
        representation_id = str(rep).strip() if rep else None
        modality = str(handle_meta.get("modality") or modality or "").strip().lower()
        records = _records_from_service_entries(entries, asset_id, representation_id)
        return (
            records,
            asset_id,
            representation_id,
            modality,
            {
                "provider_id": provider.get("id"),
                "provider_model_id": provider.get("modelId"),
                "region": provider.get("region"),
            },
        )

    return [], asset_id, representation_id, modality, {}


# ---------------------------------------------------------------------------
# Index Service calls
# ---------------------------------------------------------------------------


def _routing_rules(config: dict[str, Any]) -> list[dict[str, str]]:
    """Parse the explicit routing table from config.

    An EXPLICIT table is what makes "visual goes here, audio goes there" readable in
    the template rather than implied by whatever resolution happens to return. 1.0.0
    resolved exactly one index per invocation and wrote every vector into it, so
    three store nodes with three pinned index ids each wrote all three families —
    3x duplication across three indexes, not a split.

    Matched on **two** keys, ``(representation, granularity)``, not one:
    ``embeddingScope: ["clip", "asset"]`` means visual-clip and visual-asset are
    different corpora and must be able to go to different indexes.

    An EMPTY table is legal and means "resolve automatically" — the zero-config path
    that keeps a single-family pipeline a two-line config.

    Raises:
        StoreEmbeddingsError: A rule is malformed or two rules claim one key.
    """
    raw = config.get("routes")
    if raw in (None, "", []):
        return []
    if not isinstance(raw, list):
        raise StoreEmbeddingsError(f"routes must be a list of rules, received {type(raw).__name__}")

    rules: list[dict[str, str]] = []
    seen: dict[tuple[str, str], str] = {}
    for position, rule in enumerate(raw):
        if not isinstance(rule, dict):
            raise StoreEmbeddingsError(
                f"routes[{position}] is {type(rule).__name__}, not an object; each rule "
                "needs representation, granularity and routeAlias"
            )
        representation = str(rule.get("representation") or "").strip().lower()
        granularity = str(rule.get("granularity") or "").strip().lower()
        alias = str(rule.get("routeAlias") or rule.get("route_alias") or "").strip()
        if not representation or not granularity or not alias:
            raise StoreEmbeddingsError(
                f"routes[{position}] must set representation, granularity and routeAlias; "
                f"got representation={representation!r}, granularity={granularity!r}, "
                f"routeAlias={alias!r}"
            )
        key = (representation, granularity)
        if key in seen:
            # Refused rather than last-wins: two rules for one family means the
            # author believes vectors are going somewhere they are not, and picking
            # one silently splits a corpus across two indexes.
            raise StoreEmbeddingsError(
                f"routes has two rules for ({representation}, {granularity}): "
                f"'{seen[key]}' and '{alias}'. One family can only have one destination."
            )
        seen[key] = alias
        rules.append({"representation": representation, "granularity": granularity, "alias": alias})
    return rules


def _canonical_representation(
    option: Any,
    *,
    requested_families: list[str],
    modality: str,
) -> str:
    """Map a provider option name onto a canonical representation.

    READ first, in three descending orders of authority:

    1. **The vector's own tag** — what the provider said this embedding is.
    2. **The single family the producer requested** — when a vector carries no tag but
       exactly one family was asked for, that family IS the answer. It is stated on the
       envelope by ``generate-embeddings``, so this is still reading a fact rather than
       guessing one. Previously this branch assumed ``visual``, which was wrong for a
       single-family ``transcription`` or ``audio`` request: those vectors would have
       been filed as visual and become permanently unfindable by their real family.
    3. **The modality**, for a producer that requested nothing at all — a ``text``
       asset embeds as ``text``, everything else as ``visual``.

    REFUSAL 1 of 4 sits between 1 and 2: a missing tag when MORE than one family was
    requested is a hard failure, never a default. The families share a time range and
    are separated in the vector key only by the ``#opt:`` axis, so untagged vectors
    compute the same key and overwrite each other — the write reports success and the
    audio vectors simply are not there.
    """
    name = str(option or "").strip().lower()
    if not name:
        if len(requested_families) > 1:
            raise StoreEmbeddingsError(
                "a vector arrived with no embedding_option, but more than one embedding "
                "family was requested. Families share a time range and are distinguished "
                "only by that field, so untagged vectors would collide on one key and "
                "silently overwrite each other. Check that the Models Service normalizer "
                "is reading `embeddingOption` off the provider response."
            )
        if len(requested_families) == 1:
            # Read, not assumed: the producer named exactly one family.
            name = requested_families[0]
        else:
            return "text" if modality == "text" else "visual"
    representation = REPRESENTATION_BY_MARENGO_OPTION.get(name)
    if representation is None:
        raise StoreEmbeddingsError(
            f"embedding_option '{name}' has no canonical representation; expected one of "
            f"{sorted(REPRESENTATION_BY_MARENGO_OPTION)}"
        )
    return representation


def _canonical_granularity(
    scope: Any,
    *,
    scopes_requested: bool,
    has_bounds: bool,
) -> str:
    """Map a provider scope onto a canonical granularity.

    READ first, derived only as a last resort. Three cases, in order:

    1. **The producer stated a scope** — use it. Marengo echoes ``embeddingScope`` on
       every embedding and the Models Service normalizer always sets ``metadata.scope``,
       so this is the path every Marengo vector takes.
    2. **No scope, and several were requested** — REFUSAL 2 of 4. Same collision class
       as refusal 1 one axis over: a clip-scoped and an asset-scoped vector of the same
       family differ in the key only through the ``#seg:`` axis, so an untagged pair
       collides and one silently overwrites the other.
    3. **No scope, one scope requested** — derive from whether the vector actually has
       time bounds. This is the only remaining inference in the path and it exists for
       producers that are not Marengo at all: ``shot-detect`` writes artifact rows
       tagged ``shot`` with no scope field.

    Case 3 derives from ``has_bounds`` rather than blanket-assuming ``segment``, and
    that difference matters. Assuming ``segment`` would classify an unbounded
    whole-asset vector as a segment, and ``normalize_temporal`` then refuses it
    service-side for missing bounds — a correct refusal for a vector that was never a
    segment. Using the bounds applies the SAME rule the Models Service normalizer
    uses, so the two cannot disagree about what a scopeless vector is.
    """
    name = str(scope or "").strip().lower()
    if not name:
        if scopes_requested:
            raise StoreEmbeddingsError(
                "a vector arrived with no embedding_scope, but several scopes were "
                "requested. A clip and a whole-asset vector of the same family would "
                "collide on one key."
            )
        return "segment" if has_bounds else "asset"
    granularity = GRANULARITY_BY_MARENGO_SCOPE.get(name)
    if granularity is None:
        raise StoreEmbeddingsError(
            f"embedding_scope '{name}' has no canonical granularity; expected one of "
            f"{sorted(GRANULARITY_BY_MARENGO_SCOPE)}"
        )
    return granularity


def _resolve_route(
    ctx: NodeContext,
    *,
    modality: str,
    representation: str,
    granularity: str,
    dimension: int,
) -> dict[str, Any]:
    """Resolve a route by its 4-part selector, via the Indexes Service."""
    base = _indexes_base_url()
    params = {
        "modality": modality,
        "representation": representation,
        "granularity": granularity,
        "dimension": str(dimension),
    }
    response = ctx.http.get(f"{base}/v1/indexes/vector-routes/resolve", params=params)
    _raise_for_service_response(
        response,
        f"resolving a route for ({modality}, {representation}, {granularity}, {dimension})",
    )
    return _unwrap(response)


def _fetch_route(ctx: NodeContext, alias: str) -> dict[str, Any]:
    """Read one route by alias, so a typo fails before any write."""
    base = _indexes_base_url()
    response = ctx.http.get(f"{base}/v1/indexes/vector-routes", params={"alias": alias})
    _raise_for_service_response(response, f"reading route '{alias}'")
    payload = _unwrap(response)
    items = payload.get("items") if isinstance(payload, dict) else None
    candidates = items if isinstance(items, list) else [payload]
    for candidate in candidates:
        if isinstance(candidate, dict) and str(candidate.get("alias") or "") == alias:
            return candidate
    raise StoreEmbeddingsError(
        f"no vector route with alias '{alias}' exists. Check the routes table against "
        "the aliases the Indexes Service reports."
    )


class _RouteResolver:
    """Per-invocation route lookup, cached.

    Cached because one Marengo envelope contains at most a handful of distinct
    (representation, granularity) pairs but hundreds of vectors — resolving per
    vector would be one HTTP call per clip per family.

    Rules are validated EAGERLY, before the first write. A typo in a routeAlias
    otherwise fails after two families have already landed, leaving the asset
    half-embedded across indexes with no record of which half.
    """

    def __init__(self, ctx: NodeContext, rules: list[dict[str, str]]) -> None:
        self._ctx = ctx
        self._by_family = {(r["representation"], r["granularity"]): r["alias"] for r in rules}
        self._cache: dict[tuple[str, str, str, int], dict[str, Any]] = {}
        self._validated: dict[str, dict[str, Any]] = {}

    def validate_rules(self) -> None:
        """Confirm every configured alias exists and is active."""
        for (representation, granularity), alias in sorted(self._by_family.items()):
            route = self._fetch_and_check(alias)
            # A rule pointing at a route for a DIFFERENT family is a config error
            # that would otherwise write vectors into the wrong corpus — accepted by
            # every downstream check, because the vectors are individually valid.
            actual = (
                str(route.get("representation") or "").lower(),
                str(route.get("granularity") or "").lower(),
            )
            if actual != (representation, granularity):
                raise StoreEmbeddingsError(
                    f"routes maps ({representation}, {granularity}) to alias '{alias}', but "
                    f"that route serves {actual}. Vectors would land in the wrong corpus."
                )

    def _fetch_and_check(self, alias: str) -> dict[str, Any]:
        if alias in self._validated:
            return self._validated[alias]
        route = _fetch_route(self._ctx, alias)
        status = str(route.get("status") or "").lower()
        if status and status != "active":
            raise StoreEmbeddingsError(
                f"vector route '{alias}' is '{status}', not 'active'; it cannot accept writes"
            )
        self._validated[alias] = route
        return route

    def for_family(
        self, *, modality: str, representation: str, granularity: str, dimension: int
    ) -> dict[str, Any] | None:
        """The route for one family, or ``None`` when nothing maps it."""
        alias = self._by_family.get((representation, granularity))
        if alias:
            return self._fetch_and_check(alias)

        if self._by_family:
            # A non-empty table is a CLOSED specification. Falling back to automatic
            # resolution for a family the author did not list would put vectors
            # somewhere the template does not mention, which is the opposite of what
            # an explicit table is for.
            return None

        cache_key = (modality, representation, granularity, dimension)
        if cache_key not in self._cache:
            self._cache[cache_key] = _resolve_route(
                self._ctx,
                modality=modality,
                representation=representation,
                granularity=granularity,
                dimension=dimension,
            )
        return self._cache[cache_key]


def _delete_existing(ctx: NodeContext, alias: str, asset_id: str) -> int:
    """Delete the asset's existing vectors through a route alias."""
    base = _indexes_base_url()
    response = ctx.http.delete(
        f"{base}/v1/indexes/vector-routes/{alias}/vectors",
        params={"assetId": asset_id},
    )
    _raise_for_service_response(
        response, f"clearing existing vectors for asset '{asset_id}' on '{alias}'"
    )
    return int(_unwrap(response).get("deleted", 0))


def _write_batch(ctx: NodeContext, alias: str, payload: list[dict[str, Any]]) -> int:
    """Write one batch through a route alias and return how many were accepted."""
    base = _indexes_base_url()
    response = ctx.http.post(
        f"{base}/v1/indexes/vector-routes/{alias}/vectors",
        json={"vectors": payload},
    )
    _raise_for_service_response(response, f"writing vectors to '{alias}'")
    return int(_unwrap(response).get("written", 0))


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


def _empty_output(asset_id: str, modality: str, reason: str, *, status: str) -> NodeOutput:
    """Build the total output surface with nothing stored."""
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "modality": modality,
            "routes": [],
            "vectors_written": 0,
            "vectors_deleted": 0,
            "unmapped": [],
            "skipped_reason": reason,
        },
        status=status,
    )


def _upstream_segmentation(data: dict[str, Any]) -> dict[str, Any]:
    """The segmentation the producer REQUESTED, from either input path.

    ``generate-embeddings`` 1.1.0 stamps it at the top level on the inline path and
    inside ``job_handle.metadata`` on the async path — because the wait node persists
    only ``metadata`` and the completion router rebuilds the payload from it, so a
    top-level key does not survive the round trip.

    Recorded rather than inferred: the producer knows which strategy ran because it
    asked for it. That is what retired the ``model_native`` taxonomy value.
    """
    handle = data.get("job_handle") if isinstance(data.get("job_handle"), dict) else {}
    handle_meta = handle.get("metadata") if isinstance(handle.get("metadata"), dict) else {}
    for source in (data, handle_meta):
        value = source.get("segmentation")
        if isinstance(value, dict) and value:
            return value
    return {}


def _upstream_families(data: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The families and scopes the producer requested, from either input path.

    Used only to decide whether refusals 1 and 2 apply: an untagged vector is a
    collision only when more than one family (or scope) was asked for. Requesting one
    family means there is nothing to collide with.
    """
    handle = data.get("job_handle") if isinstance(data.get("job_handle"), dict) else {}
    handle_meta = handle.get("metadata") if isinstance(handle.get("metadata"), dict) else {}
    options: list[str] = []
    scopes: list[str] = []
    for source in (data, handle_meta):
        if not options and isinstance(source.get("embedding_options"), list):
            options = [str(o).strip().lower() for o in source["embedding_options"] if o]
        if not scopes and isinstance(source.get("embedding_scopes"), list):
            scopes = [str(s).strip().lower() for s in source["embedding_scopes"] if s]
    return options, scopes


def _seconds_param(config: dict[str, Any], name: str) -> float | None:
    """A seconds value from config: a number, a numeric string, or unset.

    Text-typed in the manifest so a template can wire a reference; anything that is
    not a finite number is a named error, never a silent 0.
    """
    raw = config.get(name)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, bool):
        raise StoreEmbeddingsError(f"'{name}' must be a number of seconds, not a boolean")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise StoreEmbeddingsError(f"'{name}' must be a number of seconds; got {raw!r}") from None
    if value != value or value in (float("inf"), float("-inf")):
        raise StoreEmbeddingsError(f"'{name}' must be a finite number of seconds; got {raw!r}")
    return value


def _slice_config(config: dict[str, Any]) -> tuple[int, tuple[int, int] | None]:
    """``(offset_ms, (slice_start_ms, slice_end_ms) | None)`` from the slice parameters."""
    offset = _seconds_param(config, "timeOffsetSeconds") or 0.0
    start = _seconds_param(config, "sliceStartSeconds")
    end = _seconds_param(config, "sliceEndSeconds")
    if (start is None) != (end is None):
        raise StoreEmbeddingsError(
            "'sliceStartSeconds' and 'sliceEndSeconds' are set together or not at all"
        )
    offset_ms = round(offset * 1000)
    if start is None or end is None:
        return offset_ms, None
    if start < 0 or end <= start:
        raise StoreEmbeddingsError(
            f"the slice must be [start, end) with 0 <= start < end; got [{start}, {end})"
        )
    return offset_ms, (round(start * 1000), round(end * 1000))


def _place_vectors(
    records: list[dict[str, Any]],
    asset_id: str,
    representation_id: str | None,
    offset_ms: int,
    span_ms: tuple[int, int] | None,
) -> list[dict[str, Any]]:
    """Move clip vectors onto the asset timeline, clip them to the slice, and re-key.

    A vector with no time range (an asset-scope embedding of the staged clip) describes
    the clip, not the asset, so a slice drops it. The key is rebuilt with the same
    :func:`vector_key` every path uses, from the PLACED range — that is what keeps two
    windows of one asset apart and makes a window's re-run overwrite its own vectors.
    """
    placed: list[dict[str, Any]] = []
    low, high = span_ms if span_ms is not None else (0, None)
    for record in records:
        start = _integral(record.get("start_ms"))
        end = _integral(record.get("end_ms"))
        if start is None or end is None:
            if span_ms is None:
                placed.append(record)
            continue
        start, end = max(start + offset_ms, low), end + offset_ms
        if high is not None:
            end = min(end, high)
        if end <= start:
            continue
        placed.append(
            {
                **record,
                "start_ms": start,
                "end_ms": end,
                "key": vector_key(
                    asset_id, representation_id, start, end, record.get("embedding_option")
                ),
            }
        )
    return placed
def _time_offset_ms(config: dict[str, Any]) -> int | None:
    """The configured ``timeOffsetMs``; ``None`` when blank (not clip mode).

    0 is a real offset (the first clip) and is distinct from blank. Refused when not a
    whole number, and when an unresolved ``{{...}}``: storing at offset 0 instead would
    put every clip's vectors at the start of the asset, where they overwrite each
    other's keys and every hit seeks to the wrong moment, and the run would still
    succeed.
    """
    raw = config.get("timeOffsetMs")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, str) and "{{" in raw:
        raise StoreEmbeddingsError(
            f"timeOffsetMs ({raw!r}) did not resolve; the referenced upstream value was "
            "not present, so the vectors' place on the asset timeline is unknown"
        )
    offset = _integral(raw)
    if offset is None or offset < 0:
        raise StoreEmbeddingsError(
            f"timeOffsetMs must be a whole number of milliseconds, 0 or more; received {raw!r}"
        )
    return offset


def _apply_time_offset(
    records: list[dict[str, Any]],
    asset_id: str,
    representation_id: str | None,
    config: dict[str, Any],
) -> list[dict[str, Any]]:
    """Move clip-local vector times onto the asset timeline.

    A model handed a CLIP of the asset reports each segment from the clip's start; the
    index must hold asset time, because a hit seeks the asset's player and because the
    key's ``#seg:`` axis is what keeps two clips' first segments apart. The key is
    rebuilt from the shifted bounds with the same ``vector_key``, so a re-run of the
    same clip overwrites in place.

    A whole-asset vector has no bounds to shift: from a clip it describes the clip, not
    the asset, and filing it as an asset-level vector would put it in the index that
    answers "which asset", so it is refused. So is ``replaceAssetVectors``: one run per
    clip, each deleting the asset's vectors first, would leave only the last clip's.
    """
    offset = _time_offset_ms(config)
    if offset is None:
        return records
    if config.get("replaceAssetVectors", True):
        raise StoreEmbeddingsError(
            "timeOffsetMs is set, so these vectors are one clip of the asset, but "
            "replaceAssetVectors is on: each clip's run would delete every other clip's "
            "vectors before writing its own. Turn replaceAssetVectors off for clip runs; "
            "their keys are deterministic, so a re-run of a clip still overwrites in place."
        )
    shifted: list[dict[str, Any]] = []
    for record in records:
        start, end = _integral(record.get("start_ms")), _integral(record.get("end_ms"))
        if start is None or end is None:
            raise StoreEmbeddingsError(
                f"vector '{record.get('key')}' has no time range, so timeOffsetMs cannot place "
                "it on the asset timeline. Request clip-scoped embeddings only "
                "(embeddingScopes: ['clip']) when embedding a clip."
            )
        moved = dict(record)
        moved["start_ms"], moved["end_ms"] = start + offset, end + offset
        moved["key"] = vector_key(
            asset_id,
            representation_id,
            moved["start_ms"],
            moved["end_ms"],
            record.get("embedding_option"),
        )
        shifted.append(moved)
    return shifted


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Route each embedding family to its own vector index, through the route layer.

    The substantive change from 1.0.0: that version resolved ONE index per invocation
    by modality and wrote every vector in the envelope into it. Marengo returns three
    families sharing every time range, so three store nodes with three pinned index
    ids each wrote all three — 3x duplication across three indexes rather than a
    split. Routing is now per vector, keyed by the family the provider reported.
    """
    config = dict(ctx.config or {})
    data = dict(inputs.data or {})

    vectors, asset_id, representation_id, modality, provider = _collect_input(ctx, data, config)
    offset_ms, span_ms = _slice_config(config)
    if (offset_ms or span_ms is not None) and _time_offset_ms(config) is not None:
        # Two ways to place one clip on the asset timeline; applying both would shift it twice.
        raise StoreEmbeddingsError(
            "timeOffsetMs and timeOffsetSeconds / sliceStartSeconds / sliceEndSeconds are "
            "alternatives; set one of them"
        )
    vectors = _apply_time_offset(vectors, asset_id, representation_id, config)
    if offset_ms or span_ms is not None:
        vectors = _place_vectors(vectors, asset_id, representation_id, offset_ms, span_ms)

    if not vectors:
        reason = (
            "the incoming payload carried no vectors (no embeddings envelope, no vectors "
            "artifact with any rows, and no completed embedding job)"
        )
        if config.get("failOnEmpty", True):
            raise StoreEmbeddingsError(reason)
        logger.warning("Skipping vector store: %s", reason)
        return _empty_output(asset_id, modality, reason, status="skipped")

    if not asset_id:
        raise StoreEmbeddingsError(
            "no asset_id was found on the incoming payload; a vector cannot be stored "
            "without the asset it belongs to, because search results join back on it"
        )
    if not modality:
        raise StoreEmbeddingsError(
            "no modality was found on the incoming payload, so a route cannot be resolved. "
            "Set 'modality' on the Generate Embeddings node."
        )

    on_unmapped = str(config.get("onUnmapped") or "fail").strip().lower()
    if on_unmapped not in ON_UNMAPPED:
        raise StoreEmbeddingsError(
            f"onUnmapped must be one of {sorted(ON_UNMAPPED)}; received '{on_unmapped}'"
        )

    rules = _routing_rules(config)
    resolver = _RouteResolver(ctx, rules)
    # EAGER, before the first write: a typo in a routeAlias otherwise fails after two
    # families have already landed, leaving the asset half-embedded across indexes.
    resolver.validate_rules()

    requested_options, requested_scopes = _upstream_families(data)
    scopes_requested = len(requested_scopes) > 1

    segmentation = _upstream_segmentation(data)
    configured_method = str(config.get("segmentationMethod") or "").strip().lower()
    segmentation_method = configured_method or str(segmentation.get("method") or "").strip().lower()
    segmentation_params = {k: v for k, v in segmentation.items() if k != "method"}

    model_id = str(config.get("modelId") or provider.get("provider_model_id") or "").strip()
    model_version = str(config.get("modelVersion") or "").strip()
    extra_metadata = config.get("metadata") if isinstance(config.get("metadata"), dict) else {}
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    # Grouped by alias so each index takes one delete and one batched write, rather
    # than one call per vector.
    grouped: dict[str, list[dict[str, Any]]] = {}
    route_summary: dict[str, dict[str, Any]] = {}
    unmapped: dict[str, int] = {}

    for record in vectors:
        vector = record.get("vector") or []
        start_ms = _integral(record.get("start_ms"))
        end_ms = _integral(record.get("end_ms"))
        representation = _canonical_representation(
            record.get("embedding_option"),
            requested_families=requested_options,
            modality=modality,
        )
        granularity = _canonical_granularity(
            record.get("embedding_scope"),
            scopes_requested=scopes_requested,
            # Only consulted when the producer stated no scope at all; see the
            # function's docstring for why the bounds are the right last resort.
            has_bounds=start_ms is not None and end_ms is not None,
        )

        route = resolver.for_family(
            modality=modality,
            representation=representation,
            granularity=granularity,
            dimension=len(vector),
        )
        if route is None:
            family = f"{representation}/{granularity}"
            if on_unmapped == "fail":
                raise StoreEmbeddingsError(
                    f"a '{family}' vector arrived but the routes table has no rule for it, "
                    f"so it would be silently dropped. Add a rule, or set onUnmapped to "
                    f"'skip' to discard this family deliberately."
                )
            unmapped[family] = unmapped.get(family, 0) + 1
            continue

        alias = str(route.get("alias") or "")
        route_dimension = _integral(route.get("dimension")) or 0
        # REFUSAL 4 of 4. Carried over from 1.0.0's dimension guard, which was right.
        # A width the index is not mapped for is rejected by the backend anyway, but
        # as a per-item bulk error naming neither the node nor the two widths.
        if route_dimension and len(vector) != route_dimension:
            raise StoreEmbeddingsError(
                f"a '{representation}/{granularity}' vector is {len(vector)}-dimensional but "
                f"route '{alias}' expects {route_dimension}. Geometry is creation-time-only: "
                "mint a new index revision rather than writing this width here."
            )

        # REFUSAL 3 of 4. `normalize_temporal` enforces this service-side too, but
        # failing here names the family and the asset instead of surfacing as a 422
        # from a service the pipeline author never called.
        if granularity == "segment" and (start_ms is None or end_ms is None):
            raise StoreEmbeddingsError(
                f"a '{representation}' segment vector for asset '{asset_id}' is missing "
                f"{'start_ms' if start_ms is None else 'end_ms'}. Half a range cannot be a "
                "searchable timecode, and inventing the missing bound would fabricate data."
            )

        # The L3 document. These are FIRST-CLASS MAPPED FIELDS on the
        # vector index, not an ad-hoc metadata bag: 1.0.0 put granularity and
        # representation in free-form `metadata`, where nothing could filter on them.
        document: dict[str, Any] = {
            "tenant_id": ctx.tenant_id,
            "asset_id": asset_id,
            "modality": modality,
            "embedding_representation": representation,
            "embedding_granularity": granularity,
            "status": "active",
            "is_latest_version": True,
            "indexed_at": now,
        }
        if representation_id:
            document["representation_id"] = representation_id
        if start_ms is not None and end_ms is not None:
            document["start_ms"] = start_ms
            document["end_ms"] = end_ms
        if segmentation_method:
            document["segmentation_method"] = segmentation_method
        if segmentation_params:
            document["segmentation_params"] = segmentation_params
        if model_id:
            document["model_id"] = model_id
        if model_version:
            document["model_version"] = model_version
        document["embedding_dimension"] = len(vector)
        # The producer's own facts about this vector, merged BEFORE the config's
        # `metadata` so an operator can still override at the template level, and
        # filtered against `_RESERVED_DOCUMENT_KEYS` so neither can restate a field
        # this node owns — `tenant_id` above all. See that frozenset for why.
        carried = record.get("document_metadata")
        if isinstance(carried, dict):
            document.update(
                {
                    k: v
                    for k, v in carried.items()
                    if v is not None and k not in _RESERVED_DOCUMENT_KEYS
                }
            )
        document.update({k: v for k, v in extra_metadata.items() if v is not None})

        grouped.setdefault(alias, []).append(
            {
                "key": record["key"],
                "vector": vector,
                "metadata": document,
                # Provenance, kept out of the filterable budget: useful when tracing
                # a bad batch, never used to narrow a query.
                "nonFilterableMetadata": {
                    "embedded_at": now,
                    "pipeline_id": ctx.pipeline_id,
                    "execution_id": ctx.execution_id,
                    "node_id": ctx.node_id,
                    "node_run_id": ctx.instance_id,
                },
            }
        )
        summary = route_summary.setdefault(
            alias,
            {
                "alias": alias,
                "route_id": route.get("route_id") or route.get("routeId"),
                "representation": representation,
                "granularity": granularity,
                "vectors_written": 0,
                "vectors_deleted": 0,
            },
        )
        summary["vectors_written"] = summary["vectors_written"] + 1

    if not grouped:
        reason = (
            f"every vector belonged to a family with no routing rule ({sorted(unmapped)}); "
            "none were stored"
        )
        if config.get("failOnEmpty", True):
            raise StoreEmbeddingsError(reason)
        logger.warning("Nothing stored: %s", reason)
        out = _empty_output(asset_id, modality, reason, status="skipped")
        out.data["unmapped"] = [{"family": f, "vectors": n} for f, n in sorted(unmapped.items())]
        return out

    # A slice is one window of the asset: deleting the asset's vectors first would
    # delete every other window's. Its keys are slice-placed, so a re-run overwrites.
    replace = config.get("replaceAssetVectors", True) and span_ms is None
    total_written = 0
    total_deleted = 0
    for alias, payload in sorted(grouped.items()):
        if replace:
            deleted = _delete_existing(ctx, alias, asset_id)
            route_summary[alias]["vectors_deleted"] = deleted
            total_deleted += deleted
        written = 0
        for start in range(0, len(payload), BATCH_SIZE):
            written += _write_batch(ctx, alias, payload[start : start + BATCH_SIZE])
        route_summary[alias]["vectors_written"] = written
        total_written += written

    logger.info(
        "Stored embedding vectors",
        extra={
            "asset_id": asset_id,
            "modality": modality,
            "routes": sorted(grouped),
            "written": total_written,
            "deleted": total_deleted,
            "unmapped": unmapped,
        },
    )

    if ctx.events is not None:
        ctx.events.publish(
            detail_type="AssetEmbeddingsStored",
            detail={
                "tenant_id": ctx.tenant_id,
                "asset_id": asset_id,
                "modality": modality,
                # Per-route rather than one index id: the whole point of this version
                # is that one invocation writes several corpora, and a consumer
                # reacting to this event needs to know which.
                "routes": [dict(s) for s in route_summary.values()],
                "vectors_written": total_written,
                "vectors_deleted": total_deleted,
                "model_id": model_id,
                "model_version": model_version,
            },
        )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "modality": modality,
            "routes": [dict(s) for s in route_summary.values()],
            "vectors_written": total_written,
            "vectors_deleted": total_deleted,
            "unmapped": [{"family": f, "vectors": n} for f, n in sorted(unmapped.items())],
            "skipped_reason": "",
        }
    )
