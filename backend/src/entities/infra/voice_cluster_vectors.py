"""Voice cluster centroids in S3 Vectors.

One vector per active cluster of the tenant voice registry, key =
``{tenant_id}#{cluster_id}``, metadata ``{tenant_id, cluster_id, number}``. Cluster ids
(``vs_{n}``) come from a per-tenant counter, so every tenant has its own ``vs_1``; the
index is shared by all tenants, so the key carries the tenant and no put or delete by
one tenant can reach another tenant's centroid. The index (``vec-s3-voice-cluster``) is
dedicated and route-less: no indexes-domain declaration names it, so no pipeline or
search profile can query it, and only the entities domain's roles hold a grant on it.
This adapter refuses any other index, so the speaker sentence index can never be
written through it.

Every query filters on ``tenant_id``. Deleting an absent key is success, so every
caller can be retried.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: The cluster index, from the stack's environment.
CLUSTER_INDEX = os.environ.get("VOICE_CLUSTER_INDEX", "vec-s3-voice-cluster")
_EXPECTED_INDEX = "vec-s3-voice-cluster"

#: ``DeleteVectors``, ``PutVectors`` and ``ListVectors`` cap a call at 500.
_BATCH = 500

_client: Any = None


class VoiceClusterVectorError(RuntimeError):
    """A cluster vector call that cannot be carried out (configuration)."""


def _s3vectors() -> Any:
    global _client  # noqa: PLW0603
    if _client is None:
        _client = boto3.client("s3vectors")
    return _client


def _bucket() -> str:
    name = os.environ.get("S3_VECTOR_BUCKET_NAME", "")
    if not name:
        raise VoiceClusterVectorError(
            "S3_VECTOR_BUCKET_NAME is not configured; cluster vectors are unaddressable"
        )
    return name


def _index() -> str:
    """The cluster index, or raise: this adapter writes nowhere else."""
    if CLUSTER_INDEX != _EXPECTED_INDEX:
        raise VoiceClusterVectorError(
            f"VOICE_CLUSTER_INDEX names {CLUSTER_INDEX!r}; only {_EXPECTED_INDEX!r} holds "
            "voice cluster centroids"
        )
    return CLUSTER_INDEX


def vector_key(tenant_id: str, cluster_id: str) -> str:
    """The tenant-unique vector key of one cluster.

    A tenant id never contains ``#`` (``shared_utilities.entity_keys.tenant_pk`` rejects
    it), so the first ``#`` always separates the tenant from the cluster id.
    """
    if not tenant_id or "#" in tenant_id:
        raise VoiceClusterVectorError("a cluster vector key needs a tenant id without '#'")
    if not cluster_id:
        raise VoiceClusterVectorError("a cluster vector key needs a cluster id")
    return f"{tenant_id}#{cluster_id}"


def _cluster_of(tenant_id: str, key: str) -> str | None:
    """The cluster id inside one of the tenant's vector keys, or ``None``."""
    prefix = f"{tenant_id}#"
    if not key.startswith(prefix) or len(key) == len(prefix):
        return None
    return key[len(prefix) :]


def query(tenant_id: str, vector: list[float], top_k: int = 10) -> list[tuple[str, float]]:
    """``(cluster id, cosine similarity)`` of the tenant's nearest clusters.

    S3 Vectors reports cosine DISTANCE, so the score is ``1 - distance``.
    """
    if not tenant_id:
        raise VoiceClusterVectorError("a cluster query needs a tenant id")
    response = _s3vectors().query_vectors(
        vectorBucketName=_bucket(),
        indexName=_index(),
        queryVector={"float32": [float(v) for v in vector]},
        topK=int(top_k),
        filter={"tenant_id": tenant_id},
        returnMetadata=True,
        returnDistance=True,
    )
    out: list[tuple[str, float]] = []
    for row in response.get("vectors") or []:
        metadata = row.get("metadata") or {}
        if str(metadata.get("tenant_id") or "") != tenant_id:
            continue
        cluster_id = _cluster_of(tenant_id, str(row.get("key") or ""))
        if cluster_id is None:
            continue
        distance = row.get("distance")
        out.append((cluster_id, 1.0 - float(distance) if distance is not None else 0.0))
    return out


def put(tenant_id: str, cluster_id: str, number: int, vector: list[float]) -> None:
    """Write (or overwrite) one cluster's centroid."""
    _s3vectors().put_vectors(
        vectorBucketName=_bucket(),
        indexName=_index(),
        vectors=[
            {
                "key": vector_key(tenant_id, cluster_id),
                "data": {"float32": [float(v) for v in vector]},
                "metadata": {
                    "tenant_id": tenant_id,
                    "cluster_id": cluster_id,
                    "number": int(number),
                },
            }
        ],
    )


def delete_clusters(tenant_id: str, cluster_ids: list[str]) -> int:
    """Delete the tenant's vectors of these clusters. Returns how many keys were sent."""
    return _delete_keys([vector_key(tenant_id, c) for c in cluster_ids if c])


def _delete_keys(keys: list[str]) -> int:
    """Delete vectors by full key. Returns how many keys were sent."""
    unique = list(dict.fromkeys(k for k in keys if k))
    if not unique:
        return 0
    bucket, index = _bucket(), _index()
    for start in range(0, len(unique), _BATCH):
        _s3vectors().delete_vectors(
            vectorBucketName=bucket, indexName=index, keys=unique[start : start + _BATCH]
        )
    return len(unique)


def tenant_keys(tenant_id: str) -> list[str]:
    """Every full vector key of ``tenant_id`` (a walk of the whole index).

    A key counts when its metadata names the tenant or it carries the tenant's key
    prefix, so a vector with damaged metadata is still found.

    ``ListVectors`` has no metadata filter. Used only by the tenant purge and tenant
    erasure, as the completeness pass after the row-driven deletes.
    """
    if not tenant_id:
        raise VoiceClusterVectorError("a tenant cluster walk needs a tenant id")
    bucket, index = _bucket(), _index()
    found: list[str] = []
    token: str | None = None
    while True:
        kwargs: dict[str, Any] = {
            "vectorBucketName": bucket,
            "indexName": index,
            "maxResults": _BATCH,
            "returnMetadata": True,
        }
        if token:
            kwargs["nextToken"] = token
        response = _s3vectors().list_vectors(**kwargs)
        for vector in response.get("vectors") or []:
            metadata = vector.get("metadata") or {}
            key = str(vector.get("key") or "")
            if key and (
                str(metadata.get("tenant_id") or "") == tenant_id
                or _cluster_of(tenant_id, key) is not None
            ):
                found.append(key)
        token = response.get("nextToken")
        if not token:
            return found


def delete_tenant_vectors(tenant_id: str) -> int:
    """Delete every cluster vector of the tenant."""
    deleted = _delete_keys(tenant_keys(tenant_id))
    logger.info(
        "Deleted a tenant's voice cluster vectors",
        extra={"tenant_id": tenant_id, "vectors_deleted": deleted},
    )
    return deleted
