"""Playback coverage reconciler — fast + repair paths.

Idempotent, and writes ONLY the registered ``playback`` object on the state
document (the dispatcher never clobbers it because recomputes patch
dispatcher-owned fields only).

Triggering is pinned:

* **Fast path** — terminal canonical projection: the lifecycle processor's
  ``ExecutionCompleted`` / ``ExecutionFailed`` domain events route here via
  EventBridge → SQS, so a freshly-terminal run is verified within seconds.
* **Repair path** — a scheduled sweep queries the operations surface (the
  state read alias) for terminal executions whose coverage is absent,
  ``none``/``partial``, or not verified through terminal time.

Verification itself is pure (``domain/playback_coverage.compute_coverage``):
expected-ownership checks per source — EventBridge lifecycle events validated
from ownership, SFN chains verified from the step rows' persisted ordering
evidence per ``(execution, redrive_epoch, source)``. Any post-deployment
execution left without coverage is an alarmed defect.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.playback_coverage import compute_coverage
from infra.playback_mappings import (
    EVENTS_READ_ALIAS,
    STATE_READ_ALIAS,
    STATE_WRITE_ALIAS,
)

from shared_utilities import background_middleware
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")
_SWEEP_PAGE_SIZE = int(os.environ.get("COVERAGE_SWEEP_PAGE_SIZE", "50"))
#: Per-request page size for the per-execution events read. This is a PAGE, not a
#: cap: ``_fetch_events`` pages with ``search_after`` until the run is exhausted.
_EVENTS_PAGE_SIZE = 5000
#: Hard ceiling on pages, so a pathological run cannot spin the Lambda forever.
#: Reaching it is reported rather than absorbed — see ``_fetch_events``.
_EVENTS_MAX_PAGES = 20
#: A run found non-complete this many times is retired: the sweep stops
#: selecting it and the incomplete metric fires once, on the verdict that retires it.
_MAX_VERIFY_ATTEMPTS = int(os.environ.get("COVERAGE_MAX_VERIFY_ATTEMPTS", "3"))

_os_client = None
_repo = None


def _get_os_client():
    global _os_client  # noqa: PLW0603
    if _os_client is None:
        from opensearch_client import get_client

        _os_client = get_client()
    return _os_client


def _get_repo():
    global _repo  # noqa: PLW0603
    if _repo is None:
        from infra.repositories import ExecutionRepository

        _repo = ExecutionRepository(_EXECUTIONS_TABLE)
    return _repo


# ---------------------------------------------------------------------------
# Verification of one execution
# ---------------------------------------------------------------------------


def _fetch_events(
    os_client: Any, tenant_id: str, execution_id: str
) -> tuple[list[dict[str, Any]], bool]:
    """Every projected event for one execution, paged to exhaustion.

    Returns ``(events, complete)``. ``complete`` is False when the read could not
    be finished — the caller must NOT derive a coverage verdict from it, because
    ``compute_coverage`` counts a step whose evidence event is ABSENT as a gap, so
    a truncated read reports ``partial`` on a healthy run. That is the exact
    failure this function exists to prevent, and reporting it loudly while still
    returning the short list would simply move the false alarm one call up.

    A single ``size: 5000`` read was not merely incomplete — it inverted the
    verdict, firing the ``PlaybackCoverageIncomplete`` alarm on a healthy run and
    re-deriving the same wrong answer on every sweep. The domain's own ceiling
    makes that reachable: ``ABSOLUTE_MAX_ITERATIONS`` (5000) at
    ``HISTORY_EVENTS_PER_ITERATION`` (7) budgets ~35k events for one execution.

    Paged with ``search_after`` on a stable tiebreaker rather than ``from``, which
    ``max_result_window`` (10k) would refuse well before that ceiling.
    """
    collected: list[dict[str, Any]] = []
    search_after: list[Any] | None = None

    for page in range(_EVENTS_MAX_PAGES):
        body: dict[str, Any] = {
            "query": {
                "bool": {
                    "must": [
                        {"term": {"tenant_id": tenant_id}},
                        {"term": {"execution_id": execution_id}},
                    ]
                }
            },
            "size": _EVENTS_PAGE_SIZE,
            # `_shard_doc`-free, mapping-independent ordering: the timestamp with
            # the document id as the tiebreaker, so a page boundary can never
            # repeat or skip an event that shares a millisecond with another.
            "sort": [
                {"@timestamp": {"order": "asc", "unmapped_type": "date"}},
                {"_id": {"order": "asc"}},
            ],
            "_source": [
                "event_type",
                "source",
                "source_identity",
                "redrive_epoch",
                "@timestamp",
            ],
        }
        if search_after is not None:
            body["search_after"] = search_after

        resp = os_client.search(index=EVENTS_READ_ALIAS, body=body)
        hits = resp.get("hits", {}).get("hits", [])
        collected.extend(h["_source"] for h in hits)

        if len(hits) < _EVENTS_PAGE_SIZE:
            return collected, True

        cursor = hits[-1].get("sort")
        if not cursor:
            # No sort values to resume from (a stubbed or unexpected response):
            # stop rather than loop on the same page. The read is unfinished, so
            # it cannot support a verdict.
            logger.warning(
                "Events page carried no sort cursor; coverage read is incomplete",
                extra={"execution_id": execution_id, "page": page},
            )
            return collected, False
        search_after = cursor

    # Exhausted the page ceiling. Say so loudly AND refuse the verdict: coverage
    # derived from a truncated read is what produced false alarms nobody could
    # clear, so the caller leaves the execution unverified for the next sweep.
    logger.error(
        "Coverage events read hit the page ceiling; refusing to derive a verdict",
        extra={
            "execution_id": execution_id,
            "tenant_id": tenant_id,
            "pages": _EVENTS_MAX_PAGES,
            "events_read": len(collected),
        },
    )
    metrics.add_metric(name="PlaybackCoverageReadTruncated", unit="Count", value=1)
    return collected, False


def verify_execution(
    tenant_id: str,
    execution_id: str,
    *,
    os_client: Any,
    repo: Any,
    state_doc: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Verify one execution's coverage and patch its state document.

    Returns the written ``playback`` object, or ``None`` when there is no
    state document to patch (state-without-events tolerance works the other
    way round too — events-without-state is a window-drift case the
    sweep simply skips), or when the events read could not be completed.
    """
    if state_doc is None:
        try:
            hit = os_client.get(index=STATE_READ_ALIAS, id=execution_id)
        except Exception:  # noqa: BLE001 — absent doc == nothing to patch yet
            return None
        state_doc = hit.get("_source", {})
    if str(state_doc.get("tenant_id", "")) != tenant_id:
        return None  # never verify across a tenant boundary

    events, read_complete = _fetch_events(os_client, tenant_id, execution_id)
    if not read_complete:
        # A truncated read cannot support a verdict: absent evidence reads as a
        # gap, so persisting now would write `partial` on a possibly-healthy run
        # and alarm on it. Leave the execution unverified — coverage stays absent
        # or stale, so the next sweep picks it up again.
        return None

    steps = repo.list_step_executions(tenant_id, execution_id)
    step_rows = [
        {
            "step_name": s.step_name,
            "attempt": s.attempt,
            "status": s.status.value,
            "source_event_id": s.source_event_id,
        }
        for s in steps
    ]

    playback = compute_coverage(
        status=str(state_doc.get("status", "")),
        end_time=state_doc.get("end_time"),
        events=events,
        step_rows=step_rows,
        verified_at=utc_iso(),
    )

    playback["verify_attempts"] = 0  # a complete verdict clears an earlier count
    if playback["coverage"] != "complete":
        # A post-deployment execution without complete coverage is an
        # operational defect signal, not a UX state. Late projection can still
        # complete it, so it is re-verified up to the cap; the metric fires once,
        # on the verdict that retires it.
        attempts = int((state_doc.get("playback") or {}).get("verify_attempts", 0) or 0) + 1
        playback["verify_attempts"] = attempts
        if attempts == _MAX_VERIFY_ATTEMPTS:
            metrics.add_metric(name="PlaybackCoverageIncomplete", unit="Count", value=1)
        logger.warning(
            "Playback coverage incomplete",
            extra={
                "verify_attempts": attempts,
                "execution_id": execution_id,
                "tenant_id": tenant_id,
                "coverage": playback["coverage"],
                "missing_event_count": playback["missing_event_count"],
                "missing_sources": playback["missing_sources"],
            },
        )
    # The reconciler updates ONLY the registered playback fields.
    os_client.update(
        index=STATE_WRITE_ALIAS,
        id=execution_id,
        body={"doc": {"playback": playback}},
    )
    return playback


# ---------------------------------------------------------------------------
# Repair path — scheduled sweep over the operations surface
# ---------------------------------------------------------------------------


def sweep(os_client: Any, repo: Any) -> dict[str, int]:
    """Verify terminal executions whose coverage is absent, partial, or stale.

    "Not verified through terminal time" is expressed directly in the query:
    coverage missing, coverage != complete, or verified_through_at < end_time.
    """
    body = {
        "query": {
            "bool": {
                "filter": [
                    {
                        "terms": {
                            "status_category": [
                                "terminal_success",
                                "terminal_failure",
                                "terminal_neutral",
                            ]
                        }
                    }
                ],
                "should": [
                    # Never verified at all.
                    {"bool": {"must_not": {"exists": {"field": "playback.verified_at"}}}},
                    # Verified, but found incomplete.
                    {"terms": {"playback.coverage": ["none", "partial"]}},
                    # Verified COMPLETE, but only through a moment before the run
                    # ended — the third condition this docstring has always
                    # claimed and the query did not implement.
                    #
                    # It is reachable by design, not by accident: a run verified
                    # while still executing is legitimately scored `complete`
                    # (a non-terminal run is not expected to carry its terminal
                    # event yet) and records `verified_through_at` as its newest
                    # event, which is strictly earlier than the eventual
                    # `end_time` (see domain/playback_coverage.compute_coverage).
                    # Such a row satisfied neither clause above, so the sweep
                    # skipped it forever — in exactly the scenario the sweep
                    # exists for, a lost ExecutionCompleted delivery.
                    {
                        "bool": {
                            "filter": [
                                {"exists": {"field": "end_time"}},
                                {
                                    "script": {
                                        "script": {
                                            "source": (
                                                "!doc.containsKey('playback.verified_through_at')"
                                                " || doc['playback.verified_through_at'].empty"
                                                " || doc['playback.verified_through_at'].value"
                                                ".toInstant().toEpochMilli()"
                                                " < doc['end_time'].value"
                                                ".toInstant().toEpochMilli()"
                                            ),
                                            "lang": "painless",
                                        }
                                    }
                                },
                            ]
                        }
                    },
                ],
                # Retired: found non-complete `_MAX_VERIFY_ATTEMPTS` times.
                "must_not": [
                    {"range": {"playback.verify_attempts": {"gte": _MAX_VERIFY_ATTEMPTS}}}
                ],
                "minimum_should_match": 1,
            }
        },
        "size": _SWEEP_PAGE_SIZE,
        "sort": [{"end_time": {"order": "desc", "unmapped_type": "date"}}],
        "_source": ["tenant_id", "execution_id", "status", "end_time", "playback.verify_attempts"],
    }
    resp = os_client.search(index=STATE_READ_ALIAS, body=body)
    hits = resp.get("hits", {}).get("hits", [])

    verified = 0
    for hit in hits:
        doc = hit["_source"]
        try:
            if verify_execution(
                str(doc.get("tenant_id", "")),
                str(doc.get("execution_id", "")),
                os_client=os_client,
                repo=repo,
                state_doc=doc,
            ):
                verified += 1
        except Exception:  # noqa: BLE001 — one bad execution must not stop the sweep
            logger.exception(
                "Coverage verification failed",
                extra={"execution_id": doc.get("execution_id", "")},
            )
    return {"candidates": len(hits), "verified": verified}


# ---------------------------------------------------------------------------
# Entry point — fast path (SQS of domain events) or repair path (schedule)
# ---------------------------------------------------------------------------


def _targets_from_records(records: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Extract (tenant, execution) targets from ExecutionCompleted/Failed events."""
    targets: list[tuple[str, str]] = []
    for record in records:
        try:
            body = json.loads(record.get("body", "{}"))
        except (json.JSONDecodeError, TypeError):
            continue
        detail = body.get("detail", {}) or {}
        tenant_id = str(detail.get("tenant_id", ""))
        execution_id = str(detail.get("execution_id", ""))
        if tenant_id and execution_id:
            targets.append((tenant_id, execution_id))
    return targets


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Fast path (SQS records) or repair path (scheduled sweep)."""
    os_client = _get_os_client()
    repo = _get_repo()

    records = event.get("Records")
    if records:
        verified = 0
        for tenant_id, execution_id in _targets_from_records(records):
            try:
                if verify_execution(tenant_id, execution_id, os_client=os_client, repo=repo):
                    verified += 1
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Fast-path coverage verification failed",
                    extra={"execution_id": execution_id},
                )
        result: dict[str, Any] = {"mode": "fast", "verified": verified}
    else:
        result = {"mode": "sweep", **sweep(os_client, repo)}

    logger.info("Playback coverage reconciliation", extra=result)
    return result
