"""Speaker voiceprint vectors — delete and enumerate.

The entities domain owns ``voice`` evidence rows, so it owns deleting the vectors
behind them: on detach, on the 20-per-person cap, on retention, on ``EntityDeleted``,
on identity and tenant erasure, and on the tenant switching voiceprints off. The same
split as faces, where the erasure worker calls Rekognition.

The vectors live in ONE S3 Vectors index shared by tenants (``vec-s3-0010``, route
alias ``audio-speaker-segment``); every vector carries ``tenant_id`` metadata. The IAM
grant names exactly that index, and this adapter refuses any other, so a pointer that
names another index can never delete a different kind of vector.

Deleting an absent key is success (``DeleteVectors`` is idempotent), so every caller
can be retried.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: The physical speaker index, and the logical names a pointer may use for it.
SPEAKER_INDEX = os.environ.get("VOICE_VECTOR_INDEX", "vec-s3-0010")
_SPEAKER_INDEX_ALIASES = frozenset({"vidx-audio-speaker-segment", "audio-speaker-segment"})

#: ``DeleteVectors`` and ``ListVectors`` both cap a call at 500.
_BATCH = 500

_client: Any = None


class VoiceVectorError(RuntimeError):
    """A voice vector call that cannot be carried out (configuration or refusal)."""


def _s3vectors() -> Any:
    global _client
    if _client is None:
        _client = boto3.client("s3vectors")
    return _client


def _bucket() -> str:
    name = os.environ.get("S3_VECTOR_BUCKET_NAME", "")
    if not name:
        raise VoiceVectorError(
            "S3_VECTOR_BUCKET_NAME is not configured; voice vectors are unaddressable"
        )
    return name


def physical_index(vector_index_id: str) -> str:
    """The physical index a pointer's ``vector_index_id`` names, or raise.

    Only the speaker index is accepted. A row naming another index is a defect in its
    producer, and deleting from that index would remove vectors this domain does not
    own.
    """
    value = (vector_index_id or "").strip()
    if value == SPEAKER_INDEX or value in _SPEAKER_INDEX_ALIASES:
        return SPEAKER_INDEX
    raise VoiceVectorError(
        f"voice evidence names vector index {value!r}; only the speaker index "
        f"{SPEAKER_INDEX!r} holds voiceprints"
    )


def pointers_of(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """``(physical_index, vector_key)`` for every voice row with a usable pointer."""
    out: list[tuple[str, str]] = []
    for row in rows:
        if row.get("modality") != "voice":
            continue
        pointer = row.get("pointer") or {}
        key = str(pointer.get("vector_key") or "")
        if not key:
            continue
        out.append((physical_index(str(pointer.get("vector_index_id") or "")), key))
    return out


def delete_keys(pointers: list[tuple[str, str]]) -> int:
    """Delete vectors by key, batched per index. Returns how many keys were sent."""
    by_index: dict[str, list[str]] = {}
    for index, key in pointers:
        by_index.setdefault(index, [])
        if key not in by_index[index]:
            by_index[index].append(key)
    sent = 0
    bucket = _bucket() if by_index else ""
    for index, keys in by_index.items():
        for start in range(0, len(keys), _BATCH):
            chunk = keys[start : start + _BATCH]
            _s3vectors().delete_vectors(vectorBucketName=bucket, indexName=index, keys=chunk)
            sent += len(chunk)
    return sent


def tenant_keys(tenant_id: str) -> list[str]:
    """Every speaker-index key whose metadata names ``tenant_id``.

    ``ListVectors`` has no metadata filter, so this walks the whole index, the same
    accepted cost as ``_s3v_delete_by_asset``. Used only by tenant erasure and the
    tenant purge, the completeness pass after the row-driven deletes.
    """
    if not tenant_id:
        raise VoiceVectorError("a tenant voice walk needs a tenant id")
    bucket = _bucket()
    found: list[str] = []
    token: str | None = None
    while True:
        kwargs: dict[str, Any] = {
            "vectorBucketName": bucket,
            "indexName": SPEAKER_INDEX,
            "maxResults": _BATCH,
            "returnMetadata": True,
        }
        if token:
            kwargs["nextToken"] = token
        response = _s3vectors().list_vectors(**kwargs)
        for vector in response.get("vectors") or []:
            metadata = vector.get("metadata") or {}
            if str(metadata.get("tenant_id") or "") == tenant_id and vector.get("key"):
                found.append(str(vector["key"]))
        token = response.get("nextToken")
        if not token:
            return found


def delete_tenant_vectors(tenant_id: str) -> int:
    """The completeness pass: delete every speaker vector of the tenant."""
    keys = tenant_keys(tenant_id)
    deleted = delete_keys([(SPEAKER_INDEX, key) for key in keys])
    logger.info(
        "Deleted a tenant's remaining voice vectors",
        extra={"tenant_id": tenant_id, "vectors_deleted": deleted},
    )
    return deleted
