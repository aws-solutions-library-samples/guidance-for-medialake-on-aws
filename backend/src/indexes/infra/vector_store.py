"""Backend adapters for vector writes and deletes — S3 Vectors and OpenSearch KNN.

The Indexes Service is the **single write path** for embeddings. Pipeline nodes
never call ``s3vectors`` or OpenSearch directly, for three reasons that are
properties of this system rather than preferences:

* **OpenSearch FGAC cannot be pre-granted to a pipeline.** Per-pipeline IAM roles
  are minted at deploy time by the pipelines provisioner, so their ARNs do not
  exist when the FGAC category role mappings are built. A node writing directly
  to OpenSearch would require mutating FGAC role mappings on every pipeline
  deploy.
* **Validation has one home.** Dimension, index status, tenant ownership and the
  metadata caps are checked once here instead of being reimplemented (and
  drifting) in every node that stores vectors.
* **Pipelines stay backend-agnostic.** Flipping an index from S3 Vectors to
  OpenSearch is a route-target change; no pipeline definition mentions a backend.

Every entry point takes a **resolved** :class:`~domain.vector_route.RouteTarget`
rather than a ``(storage_backend, physical_index_name)`` pair. That is the whole
point of the route layer reaching this far down:

* a target carries its own ``target_kind``, so the dispatch cannot be handed a
  backend string that disagrees with the name it is paired with;
* it carries separate ``read_target`` and ``write_target``, so a cutover in which
  reads and writes address different indexes is expressible at all;
* it carries a ``role``, so a ``read_only`` target — the demoted half of a live
  migration — is refused here instead of silently accepting writes that will be
  dropped when it is removed.

step 1.7)**
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from domain.vector_route import RouteTarget, TargetKind
from domain.vectors import VectorRecord, batch_vectors
from infra.vector_mappings import OPENSEARCH_VECTOR_FIELD

logger = Logger(child=True)

__all__ = [
    "OPENSEARCH_VECTOR_FIELD",
    "VectorHit",
    "VectorStoreError",
    "delete_asset_vectors",
    "put_vectors",
    "query_vectors",
]

#: Documents per OpenSearch ``_bulk`` request.
_OPENSEARCH_BULK_SIZE = 500

#: Read timeout for the write-path OpenSearch calls (``_bulk`` and
#: ``_delete_by_query``), in seconds.
#:
#: opensearch-py's default is 10s. ``_delete_by_query`` with ``refresh=True`` on a
#: small domain can exceed 10s when several embedding stores land at once; the
#: unhandled ``ConnectionTimeout`` then surfaces as a 502 to the store-embeddings
#: node, and the query keeps running server-side after the client hangs up — so every retry
#: stacks MORE load onto the cluster it just timed out against.
#:
#: 25s is the ceiling that actually exists: API Gateway cuts the request at
#: ~29s and the indexes-api Lambda at 35s, so a longer budget would just move
#: the timeout to a layer that reports it worse. Callers that can retry a 502
#: (the store node) still get a bounded, honest failure when even 25s is not
#: enough.
_OPENSEARCH_REQUEST_TIMEOUT_SECONDS = 25

_s3v_client = None


class VectorStoreError(RuntimeError):
    """Raised when a backend rejects or partially applies a vector write."""


def _assert_knn_mapping(client, index: str, *, expected_dimension: int | None = None) -> None:
    """Refuse to write unless the index really has a matching ``knn_vector`` mapping.

    This is the guard against the worst outcome available in this whole feature:
    an OpenSearch write that **succeeds** and produces vectors that can never be
    found.

    OpenSearch auto-creates a missing index on first write and infers the mapping
    from the document. A float array then lands as ``type: float``, not
    ``knn_vector`` — so every write reports success, the index fills up, and KNN
    search matches nothing. There is no error at any point; the only symptom is
    semantic search quietly returning no results, months later, looking like a
    relevance problem rather than an ingestion one.

    The field name comes from :data:`infra.vector_mappings.OPENSEARCH_VECTOR_FIELD`,
    the same module the provisioner builds the mapping from. It used to be a second
    literal declared here, which made this check capable of passing while pointing at
    a field the index does not have.

    ``expected_dimension`` closes the other half. A ``knn_vector`` field of the wrong
    width rejects the write outright, which is loud — but checking it here names the
    index and both widths, instead of surfacing as a per-item bulk error.

    Args:
        client: OpenSearch client.
        index: Index or alias the caller is about to write to.
        expected_dimension: Width the records carry, when known.

    Raises:
        VectorStoreError: The index is missing, has no KNN mapping on
            :data:`OPENSEARCH_VECTOR_FIELD`, or is mapped at a different width.
    """
    try:
        exists = client.indices.exists(index=index)
    except Exception as exc:  # noqa: BLE001 - surface the cause verbatim
        raise VectorStoreError(f"could not verify OpenSearch index '{index}': {exc}") from exc

    if not exists:
        raise VectorStoreError(
            f"OpenSearch index '{index}' does not exist. Refusing to write: OpenSearch "
            f"would auto-create it with a dynamic mapping, storing "
            f"'{OPENSEARCH_VECTOR_FIELD}' as a plain float array that KNN search can "
            "never match. Provision the index with a knn_vector mapping first."
        )

    try:
        mapping = client.indices.get_mapping(index=index)
    except Exception as exc:  # noqa: BLE001 - surface the cause verbatim
        raise VectorStoreError(f"could not read the mapping of '{index}': {exc}") from exc

    # The response is keyed by concrete index name, which differs from the request
    # when an alias was used — so read whatever key came back rather than assuming.
    properties: dict[str, Any] = {}
    for body in (mapping or {}).values():
        properties = ((body or {}).get("mappings") or {}).get("properties") or {}
        if properties:
            break

    field = properties.get(OPENSEARCH_VECTOR_FIELD) or {}
    if field.get("type") != "knn_vector":
        raise VectorStoreError(
            f"OpenSearch index '{index}' has no knn_vector mapping on "
            f"'{OPENSEARCH_VECTOR_FIELD}' (found type "
            f"'{field.get('type', 'absent')}'). Vectors written here would store "
            "successfully and never match a KNN query."
        )

    mapped = field.get("dimension")
    if expected_dimension and mapped and int(mapped) != int(expected_dimension):
        raise VectorStoreError(
            f"OpenSearch index '{index}' is mapped at dimension {mapped}, but the "
            f"records are {expected_dimension}-dimensional. Geometry is "
            "creation-time-only: mint a new revision and repoint the route rather "
            "than trying to write these vectors here."
        )


def _writable_target(target: RouteTarget) -> str:
    """The address to write to, or a refusal.

    A ``read_only`` target is the demoted half of an in-flight migration. Accepting
    writes to it looks fine and loses them the moment it is dropped from the route,
    which is the failure a cutover exists to avoid.
    """
    if not target.is_writable:
        raise VectorStoreError(
            f"route target '{target.index_id}' has role '{target.role}' and cannot be "
            "written to; the route's write_index_id should name a writable target"
        )
    if not target.write_target:
        raise VectorStoreError(
            f"route target '{target.index_id}' has no write_target; its index has not "
            "finished provisioning"
        )
    return target.write_target


def _readable_target(target: RouteTarget) -> str:
    """The address to delete from.

    Deletes address the READ target on purpose. During a cutover the read target is
    the index that still answers queries, so it is the one holding the vectors a
    delete is meant to remove; deleting only from the write target would leave the
    old ones matching.
    """
    if not target.read_target:
        raise VectorStoreError(
            f"route target '{target.index_id}' has no read_target; its index has not "
            "finished provisioning"
        )
    return target.read_target


def _get_s3v_client():
    """Lazily create the S3 Vectors client (reused across warm invocations)."""
    global _s3v_client
    if _s3v_client is None:
        _s3v_client = boto3.client("s3vectors")
    return _s3v_client


def _get_opensearch_client():
    """Lazy-load the OpenSearch client from the opensearch-client layer."""
    from opensearch_client import get_client

    return get_client()


def _vector_bucket_name() -> str:
    name = os.environ.get("S3_VECTOR_BUCKET_NAME", "")
    if not name:
        raise VectorStoreError(
            "S3_VECTOR_BUCKET_NAME is not configured; S3 Vectors writes cannot be addressed"
        )
    return name


# ---------------------------------------------------------------------------
# S3 Vectors
# ---------------------------------------------------------------------------


def _s3v_put(index: str, records: list[VectorRecord]) -> int:
    """Write records to an S3 Vector Index, batching at the API's 500-vector cap."""
    client = _get_s3v_client()
    bucket = _vector_bucket_name()
    written = 0

    for batch in batch_vectors(records):
        payload = [
            {
                "key": record.key,
                "data": {"float32": record.vector},
                # Both halves go in one metadata map — S3 Vectors decides
                # filterability from the index's non-filterable key list, not
                # from the request. The domain layer's partition is what keeps
                # the filterable half inside its 2 KB budget.
                "metadata": {**record.metadata, **record.non_filterable_metadata},
            }
            for record in batch
        ]
        client.put_vectors(
            vectorBucketName=bucket,
            indexName=index,
            vectors=payload,
        )
        written += len(batch)

    return written


def _s3v_delete_by_asset(index: str, asset_id: str) -> int:
    """Delete every vector for an asset from an S3 Vector Index.

    S3 Vectors has no delete-by-filter, so this lists and deletes by key. Keys
    are deterministic (``{asset_id}`` optionally suffixed with ``#rep:``/
    ``#seg:``/``#opt:``), which is what makes a prefix match on the key
    sufficient — and is why deletion does not depend on metadata being present or
    correct.

    KNOWN COST, stated rather than hidden: ``ListVectors`` supports pagination
    but accepts neither a key prefix nor a metadata filter, so this walks the
    WHOLE index to find one asset's keys. Cost therefore grows with total index
    size, not with the asset, and it is paid on every replace. Two things make
    that acceptable for now and both are worth re-checking if either changes:

    * it runs once per asset per re-embed, not per query;
    * the alternative — deriving the keys from the records being written — cannot
      work, because the orphans this exists to remove are exactly the keys the
      new batch does NOT contain (a 12-clip video re-embedded as 9 clips leaves
      3 stale vectors that keep matching queries forever).

    The real fix is a per-asset key registry, which is a data-model change rather
    than a local one. If S3 Vectors gains a prefix or filter parameter on
    ``ListVectors``, this becomes a one-line change instead.
    """
    client = _get_s3v_client()
    bucket = _vector_bucket_name()
    deleted = 0
    next_token: str | None = None
    prefix = f"{asset_id}#"

    while True:
        kwargs: dict[str, Any] = {
            "vectorBucketName": bucket,
            "indexName": index,
            "maxResults": 500,
        }
        if next_token:
            kwargs["nextToken"] = next_token
        response = client.list_vectors(**kwargs)

        keys = [
            item["key"]
            for item in response.get("vectors", [])
            if item.get("key") == asset_id or str(item.get("key", "")).startswith(prefix)
        ]
        if keys:
            client.delete_vectors(
                vectorBucketName=bucket,
                indexName=index,
                keys=keys,
            )
            deleted += len(keys)

        next_token = response.get("nextToken")
        if not next_token:
            break

    return deleted


# ---------------------------------------------------------------------------
# OpenSearch KNN
# ---------------------------------------------------------------------------


def _opensearch_put(
    index: str, records: list[VectorRecord], *, expected_dimension: int | None = None
) -> int:
    """Upsert records into an OpenSearch KNN index via ``_bulk``.

    ``_id`` is the deterministic vector key, so a re-embed of the same asset
    replaces its documents rather than appending near-duplicates.
    """
    client = _get_opensearch_client()
    _assert_knn_mapping(client, index, expected_dimension=expected_dimension)
    written = 0

    for batch in batch_vectors(records, _OPENSEARCH_BULK_SIZE):
        lines: list[str] = []
        for record in batch:
            lines.append(json.dumps({"index": {"_index": index, "_id": record.key}}))
            document: dict[str, Any] = {
                OPENSEARCH_VECTOR_FIELD: record.vector,
                **record.metadata,
                **record.non_filterable_metadata,
            }
            lines.append(json.dumps(document, default=str))
        body = "\n".join(lines) + "\n"

        response = client.bulk(
            body=body,
            refresh=False,
            request_timeout=_OPENSEARCH_REQUEST_TIMEOUT_SECONDS,
        )
        if response.get("errors"):
            # Report the first real reason. A bulk response reports per-item
            # errors with a 200 overall status, so without this check a partially
            # rejected batch would be counted as fully written.
            failures = [
                item["index"]["error"]
                for item in response.get("items", [])
                if item.get("index", {}).get("error")
            ]
            first = failures[0] if failures else {"reason": "unknown"}
            raise VectorStoreError(
                f"OpenSearch bulk write to '{index}' reported {len(failures)} item "
                f"error(s); first: {first}"
            )
        written += len(batch)

    return written


def _opensearch_delete_by_asset(index: str, asset_id: str) -> int:
    """Delete every document for an asset from an OpenSearch KNN index.

    Counts first and skips the delete when the asset has nothing indexed, which is every
    first-time store. ``_delete_by_query`` with ``refresh=True`` refreshes the whole index
    even when it matches nothing, and on a small domain under concurrent ingest that
    refresh can overrun the 25s budget, failing a store with a 502 while clearing vectors
    for an asset that has none. The count is not weaker than
    the delete it guards: ``_delete_by_query`` also finds its documents through a
    near-real-time search, so a document the count cannot see, the delete could not
    have deleted either.
    """
    client = _get_opensearch_client()
    query = {"query": {"term": {"asset_id": asset_id}}}
    existing = client.count(
        index=index, body=query, request_timeout=_OPENSEARCH_REQUEST_TIMEOUT_SECONDS
    )
    if int(existing.get("count", 0)) == 0:
        return 0
    response = client.delete_by_query(
        index=index,
        body=query,
        refresh=True,
        conflicts="proceed",
        request_timeout=_OPENSEARCH_REQUEST_TIMEOUT_SECONDS,
    )
    return int(response.get("deleted", 0))


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


def put_vectors(*, target: RouteTarget, records: list[VectorRecord]) -> int:
    """Write records to the route target's backend.

    Args:
        target: A resolved, writable route target. The backend is taken from its
            ``target_kind`` and the address from its ``write_target``, so the two
            cannot disagree.
        records: Validated records.

    Returns:
        Number of vectors written.

    Raises:
        VectorStoreError: The target is not writable, has no address, names an
            unsupported kind, or the backend reported a failure.
    """
    address = _writable_target(target)
    dimension = len(records[0].vector) if records else None

    logger.info(
        "Writing vectors",
        extra={
            "target_kind": target.target_kind,
            "index_id": target.index_id,
            "write_target": address,
            "vector_count": len(records),
        },
    )

    if target.target_kind == TargetKind.S3_VECTOR_INDEX.value:
        return _s3v_put(address, records)
    if target.target_kind in (
        TargetKind.OPENSEARCH_ALIAS.value,
        TargetKind.OPENSEARCH_INDEX.value,
    ):
        return _opensearch_put(address, records, expected_dimension=dimension)
    raise VectorStoreError(f"unsupported route target kind '{target.target_kind}'")


def delete_asset_vectors(*, target: RouteTarget, asset_id: str) -> int:
    """Delete every vector belonging to an asset from the route target.

    Used both to replace an asset's vectors before a re-embed (segment counts
    change between model versions, so stale clip keys would otherwise linger and
    keep matching) and to clean up when an asset is deleted.

    Args:
        target: A resolved route target. Addresses its ``read_target`` — see
            :func:`_readable_target` for why deletes follow reads.
        asset_id: Asset whose vectors are removed.

    Returns:
        Number of vectors deleted.

    Raises:
        VectorStoreError: The target has no address, names an unsupported kind, or
            the backend reported a failure.
    """
    if not asset_id:
        raise VectorStoreError("asset_id is required")
    address = _readable_target(target)

    if target.target_kind == TargetKind.S3_VECTOR_INDEX.value:
        return _s3v_delete_by_asset(address, asset_id)
    if target.target_kind in (
        TargetKind.OPENSEARCH_ALIAS.value,
        TargetKind.OPENSEARCH_INDEX.value,
    ):
        return _opensearch_delete_by_asset(address, asset_id)
    raise VectorStoreError(f"unsupported route target kind '{target.target_kind}'")


#: Most keys one keyed delete may name. A caller deleting more is deleting the asset,
#: which is what ``delete_asset_vectors`` is for.
MAX_DELETE_KEYS = 100


def _keys_of_asset(asset_id: str, keys: list[str]) -> list[str]:
    """``keys``, de-duplicated in order, each refused unless it belongs to ``asset_id``.

    A vector key is the asset id or starts with ``{asset_id}#`` (``vector_key``), so the
    check is exact and costs nothing. It keeps a keyed delete inside the asset the caller
    names, the same standing ``delete_asset_vectors`` requires.
    """
    if not asset_id:
        raise VectorStoreError("asset_id is required")
    out: list[str] = []
    for key in keys:
        key = str(key or "").strip()
        if not key:
            continue
        if key != asset_id and not key.startswith(f"{asset_id}#"):
            raise VectorStoreError(f"vector key {key!r} does not belong to asset {asset_id!r}")
        if key not in out:
            out.append(key)
    if len(out) > MAX_DELETE_KEYS:
        raise VectorStoreError(f"at most {MAX_DELETE_KEYS} keys per delete; got {len(out)}")
    return out


def _s3v_delete_keys(index: str, keys: list[str], tenant_id: str) -> int:
    """Delete the named keys that exist and carry ``tenant_id``; the rest are left.

    The speaker index is shared by tenants, so the keys are read back with their
    metadata first and only the caller's tenant's are deleted. An absent key is not an
    error: deleting it again is how a retried caller converges.
    """
    client = _get_s3v_client()
    bucket = _vector_bucket_name()
    response = client.get_vectors(
        vectorBucketName=bucket, indexName=index, keys=keys, returnMetadata=True
    )
    owned = [
        str(row.get("key"))
        for row in response.get("vectors") or []
        if str((row.get("metadata") or {}).get("tenant_id") or "") == tenant_id
    ]
    if owned:
        client.delete_vectors(vectorBucketName=bucket, indexName=index, keys=owned)
    return len(owned)


def _opensearch_delete_keys(index: str, keys: list[str], tenant_id: str) -> int:
    """Delete the documents with these ids that carry ``tenant_id``."""
    client = _get_opensearch_client()
    response = client.delete_by_query(
        index=index,
        body={
            "query": {
                "bool": {"filter": [{"ids": {"values": keys}}, {"term": {"tenant_id": tenant_id}}]}
            }
        },
        refresh=True,
        conflicts="proceed",
        request_timeout=_OPENSEARCH_REQUEST_TIMEOUT_SECONDS,
    )
    return int(response.get("deleted", 0))


def delete_vector_keys(
    *, target: RouteTarget, asset_id: str, keys: list[str], tenant_id: str
) -> int:
    """Delete chosen vectors of one asset by key, only those that carry ``tenant_id``.

    The keyed half of :func:`delete_asset_vectors`, for a caller that wrote some of an
    asset's vectors and must take back exactly those (a live hour's ``ack`` deleting
    voiceprints it stored and never bound to a person) without touching the rest.

    Raises:
        VectorStoreError: No asset or tenant, a key of another asset, too many keys, or
            a backend failure.
    """
    if not tenant_id:
        raise VectorStoreError("tenant_id is required")
    chosen = _keys_of_asset(asset_id, keys)
    if not chosen:
        return 0
    address = _readable_target(target)
    if target.target_kind == TargetKind.S3_VECTOR_INDEX.value:
        return _s3v_delete_keys(address, chosen, tenant_id)
    if target.target_kind in (
        TargetKind.OPENSEARCH_ALIAS.value,
        TargetKind.OPENSEARCH_INDEX.value,
    ):
        return _opensearch_delete_keys(address, chosen, tenant_id)
    raise VectorStoreError(f"unsupported route target kind '{target.target_kind}'")


# ---------------------------------------------------------------------------
# Query (phase 3 — the read half)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VectorHit:
    """One nearest neighbour, with the provenance a caller needs to use it.

    Carries the temporal fields as well as the ids because the point of a segment
    index is answering "where in this asset", and a caller that got back only an
    ``asset_id`` would have to re-fetch every hit to say anything useful.

    ``score`` is the backend's similarity, NOT a distance: higher is nearer, for
    both backends. OpenSearch KNN already reports similarity this way; the S3
    Vectors path converts, because it reports distance and mixing the two
    conventions in one field would silently invert the ranking on a fan-out.
    """

    key: str
    score: float
    asset_id: str = ""
    segment_id: str = ""
    representation_id: str = ""
    start_ms: int | None = None
    end_ms: int | None = None
    #: The plane's CANONICAL taxonomy value (``visual`` / ``audio`` / ``text``),
    #: read from the stored ``embedding_representation`` field.
    #:
    #: Deliberately not Marengo's ``embeddingOption``: the provider's vocabulary
    #: says ``transcription`` where the taxonomy says ``text``, and the two are
    #: normalized at the write boundary. Exposing the provider's
    #: word here would leak one encoder's naming into every consumer of a hit —
    #: and the field does not exist on the document, which is how an earlier
    #: version of this dataclass came back empty for every hit despite the key
    #: carrying ``#opt:transcription``.
    representation: str = ""
    modality: str = ""
    granularity: str = ""
    index_id: str = ""

    @property
    def start_seconds(self) -> float | None:
        return None if self.start_ms is None else self.start_ms / 1000.0

    @property
    def end_seconds(self) -> float | None:
        return None if self.end_ms is None else self.end_ms / 1000.0


def _hit_from_source(*, key: str, score: float, source: dict[str, Any], index_id: str) -> VectorHit:
    """Build a hit from a stored document, tolerating absent optional fields.

    Reads the same field names ``build_vector_records`` writes. A missing
    ``end_ms`` is preserved as ``None`` rather than coerced to 0 — an unknown
    duration and a zero-length clip are different facts, and the temporal
    normalizer deliberately omits the field for the former.
    """

    def _int_or_none(value: Any) -> int | None:
        if value is None or value == "":
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    return VectorHit(
        key=key,
        score=float(score),
        asset_id=str(source.get("asset_id") or ""),
        segment_id=str(source.get("segment_id") or ""),
        representation_id=str(source.get("representation_id") or ""),
        start_ms=_int_or_none(source.get("start_ms")),
        end_ms=_int_or_none(source.get("end_ms")),
        representation=str(source.get("embedding_representation") or ""),
        modality=str(source.get("modality") or ""),
        granularity=str(source.get("embedding_granularity") or ""),
        index_id=index_id,
    )


def _opensearch_query(
    index: str,
    *,
    vector: list[float],
    k: int,
    tenant_id: str,
    asset_ids: list[str] | None,
    index_id: str,
) -> list[VectorHit]:
    """Approximate nearest neighbours from an OpenSearch KNN index.

    The tenant term is a FILTER on the k-NN query rather than a post-filter. A
    post-filter would let one tenant's vectors consume the k budget and return
    fewer — or zero — of the caller's own rows while still reporting success,
    which is a cross-tenant information leak in the *ranking* even when no
    foreign document is returned.
    """
    client = _get_opensearch_client()

    filters: list[dict[str, Any]] = [{"term": {"tenant_id": tenant_id}}]
    if asset_ids:
        filters.append({"terms": {"asset_id": list(asset_ids)}})

    body = {
        "size": k,
        # Only the metadata is needed; excluding the vector keeps a k=100 response
        # from carrying 100 x 512 floats back through the Lambda for nothing.
        "_source": {"excludes": [OPENSEARCH_VECTOR_FIELD]},
        "query": {
            "knn": {
                OPENSEARCH_VECTOR_FIELD: {
                    "vector": list(vector),
                    "k": k,
                    "filter": {"bool": {"filter": filters}},
                }
            }
        },
    }

    response = client.search(index=index, body=body)
    hits = ((response or {}).get("hits") or {}).get("hits") or []
    return [
        _hit_from_source(
            key=str(hit.get("_id") or ""),
            score=hit.get("_score") or 0.0,
            source=hit.get("_source") or {},
            index_id=index_id,
        )
        for hit in hits
    ]


def _s3v_query(
    index_name: str,
    *,
    vector: list[float],
    k: int,
    tenant_id: str,
    asset_ids: list[str] | None,
    index_id: str,
) -> list[VectorHit]:
    """Approximate nearest neighbours from an S3 Vectors index.

    S3 Vectors reports **distance**, where lower is nearer, while OpenSearch
    reports similarity. This converts to similarity so ``VectorHit.score`` means
    one thing regardless of backend — without it a fan-out mixing the two would
    rank the worst S3 match above the best OpenSearch one.
    """
    client = _get_s3v_client()

    query_filter: dict[str, Any] = {"tenant_id": tenant_id}
    if asset_ids and len(asset_ids) == 1:
        # S3 Vectors metadata filtering has no `in` operator, so a multi-asset
        # restriction is applied after the fact rather than pushed down.
        query_filter["asset_id"] = asset_ids[0]

    response = client.query_vectors(
        vectorBucketName=_vector_bucket_name(),
        indexName=index_name,
        queryVector={"float32": [float(v) for v in vector]},
        topK=k,
        filter=query_filter,
        returnMetadata=True,
        returnDistance=True,
    )

    hits: list[VectorHit] = []
    for row in response.get("vectors") or []:
        metadata = row.get("metadata") or {}
        if asset_ids and str(metadata.get("asset_id") or "") not in set(asset_ids):
            continue
        distance = row.get("distance")
        similarity = 1.0 - float(distance) if distance is not None else 0.0
        hits.append(
            _hit_from_source(
                key=str(row.get("key") or ""),
                score=similarity,
                source=metadata,
                index_id=index_id,
            )
        )
    return hits


def query_vectors(
    *,
    targets: list[RouteTarget],
    vector: list[float],
    k: int,
    tenant_id: str,
    asset_ids: list[str] | None = None,
    strategy: str = "single",
) -> list[VectorHit]:
    """Nearest neighbours for ``vector`` across a route's targets.

    Addresses each target's ``read_target``, which is what makes a revision
    cutover invisible to callers: the route is repointed and the same query
    reaches the new index.

    **Fan-out takes the MAX score per key, not a rank fusion.** The vector plane's
    sibling indexes (a video's visual, audio and transcript families) are one
    joint cosine space, so their scores are directly comparable and a max is the
    exact answer a single combined index would give. Reciprocal-rank fusion would
    be strictly worse here: it discards the comparable scores it exists to work
    around. That equivalence is the reason three indexes cost nothing against one.

    A target whose ``weight`` differs from 1.0 scales its contribution, so a
    deliberately down-weighted family (an experimental encoder, say) can join a
    fan-out without dominating it.

    Args:
        targets: Resolved route targets. Empty is refused rather than returning
            no hits, because "the route has no targets" is a provisioning fault
            and an empty result set is indistinguishable from "nothing matched".
        vector: The query embedding. Its width must match the index geometry;
            a mismatch is refused by the backend rather than silently returning
            nothing.
        k: Neighbours per target.
        tenant_id: Required. Filters inside the k-NN query — see
            :func:`_opensearch_query`.
        asset_ids: Optional restriction, for "more like this, within these assets".
        strategy: ``single`` queries the first target; anything else fans out over
            all of them and merges on max score.

    Returns:
        Hits sorted by descending score.

    Raises:
        VectorStoreError: No targets, no query vector, an unaddressable target, or
            an unsupported target kind.
    """
    if not targets:
        raise VectorStoreError(
            "a vector query needs at least one route target; the route resolved to none, "
            "which means its index has not finished provisioning"
        )
    if not vector:
        raise VectorStoreError("a vector query needs a non-empty query vector")
    if not tenant_id:
        raise VectorStoreError("a vector query needs a tenant_id; an unscoped query is refused")
    if k <= 0:
        raise VectorStoreError(f"k must be positive, got {k}")

    selected = targets if strategy != "single" else targets[:1]

    merged: dict[str, VectorHit] = {}
    for target in selected:
        address = _readable_target(target)
        if target.target_kind == TargetKind.S3_VECTOR_INDEX.value:
            found = _s3v_query(
                address,
                vector=vector,
                k=k,
                tenant_id=tenant_id,
                asset_ids=asset_ids,
                index_id=target.index_id,
            )
        elif target.target_kind in (
            TargetKind.OPENSEARCH_ALIAS.value,
            TargetKind.OPENSEARCH_INDEX.value,
        ):
            found = _opensearch_query(
                address,
                vector=vector,
                k=k,
                tenant_id=tenant_id,
                asset_ids=asset_ids,
                index_id=target.index_id,
            )
        else:
            raise VectorStoreError(f"unsupported route target kind '{target.target_kind}'")

        weight = target.weight if target.weight is not None else 1.0
        for hit in found:
            scored = (
                hit if weight == 1.0 else VectorHit(**{**hit.__dict__, "score": hit.score * weight})
            )
            existing = merged.get(scored.key)
            if existing is None or scored.score > existing.score:
                merged[scored.key] = scored

    return sorted(merged.values(), key=lambda h: h.score, reverse=True)[:k]
