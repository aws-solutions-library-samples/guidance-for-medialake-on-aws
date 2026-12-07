"""Transient-failure resilience for the OpenSearch provisioner.

The provisioner custom resource fires the moment CloudFormation marks the
OpenSearch domain CREATE_COMPLETE, but a VPC domain endpoint can lag behind:
TCP connects succeed while the TLS handshake is reset
(``SSL: UNEXPECTED_EOF_WHILE_READING``) until the nodes and security plugin
finish bootstrapping. Without a readiness gate that window failed the whole
provisioning run in under a second — leaving FGAC roles and role mappings
unwritten, so every category-role Lambda 403'd against the domain.

Two primitives close that race:

* :func:`wait_for_cluster_ready` — poll ``GET /_cluster/health`` with
  exponential backoff until the domain answers with a usable status,
  bounded by a deadline derived from the Lambda's remaining time.
* :func:`retry_with_backoff` — run one provisioning step, retrying only
  transient transport errors (TLS handshake EOFs, connection resets,
  connect timeouts) with exponential backoff and jitter. Application-level
  errors (4xx/5xx API responses) are NOT retried — they fail fast so real
  misconfigurations still surface immediately.
"""

import logging
import random
import time
from collections.abc import Callable
from typing import Any

from opensearchpy.exceptions import ConnectionError as OsConnectionError

logger = logging.getLogger(__name__)

#: opensearch-py folds ``SSLError`` and ``ConnectionTimeout`` under
#: ``ConnectionError``, so this single base covers handshake EOFs, resets,
#: and connect timeouts without also catching API-level TransportErrors.
TRANSIENT_ERRORS: tuple[type[Exception], ...] = (OsConnectionError,)


class ClusterNotReadyError(RuntimeError):
    """The domain never became reachable/usable before the deadline."""


def _backoff_sleep(attempt: int, base_delay: float, max_delay: float, deadline: float) -> bool:
    """Sleep for ``attempt``'s exponential-backoff delay, capped by ``deadline``.

    Args:
        attempt: 1-based attempt number that just failed.
        base_delay: Delay for the first retry, in seconds.
        max_delay: Upper bound on a single delay, in seconds.
        deadline: ``time.monotonic()`` timestamp after which no more work
            may start.

    Returns:
        ``True`` if a sleep was performed and the caller may retry;
        ``False`` when the deadline leaves no room for another attempt.
    """
    delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
    # Full-jitter-lite: up to +25% so concurrent invocations don't sync up.
    delay *= 1.0 + random.uniform(0.0, 0.25)  # noqa: S311 — not cryptographic
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    time.sleep(min(delay, remaining))
    return True


def retry_with_backoff(
    operation: Callable[[], Any],
    *,
    description: str,
    deadline: float,
    max_attempts: int = 8,
    base_delay: float = 1.0,
    max_delay: float = 20.0,
) -> Any:
    """Run ``operation``, retrying transient transport errors with backoff.

    Args:
        operation: Zero-argument callable performing one provisioning step.
        description: Human-readable step name for log lines.
        deadline: ``time.monotonic()`` timestamp bounding total retry time.
        max_attempts: Maximum number of attempts (including the first).
        base_delay: First retry delay in seconds (doubles each retry).
        max_delay: Cap on a single retry delay in seconds.

    Returns:
        Whatever ``operation`` returns.

    Raises:
        Exception: The last transient error when attempts/deadline are
            exhausted, or immediately for non-transient errors.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            return operation()
        except TRANSIENT_ERRORS as exc:
            out_of_attempts = attempt >= max_attempts
            if out_of_attempts or not _backoff_sleep(attempt, base_delay, max_delay, deadline):
                reason = "attempts exhausted" if out_of_attempts else "deadline reached"
                logger.error(
                    "%s failed after %d attempt(s) (%s): %s", description, attempt, reason, exc
                )
                raise
            logger.warning(
                "%s hit transient transport error (attempt %d/%d): %s — retrying",
                description,
                attempt,
                max_attempts,
                exc,
            )


def wait_for_cluster_ready(
    client: Any,
    *,
    deadline: float,
    base_delay: float = 2.0,
    max_delay: float = 30.0,
) -> dict:
    """Block until the OpenSearch domain answers ``_cluster/health`` usably.

    "Usable" means the health call succeeds and reports ``green`` or
    ``yellow``. A ``red`` cluster keeps polling — index creation and the
    security API are unreliable while shards are unassigned during
    bootstrap.

    Args:
        client: An authenticated :class:`opensearchpy.OpenSearch` client.
        deadline: ``time.monotonic()`` timestamp bounding the total wait.
        base_delay: First retry delay in seconds (doubles each retry).
        max_delay: Cap on a single retry delay in seconds.

    Returns:
        The final cluster-health response body.

    Raises:
        ClusterNotReadyError: The domain never became usable in time.
    """
    attempt = 0
    last_error: Exception | None = None
    last_status: str | None = None
    while True:
        attempt += 1
        try:
            health = client.cluster.health()
            last_status = health.get("status")
            if last_status in ("green", "yellow"):
                logger.info(
                    "OpenSearch cluster ready (status=%s) after %d attempt(s)",
                    last_status,
                    attempt,
                )
                return health
            logger.warning(
                "OpenSearch cluster status=%s — not usable yet (attempt %d)",
                last_status,
                attempt,
            )
        except TRANSIENT_ERRORS as exc:
            last_error = exc
            logger.warning("OpenSearch cluster not reachable yet (attempt %d): %s", attempt, exc)
        if not _backoff_sleep(attempt, base_delay, max_delay, deadline):
            raise ClusterNotReadyError(
                "OpenSearch cluster did not become ready before the deadline "
                f"(last status={last_status!r}, last error={last_error!r}). "
                "The domain is likely still initializing — re-run the "
                "provisioner once `describe-domain` reports Processing=false."
            )
