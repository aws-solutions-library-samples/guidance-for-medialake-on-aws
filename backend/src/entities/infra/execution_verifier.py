"""Sanctioned execution-mode verification.

The scope owner — not the caller — resolves a metadata write's TRUE execution
mode from the run record itself: ``created_by_run_id == node_run_id``.
Resolution is delegated to the pipelines domain, the owner of the executions
table, via its internal verification route::

    GET /v1/pipelines/node-runs/{nodeRunId}/verification

(IAM SigV4 through the shared API Gateway — the executions table's shape is
a private implementation detail of the pipelines domain; this adapter never
touches it directly). Any execution-mode field supplied in the request body
is ignored entirely by the write path.

Fail-closed contract: any failure here (endpoint unset, unknown node run,
network/timeout, malformed response) yields ``verified=False`` — the
MetaVersionService then forces the write to ``candidate`` and the event marks
the unverified provenance. This adapter therefore never raises.

Verified results are cached per container: a run's ``is_test``/``draft_id``
binding is immutable, and one node run typically writes many fields —
caching collapses those to a single verification call. Unverified results
are NOT cached (a miss may be pointer-ingest lag; the next write should be
able to succeed).

Transient failures are RETRIED inside one call, under a deadline. A 5xx, a 429
or a network error from the verification route is almost always the platform
under load, not an unknown run — measured on a 38-asset bulk ingest, the
account's Lambda concurrency ceiling made the route return 500 for three
writes in two minutes, and each of those diarizations landed as a held
candidate that no downstream trigger ever saw. A 4xx other than 429 is an
answer and is not retried. The deadline keeps the whole call inside API
Gateway's 29 s integration limit.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger
from infra.sigv4 import signed_request

from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)


@dataclass(frozen=True)
class ExecutionVerification:
    """The server-side truth about the producing execution.

    ``verified=False`` means the sanctioned verification read could not
    resolve the execution — the write must fail closed to ``candidate``.
    """

    verified: bool = False
    is_test: bool = False
    is_draft: bool = False
    execution_id: str | None = None
    #: The provenance contract's ``writerRun`` as the Pipelines service reports it:
    #: the run, the pipeline as named when the run started, and the node that wrote.
    #: Snapshots — the owner stamps them and never calls back for a label.
    writer_run: dict[str, Any] | None = None

    @property
    def production_eligible(self) -> bool:
        """Only a verified, non-test, non-draft run may advance production."""
        return self.verified and not self.is_test and not self.is_draft


# Endpoint resolution lives in shared_utilities.service_urls — one base URL for
# every internal call, so this module names a PATH, not a deployment variable.

#: X-Source-Service identity for the authorizer's IAM strategy.
_SOURCE_SERVICE = "entity-service"


#: Attempts for one verification call when the failure is transient.
_MAX_ATTEMPTS = 4
#: First backoff (s); doubles per retry, with equal jitter.
_BACKOFF_BASE_SECONDS = 0.25
#: Per-attempt request timeout (s).
_REQUEST_TIMEOUT_SECONDS = 5.0
#: Wall budget (s) for every attempt plus backoff — under API Gateway's 29 s.
_DEADLINE_SECONDS = 15.0


def _is_transient_status(status_code: int) -> bool:
    """A status worth retrying: throttled, or the route/integration failed."""
    return status_code == 429 or status_code >= 500


class PipelineExecutionVerifier:
    """Resolves ``created_by_run_id`` → execution mode via the Pipelines API.

    Args:
        endpoint: Optional explicit base URL override (tests). Defaults to
            the platform API base URL (``PLATFORM_API_BASE_URL``).
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        sleep: Any = time.sleep,
        clock: Any = time.monotonic,
    ) -> None:
        self._sleep = sleep
        self._clock = clock
        self._endpoint = (endpoint or "").rstrip("/") or (
            get_base_url() if base_url_configured() else ""
        )
        # Per-container cache of VERIFIED results only (immutable per run).
        self._cache: dict[tuple[str, str], ExecutionVerification] = {}

    # ------------------------------------------------------------------
    # ExecutionVerifier port
    # ------------------------------------------------------------------

    def verify(self, tenant_id: str, created_by_run_id: str) -> ExecutionVerification:
        """Resolve the producing execution's true is_test/draft binding.

        The pipelines route performs the strongly-consistent pointer
        resolution (including the bounded wait that absorbs NodeRunStarted →
        pointer-ingest delivery lag) and returns the fail-closed shape.
        Returns ``verified=False`` (never raises) when the run cannot be
        resolved for this tenant — the caller fails closed to ``candidate``.
        """
        if not self._endpoint or not created_by_run_id:
            return ExecutionVerification(verified=False)

        cache_key = (tenant_id, created_by_run_id)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        url = (
            f"{self._endpoint}/pipelines/node-runs/{quote(created_by_run_id, safe='')}/verification"
        )
        response = self._request_with_retry(url, tenant_id, created_by_run_id)
        if response is None:
            return ExecutionVerification(verified=False)
        try:
            if response.status_code != 200:
                logger.warning(
                    "Execution verification call non-200; failing closed to candidate",
                    extra={
                        "created_by_run_id": created_by_run_id,
                        "status_code": response.status_code,
                    },
                )
                return ExecutionVerification(verified=False)
            payload = json.loads(response.text)
            data = payload.get("data", {}) if isinstance(payload, dict) else {}
            if not isinstance(data, dict) or not data.get("verified"):
                logger.warning(
                    "Execution verification: run not resolved; failing closed",
                    extra={"created_by_run_id": created_by_run_id},
                )
                return ExecutionVerification(verified=False)

            writer_run = data.get("writerRun")
            verification = ExecutionVerification(
                verified=True,
                is_test=bool(data.get("isTest", False)),
                is_draft=bool(data.get("isDraft", False)),
                execution_id=str(data["executionId"]) if data.get("executionId") else None,
                writer_run=dict(writer_run) if isinstance(writer_run, dict) else None,
            )
            self._cache[cache_key] = verification
            return verification
        except Exception as exc:  # noqa: BLE001 — verification NEVER raises; fail closed
            logger.warning(
                "Execution verification call failed; failing closed to candidate",
                extra={"created_by_run_id": created_by_run_id, "error": str(exc)},
            )
            return ExecutionVerification(verified=False)

    def _request_with_retry(self, url: str, tenant_id: str, created_by_run_id: str) -> Any:
        """GET the route, retrying transient failures under the deadline.

        Returns the last response (possibly a non-200 one), or ``None`` when every
        attempt raised. Never raises.
        """
        started = self._clock()
        response: Any = None
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                response = signed_request(
                    "GET",
                    url,
                    headers={"X-Tenant-ID": tenant_id, "X-Source-Service": _SOURCE_SERVICE},
                    timeout=_REQUEST_TIMEOUT_SECONDS,
                )
                error: str | None = None
                transient = _is_transient_status(response.status_code)
            except Exception as exc:  # noqa: BLE001 — verification NEVER raises
                response = None
                error = str(exc)
                transient = True
            if not transient or attempt == _MAX_ATTEMPTS:
                break
            window = _BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
            delay = window / 2 + random.uniform(0, window / 2)  # noqa: S311 — load spreading
            elapsed = self._clock() - started
            if elapsed + delay + _REQUEST_TIMEOUT_SECONDS > _DEADLINE_SECONDS:
                break
            logger.info(
                "Execution verification transient failure; retrying",
                extra={
                    "created_by_run_id": created_by_run_id,
                    "attempt": attempt,
                    "status_code": getattr(response, "status_code", None),
                    "error": error,
                },
            )
            self._sleep(delay)
        if response is None:
            logger.warning(
                "Execution verification call failed; failing closed to candidate",
                extra={"created_by_run_id": created_by_run_id, "error": error},
            )
        return response
