"""Per-class retry/catch taxonomy for ASL generation (Story: failure legibility).

The wire contract ``contracts/errors/error-classes.json`` defines six error
classes, each with its OWN retryability and backoff (throttling gets more
attempts and a longer ceiling than a transient blip; permanent/contract/
credential are never retried). The ASL generator turns that contract into
Step Functions ``Retry`` entries so each class is handled differently at the
state-machine level — not collapsed into one generic ``States.TaskFailed``
retrier.

This module embeds the contract values (the deploy worker cannot read the
contracts tree at runtime) and is kept byte-consistent with the JSON by
``backend/tests/pipelines/test_retry_taxonomy_parity.py``. Pure module — no
AWS imports.

Design:

* **Retryable classes** (throttled / transient / timeout) each become a
  dedicated ``Retry`` entry keyed on the class name PLUS its Lambda-native
  aliases (so a ``Lambda.TooManyRequestsException`` thrown before the
  middleware runs still gets the throttled backoff). Ordered
  most-specific-first; Step Functions evaluates retriers top-to-bottom and
  takes the first ``ErrorEquals`` match.
* **Non-retryable classes** (permanent / contract / credential) get an
  explicit ``MaxAttempts: 0`` retrier placed FIRST, so the generic fallback
  can never accidentally retry a deterministic failure.
* A **generic fallback** retrier (the node's own ``retry_policy``, default
  ``States.TaskFailed``) stays LAST for unclassified failures.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "NON_RETRYABLE_CLASSES",
    "RETRYABLE_CLASSES",
    "RetryClass",
    "build_taxonomy_retriers",
    "catch_error_equals",
]


@dataclass(frozen=True)
class RetryClass:
    """One contract error class's retry shape (mirrors error-classes.json)."""

    name: str
    retryable: bool
    interval_seconds: int = 1
    max_attempts: int = 1
    backoff_rate: float = 2.0
    max_delay_seconds: int | None = None
    #: Lambda/SFN-native error spellings that map onto this class when the
    #: failure happens BEFORE the middleware can classify it (so they get the
    #: same backoff). Mirrors the contract ``aliases`` plus the native AWS
    #: spellings from ``domain.error_classes.ERROR_CLASS_BY_TYPE``.
    aliases: tuple[str, ...] = field(default_factory=tuple)

    def error_names(self) -> list[str]:
        """The full ``ErrorEquals`` list for this class (name + aliases)."""
        return [self.name, *self.aliases]


# Retryable classes, most-specific-first. Values mirror
# contracts/errors/error-classes.json.
RETRYABLE_CLASSES: tuple[RetryClass, ...] = (
    RetryClass(
        name="NodeThrottledError",
        retryable=True,
        interval_seconds=5,
        max_attempts=6,
        backoff_rate=2.0,
        max_delay_seconds=300,
        aliases=("Lambda.TooManyRequestsException", "ThrottlingException"),
    ),
    RetryClass(
        name="NodeTimeoutError",
        retryable=True,
        interval_seconds=10,
        max_attempts=3,
        backoff_rate=2.0,
        max_delay_seconds=120,
        # Deliberately NO ``States.Timeout`` alias: the middleware
        # ``NodeTimeoutError`` (a Lambda SIGALRM guard) is safe to retry, but a
        # raw SFN ``States.Timeout`` on a ``.waitForTaskToken`` state must NOT
        # be retried — a retry re-registers a wait against the SAME dead job id
        # (the async-job hang guarded by ``States.Timeout`` in
        # ``NON_RETRYABLE_ERRORS`` and by the task_token Catch → reconciliation).
        aliases=(),
    ),
    RetryClass(
        name="NodeTransientError",
        retryable=True,
        interval_seconds=2,
        max_attempts=5,
        backoff_rate=2.0,
        max_delay_seconds=120,
        aliases=(
            "Lambda.ServiceException",
            "Lambda.AWSLambdaException",
            "Lambda.SdkClientException",
        ),
    ),
)

# Never-retried classes (plus their native aliases). Emitted first with
# MaxAttempts=0 so nothing downstream can retry a deterministic failure.
NON_RETRYABLE_CLASSES: tuple[RetryClass, ...] = (
    RetryClass(name="NodePermanentError", retryable=False, max_attempts=0),
    RetryClass(name="NodeContractError", retryable=False, max_attempts=0),
    RetryClass(
        name="NodeCredentialError",
        retryable=False,
        max_attempts=0,
        aliases=("SecretResolutionError",),
    ),
)


def build_taxonomy_retriers(
    *,
    max_delay_supported: bool = True,
) -> list[dict]:
    """Build the taxonomy ``Retry`` entries (non-retryable first, then retryable).

    The caller appends its generic fallback retrier AFTER these. Step Functions
    takes the first matching ``ErrorEquals``, so:

    1. non-retryable classes (``MaxAttempts: 0``) short-circuit any retry;
    2. each retryable class gets its own backoff;
    3. anything unmatched falls through to the caller's generic retrier.

    Args:
        max_delay_supported: emit ``MaxDelaySeconds`` (a valid ASL field). Set
            ``False`` only if targeting an SFN variant that rejects it.
    """
    retriers: list[dict] = []

    # 1. Non-retryable classes — one combined entry (all share MaxAttempts=0).
    non_retryable_names: list[str] = []
    for rc in NON_RETRYABLE_CLASSES:
        non_retryable_names.extend(rc.error_names())
    if non_retryable_names:
        retriers.append({"ErrorEquals": non_retryable_names, "MaxAttempts": 0})

    # 2. Retryable classes — one entry each with its own backoff.
    for rc in RETRYABLE_CLASSES:
        entry: dict = {
            "ErrorEquals": rc.error_names(),
            "IntervalSeconds": rc.interval_seconds,
            "MaxAttempts": rc.max_attempts,
            "BackoffRate": rc.backoff_rate,
        }
        if max_delay_supported and rc.max_delay_seconds is not None:
            entry["MaxDelaySeconds"] = rc.max_delay_seconds
        retriers.append(entry)

    return retriers


def catch_error_equals() -> list[str]:
    """Error names the per-node Catch handler routes to its Fail state.

    Routes the taxonomy classes that represent a *terminal* node failure the
    UI should surface node-scoped: the non-retryable classes plus the
    retryable ones (which reach the Catch only after their retries are
    exhausted), plus the unclassified ``NodeExecutionError`` catch-all. This
    replaces the previous ``["NodeTimeout", "NodeExecutionError"]`` list, whose
    ``"NodeTimeout"`` never matched the emitted ``NodeTimeoutError``.
    """
    names: list[str] = ["NodeExecutionError"]
    for rc in (*NON_RETRYABLE_CLASSES, *RETRYABLE_CLASSES):
        names.extend(rc.error_names())
    # Stable order, de-duplicated.
    seen: set[str] = set()
    ordered: list[str] = []
    for n in names:
        if n not in seen:
            seen.add(n)
            ordered.append(n)
    return ordered
