"""DynamoDB store for materialized result sets.

    PK = TENANT#{tenant_id}   SK = RESULTSET#{key}       TTL = expires_at
    PK = TENANT#{tenant_id}   SK = ROUTERANSWER#{key}    TTL = expires_at
    PK = TENANT#{tenant_id}   SK = QUERYVECTOR#{key}     TTL = expires_at

**The tenant is the PARTITION KEY, not merely part of the hashed key.** It is in both, and
the redundancy is the point: with the tenant in the partition key a cross-tenant read is
not improbable, it is unexpressible — a ``get_item`` scoped to one partition cannot return
another tenant's row whatever the hash does. The domain then checks the stored tenant a
second time (:meth:`MaterializedResultSet.for_tenant`), because the result-set design calls a cache
that outlives its isolation assumption the worst failure available here, and that is not a
place to rely on one mechanism.

**Every write is BEST EFFORT, and that is safe for one specific reason.** A failed write
means the next page misses and re-runs the pipeline — and re-running produces the IDENTICAL
ordering, because fusion's ordering is total and reproducible by construction (no dict
order, no completion order, deterministic tie-breaks). Without that property a lost cache
row would silently reshuffle page 2, and the write would have to be fatal.

**The intent router is the one input to that ordering which is NOT reproducible**, which is
why this table also holds ``ROUTERANSWER#`` rows. Measured: at temperature 0 the router's
argmax modality is stable but a non-winning weight can shift by one 0.1 step between two runs
of the same query, because llama.cpp's batched prefill is not bit-associative and its
prefix-cache reuse changes the batch shape. Caching the ANSWER — keyed on the query and prompt
version alone, since that is all it depends on — restores the property above: a re-run reuses
the same weights and therefore produces the same ordering. Without it, the guarantee this
store's best-effort writes rest on would quietly stop holding the moment routing was enabled.

**The payload is one JSON string, not a nested DynamoDB map.** Two reasons, both practical:
a map pays per-attribute overhead on several hundred rows, and DynamoDB rejects Python
floats outright — a fused ``score`` is a float, so a map would need every score stringified
and parsed back, in a second place where that could be forgotten.

"""

from __future__ import annotations

import json
import os
import struct
import time
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import BotoCoreError, ClientError
from domain.result_set import (
    RESULT_SET_TTL_SECONDS,
    MaterializedResultSet,
)

logger = Logger(child=True)

RESULT_SET_TABLE_ENV_VAR = "SEARCH_RESULT_SET_TABLE_NAME"

_SK_PREFIX = "RESULTSET#"

#: Sibling namespace for cached router answers. Same table and same tenant partition rather
#: than a new table: the isolation argument, the TTL mechanism and the operational surface are
#: all already here, and a second table would duplicate three things to store one small object.
_ROUTER_SK_PREFIX = "ROUTERANSWER#"

#: Sibling namespace for query embeddings, shared by every search container. Same reasoning as
#: the router answers: one small object per key, the TTL and tenant partition already exist.
_QUERY_VECTOR_SK_PREFIX = "QUERYVECTOR#"

#: How long a query vector is kept. A text embedded by one model version is the same vector
#: every time (the model id is in the key), so this bounds storage, not staleness.
QUERY_VECTOR_TTL_SECONDS = 30 * 24 * 3600

#: Largest payload this store will write, in bytes.
#:
#: DynamoDB's item ceiling is 400 KB. Stopping well short of it means an oversized set is
#: DECLINED rather than raising mid-write: a decline degrades to a cache miss, which
#: re-runs the pipeline and returns the same ordering, whereas a raise would fail a search
#: that already has its answer. Reachable in principle — ``MAX_FUSION_DEPTH`` is 1000 rows
#: and ids are author-controlled — so it is a real branch, not a defensive one.
_MAX_PAYLOAD_BYTES = 300_000

_dynamodb = boto3.resource("dynamodb")


def _table() -> Any:
    return _dynamodb.Table(os.environ.get(RESULT_SET_TABLE_ENV_VAR, ""))


def _pk(tenant_id: str) -> str:
    return f"TENANT#{tenant_id}"


def _sk(key: str) -> str:
    return f"{_SK_PREFIX}{key}"


def save(result_set: MaterializedResultSet, *, ttl_seconds: int = RESULT_SET_TTL_SECONDS) -> bool:
    """Store a materialized ordering. Returns whether it was stored.

    Never raises. A cache write is not part of answering the request — the caller already
    holds the ordering — so a failure here must cost a later page one re-run, not this
    request its answer. The boolean is returned rather than swallowed silently so the
    caller can report it if it ever matters.
    """
    payload = json.dumps(result_set.as_dict(), separators=(",", ":"), default=str)
    if len(payload.encode("utf-8")) > _MAX_PAYLOAD_BYTES:
        logger.warning(
            "Result set too large to cache; later pages will re-materialize.",
            extra={
                "tenant_id": result_set.tenant_id,
                "rows": len(result_set.rows),
                "bytes": len(payload),
            },
        )
        return False

    try:
        _table().put_item(
            Item={
                "PK": _pk(result_set.tenant_id),
                "SK": _sk(result_set.key),
                "payload": payload,
                # Absolute epoch seconds, which is what DynamoDB's TTL reads. A relative
                # value would silently never expire.
                "expires_at": int(time.time()) + int(ttl_seconds),
            }
        )
        return True
    except ClientError as exc:
        logger.warning(
            "Could not cache a result set; later pages will re-materialize.",
            extra={"tenant_id": result_set.tenant_id, "error": str(exc)},
        )
        return False


def load(tenant_id: str, key: str) -> MaterializedResultSet | None:
    """Read a materialized ordering, or ``None`` on any miss.

    ``None`` covers every failure mode on purpose — absent row, expired row, unreadable
    payload, DynamoDB error — because they all have the same correct response: re-run the
    pipeline. A miss is a latency event, never an empty page and never an error.

    An EXPIRED row is treated as absent even when DynamoDB has not swept it yet. TTL
    deletion is asynchronous and can lag by hours, so trusting the sweep would serve an
    ordering past the staleness bound the TTL exists to enforce.

    Raises:
        ResultSetTenantMismatch: propagated deliberately from
            :meth:`MaterializedResultSet.for_tenant`. Every other problem is a miss; this
            one is not, because quietly re-running the pipeline would hide the fact that a
            row was reachable under the wrong tenant.
    """
    try:
        response = _table().get_item(Key={"PK": _pk(tenant_id), "SK": _sk(key)})
    except ClientError as exc:
        logger.warning(
            "Could not read a cached result set; re-materializing.",
            extra={"tenant_id": tenant_id, "error": str(exc)},
        )
        return None

    item = response.get("Item")
    if not item:
        return None

    expires_at = item.get("expires_at")
    if expires_at is not None and int(expires_at) <= int(time.time()):
        # DynamoDB's TTL sweep is asynchronous and may lag by hours. Trusting it would
        # serve an ordering past the bound the TTL exists to enforce.
        return None

    raw = item.get("payload")
    if not isinstance(raw, str):
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning(
            "Cached result set payload was unreadable; re-materializing.",
            extra={"tenant_id": tenant_id},
        )
        return None
    if not isinstance(payload, dict):
        return None

    return MaterializedResultSet.from_dict(payload).for_tenant(tenant_id)


def delete(tenant_id: str, key: str) -> None:
    """Drop one cached ordering. Never raises — an undeletable cache row expires anyway."""
    try:
        _table().delete_item(Key={"PK": _pk(tenant_id), "SK": _sk(key)})
    except ClientError as exc:  # pragma: no cover — nothing to do about it
        logger.warning(
            "Could not delete a cached result set; it will expire.",
            extra={"tenant_id": tenant_id, "error": str(exc)},
        )


# ---------------------------------------------------------------------------
# Router answers
# ---------------------------------------------------------------------------
# A routed answer is a handful of floats, so none of the result-set machinery above applies:
# no size ceiling worth enforcing, no float problem (they are serialized in the same JSON
# string), no ordering to validate. What it shares is the reason it exists — see the module
# docstring on why the ROUTER is the one non-reproducible input to a materialized ordering.


def _router_sk(key: str) -> str:
    return f"{_ROUTER_SK_PREFIX}{key}"


def save_router_answer(
    tenant_id: str,
    key: str,
    answer: dict[str, Any],
    *,
    ttl_seconds: int = 3600,
) -> bool:
    """Store one routed answer. Best effort; returns whether it was written.

    Best effort for the usual reason, with an unusual consequence: a failed write does not cost
    a page, it costs the NEXT re-run its reproducibility. That is a real cost and still not
    worth failing a search over — the search already has its answer, and the ordering it
    produced is a good one.
    """
    try:
        _table().put_item(
            Item={
                "PK": _pk(tenant_id),
                "SK": _router_sk(key),
                "tenant_id": tenant_id,
                "answer": json.dumps(answer, separators=(",", ":"), default=str),
                # Absolute epoch seconds, which is what DynamoDB's TTL reads.
                "expires_at": int(time.time()) + int(ttl_seconds),
            }
        )
        return True
    except (ClientError, BotoCoreError, ValueError, TypeError) as exc:
        logger.info("Router answer not cached: %s", exc)
        return False


def load_router_answer(tenant_id: str, key: str) -> dict[str, Any] | None:
    """Read one routed answer, or ``None``.

    An EXPIRED row is treated as absent even when DynamoDB has not swept it yet, for the same
    reason the result-set loader does it: the TTL sweep is asynchronous and can lag by hours,
    and trusting it would reuse a routing decision past the staleness bound the TTL exists to
    enforce — which for this row means serving a ranking derived from a model or prompt version
    that may since have been re-pinned.
    """
    try:
        item = _table().get_item(Key={"PK": _pk(tenant_id), "SK": _router_sk(key)}).get("Item")
    except (ClientError, BotoCoreError) as exc:
        logger.info("Router answer cache read failed: %s", exc)
        return None
    if not item:
        return None

    expires_at = item.get("expires_at")
    if expires_at is not None and int(expires_at) <= int(time.time()):
        return None
    # The tenant is checked a second time even though it is the partition key, mirroring
    # `MaterializedResultSet.for_tenant`: a cache that outlives its isolation assumption is not
    # a place to rely on one mechanism.
    if item.get("tenant_id") != tenant_id:
        logger.warning("Router answer row tenant mismatch; treating as absent")
        return None

    try:
        parsed = json.loads(item.get("answer") or "{}")
    except (ValueError, TypeError) as exc:
        logger.info("Router answer row is not decodable (%s); treating as absent", exc)
        return None
    return parsed if isinstance(parsed, dict) else None


# ---------------------------------------------------------------------------
# Query vectors
# ---------------------------------------------------------------------------
# A query embedding costs a Models Service call (~730 ms for Marengo 3.0) and the in-process
# cache in `query_embedding_gateway` dies with its container, so every new container paid it
# again for queries the deployment had already embedded. These rows make the vector shared.
# Packed float64 rather than JSON: 4 KB for 512 dimensions, and the bytes round-trip exactly.


def _query_vector_sk(key: str) -> str:
    return f"{_QUERY_VECTOR_SK_PREFIX}{key}"


def save_query_vector(
    tenant_id: str, key: str, vector: list[float], *, ttl_seconds: int = QUERY_VECTOR_TTL_SECONDS
) -> bool:
    """Store one query vector. Best effort: a failed write costs the next container one embed."""
    try:
        _table().put_item(
            Item={
                "PK": _pk(tenant_id),
                "SK": _query_vector_sk(key),
                "tenant_id": tenant_id,
                "dims": len(vector),
                "vector": struct.pack(f"<{len(vector)}d", *vector),
                "expires_at": int(time.time()) + int(ttl_seconds),
            }
        )
        return True
    except (ClientError, BotoCoreError, ValueError, TypeError, struct.error) as exc:
        logger.info("Query vector not cached: %s", exc)
        return False


def load_query_vector(tenant_id: str, key: str) -> list[float] | None:
    """Read one query vector, or ``None`` (absent, expired, foreign tenant, or undecodable)."""
    try:
        item = (
            _table().get_item(Key={"PK": _pk(tenant_id), "SK": _query_vector_sk(key)}).get("Item")
        )
    except (ClientError, BotoCoreError) as exc:
        logger.info("Query vector cache read failed: %s", exc)
        return None
    if not item:
        return None
    expires_at = item.get("expires_at")
    if expires_at is not None and int(expires_at) <= int(time.time()):
        return None
    if item.get("tenant_id") != tenant_id:
        logger.warning("Query vector row tenant mismatch; treating as absent")
        return None
    try:
        raw = item.get("vector")
        raw = bytes(raw.value if hasattr(raw, "value") else raw)
        dims = int(item.get("dims") or 0)
        if dims <= 0 or len(raw) != dims * 8:
            return None
        return list(struct.unpack(f"<{dims}d", raw))
    except (TypeError, ValueError, struct.error) as exc:
        logger.info("Query vector row is not decodable (%s); treating as absent", exc)
        return None
