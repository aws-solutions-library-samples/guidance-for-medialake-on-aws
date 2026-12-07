"""Embed a search query, through the Models Service.

The query has to enter the same vector space the corpus was embedded into, which
means the same model — so this calls the Models Service rather than any provider
directly, and it passes the channel's ``model_id`` rather than a default.

**Why this is an async job and not a function call.** Marengo implements no
``InvokeModel``: it is async-only, and ``POST /models/embed`` rejects a synchronous
request for it with ``409 ASYNC_REQUIRED`` rather than quietly answering in a
different shape. So embedding a query is submit-then-poll. Measured against
Marengo 3 on a real deployment, a short text embed completes in about 5 seconds
end to end; through the job worker it is that plus scheduling.

That is the honest cost of querying a joint multimodal space with text, and it
cannot be optimised away by choosing a faster encoder: a query embedded by a
different model produces cosine scores that are numbers without being distances.
It ranks confidently and wrongly, with nothing in the results to reveal it. So the
options are this latency or no cross-modal search, and the mitigations are caching
(below) and, eventually, a synchronous encoder that shares Marengo's space.

**The cache is per warm container, and that is a deliberate first step.** A repeated
query inside a warm Lambda is free; a cold one pays the full cost. A shared cache
(DynamoDB, keyed by tenant + model + digest, with a TTL) is the obvious next move
and is not implemented here — noted rather than silently skipped, because "search
takes five seconds sometimes" is exactly the kind of behaviour that gets diagnosed
three times before someone finds the cause.

**semantic retrieval)**
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

__all__ = [
    "QueryEmbeddingError",
    "embed_query",
    "embed_query_with_source",
    "model_reference",
    "reset_cache",
]

#: Warm-container cache: ``(model_id, digest) -> vector``.
#:
#: Keyed by a digest of the text rather than the text, so a long query does not
#: hold a long key, and bounded below so a pathological caller cannot grow it
#: without limit inside one container.
_CACHE: dict[tuple[str, str], list[float]] = {}
_CACHE_MAX_ENTRIES = 256

#: Seconds between polls of the job. Small enough that a ~5 s embed is not rounded
#: up much, large enough not to spend the budget on round trips.
_POLL_INTERVAL_SECONDS = 0.75


class QueryEmbeddingError(RuntimeError):
    """Raised when a query cannot be embedded. The reason reaches the channel outcome."""


#: ``provider/model`` — the Models Service's qualified reference. The provider segment
#: is a bare lowercase identifier, which is what keeps a Bedrock ARN
#: (``arn:aws:bedrock:…:inference-profile/x``) from being misread as one: its text before
#: the first slash contains colons.
_QUALIFIED_REFERENCE = re.compile(r"^([a-z][a-z0-9-]*)/(.+)$")


def model_reference(model: str) -> dict[str, str]:
    """The ``model`` field for a Models Service request.

    A bare id is a Bedrock model — what every channel carried before providers other
    than Bedrock could build a corpus. ``twelvelabs/marengo3.5`` names its provider.
    """
    match = _QUALIFIED_REFERENCE.match(model)
    if match:
        return {"providerId": match.group(1), "providerModelId": match.group(2)}
    return {"providerId": "bedrock", "providerModelId": model}


def reset_cache() -> None:
    """Drop the warm-container cache. For tests, and for a deliberate flush."""
    _CACHE.clear()


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _remember(key: tuple[str, str], vector: list[float]) -> None:
    if len(_CACHE) >= _CACHE_MAX_ENTRIES:
        # FIFO-ish eviction: drop the oldest inserted key. Not an LRU, because
        # tracking recency costs more than it saves for a cache this small, and the
        # access pattern (a burst of identical queries) is served either way.
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = vector


def embed_query(
    text: str,
    model_id: str,
    *,
    tenant_id: str,
    deadline_seconds: float = 20.0,
) -> list[float]:
    """The query's embedding, in ``model_id``'s space.

    Args:
        text: The query, embedded as written. No expansion or rewriting — the space
            was built from natural language, and rewriting silently changes what
            "similar" means.
        model_id: The model the INDEX was built with, carried on the channel. Not a
            default: see the module docstring.
        tenant_id: Passed through for attribution and cost accounting.
        deadline_seconds: Total budget for submit plus polling. On expiry this raises
            rather than returning a partial or a zero vector — a zero vector is a
            valid k-NN query that returns arbitrary nearest neighbours, which would
            look like working semantic search returning irrelevant results.

    Returns:
        The embedding.

    Raises:
        QueryEmbeddingError: No Models Service URL configured, the submit failed, the
            job failed, or the deadline expired.
    Note the cache key is ``(model_id, digest(text))`` and deliberately does NOT include
    ``tenant_id``, even though that argument is required. The cached value is a pure
    function of the text and the model — it encodes the caller's own query and carries no
    tenant data — so two tenants embedding the same words in the same space genuinely have
    the same answer, and scoping the key per tenant would multiply cold misses (each one a
    real Models call) to separate values that are identical by construction. What that
    does leave is a narrow timing signal: a tenant sharing a warm container could learn
    that SOME tenant recently embedded a phrase they guessed exactly. That is recorded
    rather than designed away, because the mitigation costs a Models call per tenant per
    distinct query.
    """
    return embed_query_with_source(
        text, model_id, tenant_id=tenant_id, deadline_seconds=deadline_seconds
    )[0]


def embed_query_with_source(
    text: str,
    model_id: str,
    *,
    tenant_id: str,
    deadline_seconds: float = 20.0,
) -> tuple[list[float], str]:
    """:func:`embed_query`, plus where the vector came from: ``memory``, ``table`` or ``model``.

    Three tiers. This container's dict, then the shared ``QUERYVECTOR#`` row every search
    container reads (so a new container does not pay ~730 ms for a query the deployment has
    already embedded), then the Models Service, whose answer is written to both.
    """
    key = (model_id, _digest(text))
    cached = _CACHE.get(key)
    if cached is not None:
        return cached, "memory"
    shared_key = _shared_key(model_id, key[1])
    shared = _shared_load(tenant_id, shared_key)
    if shared is not None:
        _remember(key, shared)
        return shared, "table"
    vector = _embed_with_model(
        text, model_id, key=key, tenant_id=tenant_id, deadline_seconds=deadline_seconds
    )
    _shared_save(tenant_id, shared_key, vector)
    return vector, "model"


def _shared_key(model_id: str, digest: str) -> str:
    """The shared row key: model and text digest, hashed so a long model id stays bounded."""
    return hashlib.sha256(f"{model_id}\n{digest}".encode()).hexdigest()


def _shared_configured() -> bool:
    """The shared tier needs the search result-set table; without it (tests, local) skip it."""
    return bool(os.environ.get("SEARCH_RESULT_SET_TABLE_NAME"))


def _shared_load(tenant_id: str, key: str) -> list[float] | None:
    if not _shared_configured():
        return None
    try:
        from infra import result_set_store  # noqa: PLC0415 — boto3 resource, built lazily

        return result_set_store.load_query_vector(tenant_id, key)
    except Exception:  # noqa: BLE001 — a cache read never fails a search
        logger.info("Shared query-vector read failed; embedding instead", exc_info=True)
        return None


def _shared_save(tenant_id: str, key: str, vector: list[float]) -> None:
    if not _shared_configured():
        return
    try:
        from infra import result_set_store  # noqa: PLC0415

        result_set_store.save_query_vector(tenant_id, key, vector)
    except Exception:  # noqa: BLE001 — best effort
        logger.info("Shared query-vector write failed", exc_info=True)


def _embed_with_model(
    text: str,
    model_id: str,
    *,
    key: tuple[str, str],
    tenant_id: str,
    deadline_seconds: float,
) -> list[float]:
    """The Models Service call (sync, or async on a 409), remembered in this container."""

    if not base_url_configured():
        raise QueryEmbeddingError(
            "no Models Service URL is configured, so a query cannot be embedded"
        )

    from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy, and the test seam

    started = time.monotonic()
    submit_url = service_url(ServicePaths.MODELS, "/embed")
    headers = {
        "X-Source-Service": "search-service",
        "X-Tenant-ID": tenant_id,
        "Content-Type": "application/json",
    }
    body = json.dumps(
        {
            "model": model_reference(model_id),
            # SYNCHRONOUS FIRST, and this is the whole latency story for semantic
            # search. This used to force `async: true` on the reasoning that the
            # inline path "would be rejected with 409 for an async-only model". That
            # premise went stale once the Models Service learned to serve Marengo
            # text embeds through Bedrock's native (non-async) shape, and the cost of
            # not noticing was severe: MEASURED on a dev environment,
            # `twelvelabs.marengo-embed-3-0-v1:0` took **14,566 ms** via
            # submit-then-poll versus **~900 ms** returning the same 512-dim vector
            # inline. The async submit itself answers in under a second — with
            # `estimatedCompletionSeconds: 120` — so essentially all of that 14 s was
            # the poll loop waiting on a job that never needed to be a job.
            #
            # A model that genuinely cannot do this still answers 409, which is
            # handled below by retrying asynchronously rather than failing. So the
            # async path is preserved as a FALLBACK for the models that need it,
            # instead of being imposed on the models that do not.
            "async": False,
            "input": {"items": [{"id": "query", "modality": "text", "content": {"text": text}}]},
        }
    )

    try:
        response = signed_request(
            "POST", submit_url, headers=headers, body=body, timeout=deadline_seconds
        )
    except Exception as exc:  # noqa: BLE001
        raise QueryEmbeddingError(f"embedding submit failed in transport: {exc}") from exc

    if response.status_code == 409:
        # This model is async-only. Re-submit as a job and poll, which is what the
        # gateway used to do unconditionally.
        logger.info(
            "Model rejected a synchronous embed; falling back to the async job path",
            extra={"model_id": model_id},
        )
        async_body = json.dumps(
            {
                "model": model_reference(model_id),
                "async": True,
                "input": {
                    "items": [{"id": "query", "modality": "text", "content": {"text": text}}]
                },
            }
        )
        try:
            # The REMAINING budget, not a fresh one. `deadline_seconds` is the whole
            # embedding budget for the search, and the synchronous attempt above has
            # already spent part of it; handing this call the full figure again lets one
            # 409 fallback consume up to twice the budget before polling even starts, at
            # which point `_poll_for_vector` computes a negative remaining and fails
            # immediately — so the caller waits twice as long to be told it timed out.
            remaining = deadline_seconds - (time.monotonic() - started)
            if remaining <= 0:
                raise QueryEmbeddingError(
                    f"embedding budget of {deadline_seconds:.0f}s was spent on the "
                    f"synchronous attempt for model {model_id!r}; no time left to retry "
                    "asynchronously"
                )
            response = signed_request(
                "POST", submit_url, headers=headers, body=async_body, timeout=remaining
            )
        except QueryEmbeddingError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise QueryEmbeddingError(
                f"async embedding submit failed in transport after a 409: {exc}"
            ) from exc
        if response.status_code == 409:
            raise QueryEmbeddingError(
                f"model {model_id!r} rejected BOTH a synchronous and an async embed with 409; "
                "the request shape is wrong for this model rather than the model being "
                "unavailable"
            )

    if not 200 <= response.status_code < 300:
        # 403 here means the service registry ceiling does not grant `models:invoke`.
        raise QueryEmbeddingError(
            f"embedding submit returned {response.status_code} for model {model_id!r}"
        )

    payload: dict[str, Any] = (response.json() or {}).get("data") or {}

    # A 200 means the model had a synchronous path after all, and the vector is
    # already here. Handled rather than assumed away: whether a model is async-only
    # is the catalog's fact, not this module's, and it can change under us.
    inline = _vector_from_embeddings(payload)
    if inline is not None:
        _remember(key, inline)
        return inline

    job_id = str(payload.get("jobId") or "")
    if not job_id:
        raise QueryEmbeddingError(
            "embedding response carried neither an inline embedding nor a jobId"
        )

    vector = _poll_for_vector(
        job_id,
        headers=headers,
        started=started,
        deadline_seconds=deadline_seconds,
        signed_request=signed_request,
    )
    _remember(key, vector)
    logger.info(
        "Query embedded",
        extra={
            "model_id": model_id,
            "dimensions": len(vector),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        },
    )
    return vector


def _poll_for_vector(
    job_id: str,
    *,
    headers: dict[str, str],
    started: float,
    deadline_seconds: float,
    signed_request: Any,
) -> list[float]:
    """Poll the job until it carries an embedding, or the budget runs out."""
    status_url = service_url(ServicePaths.MODELS, f"/jobs/{job_id}")

    while True:
        remaining = deadline_seconds - (time.monotonic() - started)
        if remaining <= 0:
            raise QueryEmbeddingError(
                f"embedding job {job_id} did not finish within {deadline_seconds:.0f}s"
            )

        try:
            response = signed_request("GET", status_url, headers=headers, timeout=remaining)
        except Exception as exc:  # noqa: BLE001
            raise QueryEmbeddingError(f"polling embedding job {job_id} failed: {exc}") from exc

        if not 200 <= response.status_code < 300:
            raise QueryEmbeddingError(
                f"embedding job {job_id} status returned {response.status_code}"
            )

        payload: dict[str, Any] = (response.json() or {}).get("data") or {}
        status = str(payload.get("status") or "").upper()

        if status in {"FAILED", "CANCELLED", "CANCELED"}:
            raise QueryEmbeddingError(
                f"embedding job {job_id} ended {status}: {payload.get('error') or 'no reason given'}"
            )

        vector = _vector_from_embeddings(payload)
        if vector is not None:
            return vector

        if status in {"COMPLETE", "COMPLETED", "SUCCEEDED"}:
            # Terminal but carrying nothing usable. Raised rather than returning an
            # empty vector: an empty query vector would be refused downstream with a
            # less specific message, and a zero-filled one would silently return
            # arbitrary neighbours.
            raise QueryEmbeddingError(
                f"embedding job {job_id} completed with no embedding in its result"
            )

        time.sleep(min(_POLL_INTERVAL_SECONDS, max(remaining, 0.0)))


def _vector_from_embeddings(payload: dict[str, Any]) -> list[float] | None:
    """The first embedding vector in a Models Service payload, if present.

    Tolerates the shapes the service actually returns — a top-level ``embeddings``
    list, or one nested under ``result`` for a completed job — because the inline and
    job-completion responses are different envelopes around the same fact, and
    reading only one of them would work in tests and fail in exactly one of the two
    live paths.
    """
    for container in (payload, payload.get("result") or {}):
        if not isinstance(container, dict):
            continue
        embeddings = container.get("embeddings")
        if not isinstance(embeddings, list) or not embeddings:
            continue
        first = embeddings[0]
        if isinstance(first, dict):
            values = first.get("embedding") or first.get("vector")
            if isinstance(values, list) and values:
                return [float(v) for v in values]
        elif isinstance(first, list) and first:
            return [float(v) for v in first]
    return None
