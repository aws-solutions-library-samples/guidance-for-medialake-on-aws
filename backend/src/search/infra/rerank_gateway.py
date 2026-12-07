"""The seam to the Models Service for reranking: bounded, batched, and never raising.

Same contract as `entities/infra/model_gateway.py`, which this follows deliberately: **this
module never raises.** A seam that cannot answer returns ``RerankScores(ok=False)`` with a
named reason, and the route turns that into the fused order plus a degradation.

That is not defensive habit, it is the stage's whole risk posture. The fused order is ALREADY
a good answer — reranking is an enhancement over it — so any failure that turned into a 5xx
would trade a correct result for no result. There is no rerank failure worth failing a search
over.

WHY THE MODELS SERVICE AND NOT A DIRECT PROVIDER CALL
-----------------------------------------------------
The platform centralizes model access, credentials, quotas and cost attribution in one
service, and `model_reference` already filters by capability. A direct Bedrock or Cohere call
from the search domain would be a second access path with its own credentials to rotate, its
own quota to exhaust, and its own bill — discovered separately, by someone else, later.

THE BUDGET IS ON THE STAGE, NOT ON A BATCH
------------------------------------------
Batches run concurrently and share ONE deadline. A per-batch timeout would let N batches each
spend the full budget serially, so the stage's worst case would be N times what the profile
configured — and the profile's number is chosen against API Gateway's ~29 s envelope, which
the whole request has to fit inside. When the deadline passes, whatever has come back is
DISCARDED rather than partially applied: a half-scored window reorders the rows that happened
to return fast, which is a reordering by network latency wearing the model's name.

"""

from __future__ import annotations

import concurrent.futures
import json
import time
from dataclasses import dataclass, field
from typing import Any

from aws_lambda_powertools import Logger
from domain.rerank import RerankSkipReason

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

__all__ = [
    "MAX_CONCURRENT_BATCHES",
    "RERANK_BATCH_SIZE",
    "RerankScores",
    "score_documents",
]

#: Documents per request to the model.
#:
#: Cross-encoders are scored per ``(query, document)`` pair, so a batch is a latency/overhead
#: trade and not a semantic one: too small and per-request overhead dominates, too large and
#: one slow batch holds the whole stage. 25 puts a depth of 100 into four concurrent requests,
#: which is the shape the rerank sizing argument assumes.
RERANK_BATCH_SIZE = 25

#: How many batches are in flight at once.
#:
#: Bounded because the Lambda has ~1 vCPU on `API_PARALLEL` and the work is I/O-bound: more
#: sockets than this buys nothing and starts competing with the connection pool the retrieval
#: fan-out is using. It also caps the burst this one request puts on the Models Service, which
#: is shared — an unbounded fan-out here would make one deep search look like an incident to
#: every other caller.
MAX_CONCURRENT_BATCHES = 4


@dataclass(frozen=True)
class RerankScores:
    """Scores keyed by the caller's row index, or a named reason there are none."""

    ok: bool = False
    #: Keyed by the index the CALLER supplied, never by position in a batch. A batch's
    #: position is meaningless outside it, and mapping through it is how a score lands on the
    #: wrong row — a rerank ordered by mismatched scores is worse than none, because the
    #: result looks deliberate.
    scores: dict[int, float] = field(default_factory=dict)
    reason: str | None = None
    detail: str = ""
    elapsed_ms: int = 0


def _rerank_url() -> str:
    """The rerank route's absolute URL, or ``""`` when this deployment has no API base.

    Built with ``service_url(ServicePaths.MODELS, ...)`` rather than by hand, for two reasons
    that both bite silently:

    * ``PLATFORM_API_BASE_URL`` KEEPS the ``/v1`` stage the SSM parameter carries, so
      hand-writing ``f"{base}/v1/models/rerank"`` produces ``/v1/v1/models/rerank`` — an
      unmatched route, which API Gateway answers with a 403 BEFORE the authorizer runs. In a
      gateway that is deliberately fail-closed, that arrives as "the model is unavailable"
      forever.
    * ``ServicePaths`` is a closed set kept in step with the authorizer's route table, so a
      typo is an ``AttributeError`` at import rather than a 403 at runtime.

    ``base_url_configured`` rather than a bare ``get_base_url`` because reranking is genuinely
    OPTIONAL: an unset base means the stage is not offered on this deployment, which is a
    supported posture rather than a fault to raise on.
    """
    if not base_url_configured():
        return ""
    return service_url(ServicePaths.MODELS, "/rerank")


def score_documents(
    *,
    query: str,
    documents: list[tuple[int, str]],
    model_ref: str,
    tenant_id: str,
    timeout_ms: int,
) -> RerankScores:
    """Score ``(index, text)`` pairs against the query. Never raises.

    Args:
        query: The user's query text, as typed.
        documents: ``(row index, rendered text)`` from ``rerank_rendering.render_rows``.
            Rows with no text are already absent, which is why this takes pairs rather than
            a list — the indices are the caller's and must survive the round trip.
        model_ref: The Models Service alias for a model declaring the ``rerank`` capability.
        tenant_id: Scopes the call, and the cost attribution the service records.
        timeout_ms: Budget for the WHOLE stage, shared across every batch.

    Returns:
        ``RerankScores``. ``ok=False`` carries a named reason from
        :class:`~domain.rerank.RerankSkipReason` and is always survivable by the caller.
    """
    if not documents:
        return RerankScores(reason=RerankSkipReason.NO_RENDERABLE_ROWS)

    url = _rerank_url()
    if not url:
        # A deployment posture, not a failure: nobody configured a Models Service URL here.
        # Logged once at INFO rather than WARNING per request, because a warning that fires on
        # every search trains operators to ignore warnings.
        logger.info("Rerank is not configured for this deployment; returning the fused order")
        return RerankScores(
            reason=RerankSkipReason.MODEL_ERROR,
            detail=(
                "this deployment has no shared API base URL configured, so no rerank model "
                "can be reached"
            ),
        )

    batches = [
        documents[start : start + RERANK_BATCH_SIZE]
        for start in range(0, len(documents), RERANK_BATCH_SIZE)
    ]
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    started = time.monotonic()

    scores: dict[int, float] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_BATCHES) as pool:
        futures = {
            pool.submit(_score_batch, url, query, batch, model_ref, tenant_id, deadline): batch
            for batch in batches
        }
        try:
            for future in concurrent.futures.as_completed(
                futures, timeout=max(0.0, deadline - time.monotonic())
            ):
                batch_scores = future.result()
                if batch_scores is None:
                    # One batch failed. The stage fails WHOLE rather than applying the rest:
                    # a partially scored window reorders the rows that happened to succeed
                    # and leaves the others behind them, which is a reordering by which
                    # request got unlucky wearing the model's name.
                    _cancel(futures)
                    return RerankScores(
                        reason=RerankSkipReason.MODEL_ERROR,
                        detail="a rerank batch did not return scores",
                        elapsed_ms=_ms_since(started),
                    )
                scores.update(batch_scores)
        except concurrent.futures.TimeoutError:
            _cancel(futures)
            logger.warning(
                "Rerank exceeded its budget; returning the fused order",
                extra={"timeout_ms": timeout_ms, "batches": len(batches)},
            )
            return RerankScores(
                reason=RerankSkipReason.TIMED_OUT,
                detail=(
                    f"the rerank stage did not finish within {timeout_ms}ms; the fused "
                    "ordering is returned unchanged"
                ),
                elapsed_ms=_ms_since(started),
            )

    return RerankScores(ok=True, scores=scores, elapsed_ms=_ms_since(started))


def _ms_since(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _cancel(futures) -> None:
    """Cancel what has not started. In-flight requests are left to finish and be ignored.

    A thread blocked in a socket read cannot be interrupted, so cancelling it is not on offer.
    What matters is that the RESULT is discarded — the caller has already returned the fused
    order — and the Lambda will not be held open, because the executor's own timeout bounds
    the wait rather than the work.
    """
    for future in futures:
        future.cancel()


def _score_batch(
    url: str,
    query: str,
    batch: list[tuple[int, str]],
    model_ref: str,
    tenant_id: str,
    deadline: float,
) -> dict[int, float] | None:
    """One batch. Returns its scores, or ``None`` for any failure at all.

    ``None`` rather than an exception because this runs in a worker thread, where an exception
    surfaces only when someone calls ``.result()`` and is easy to lose. One return type means
    the caller cannot forget a branch.
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None

    from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy, and the test seam

    body = json.dumps(
        {
            # The `{aliasId}` arm of `ModelReferenceSchema`, spelled out rather than sent as
            # the union's bare-string arm. That arm also accepts
            # `providerId/providerModelId`, so a misconfigured reference would silently
            # become a direct provider pointer under a name that says "alias".
            "model": {"aliasId": model_ref},
            "query": query,
            "documents": [text for _index, text in batch],
        }
    )
    headers = {
        "X-Source-Service": "search-service",
        "X-Tenant-ID": tenant_id,
        "Content-Type": "application/json",
    }

    try:
        response = signed_request(
            "POST",
            url,
            headers=headers,
            body=body,
            timeout=remaining,
        )
    except Exception:
        logger.warning("A rerank batch failed in transport", exc_info=True)
        return None

    if not 200 <= response.status_code < 300:
        # WARNING with the status, because the interesting cases are operator-actionable and
        # invisible from a user's side: 403 means the service registry ceiling does not grant
        # `models:invoke`, 410 means the aliased model was removed from the catalog, and 422
        # means the alias resolves to a model that does not declare `rerank`.
        logger.warning(
            "A rerank batch returned non-2xx; the fused order will be used",
            extra={"status_code": response.status_code, "model_ref": model_ref},
        )
        return None

    try:
        payload: Any = response.json() or {}
    except Exception:
        logger.warning("A rerank batch body was unparseable")
        return None

    return _scores_from_payload(payload, batch)


def _scores_from_payload(payload: Any, batch: list[tuple[int, str]]) -> dict[int, float] | None:
    """Map the route's response onto the caller's row indices.

    Reads two shapes, both of which the rerank APIs this fronts actually use: a list of
    ``{index, relevanceScore}`` objects, and a bare list of scores positional to the request.
    Nothing else is guessed — inventing plausible provider-shaped names is what let a sibling
    gateway report a WORKING model as "no content" with a green suite, because its fixtures
    were written alongside the reader.

    An INDEX-BEARING response is authoritative about its own ordering, which matters: rerank
    APIs commonly return results sorted by score, so reading a sorted response positionally
    would assign the best score to the first document sent.
    """
    data = payload.get("data") if isinstance(payload, dict) else None
    results = None
    for candidate in (data, payload):
        if isinstance(candidate, dict):
            for key in ("results", "scores"):
                if isinstance(candidate.get(key), list):
                    results = candidate[key]
                    break
        if results is not None:
            break
    if results is None:
        logger.warning("A rerank response carried no results array")
        return None

    scores: dict[int, float] = {}
    for position, entry in enumerate(results):
        if isinstance(entry, dict):
            raw_index = entry.get("index")
            batch_position = raw_index if isinstance(raw_index, int) else position
            raw_score = entry.get("relevanceScore", entry.get("score"))
        else:
            batch_position, raw_score = position, entry
        if not isinstance(raw_score, int | float) or isinstance(raw_score, bool):
            continue
        if not 0 <= batch_position < len(batch):
            # An index outside the batch is a response about documents we did not send.
            # Dropped rather than clamped: clamping would attribute one document's score to
            # another, and a wrong score is worse than a missing one — a missing score leaves
            # the row where fusion put it.
            logger.warning("A rerank result named a document outside its batch")
            continue
        scores[batch[batch_position][0]] = float(raw_score)

    if not scores:
        logger.warning("A rerank response carried no usable scores")
        return None
    return scores
