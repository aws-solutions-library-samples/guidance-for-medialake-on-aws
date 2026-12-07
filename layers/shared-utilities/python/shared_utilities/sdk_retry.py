"""AWS SDK retry settings for the Lambda functions the platform creates at run time.

CDK-managed functions get ``AWS_RETRY_MODE`` / ``AWS_MAX_ATTEMPTS`` from the
``SdkRetryDefaults`` aspect (``infra/constructs/compute/sdk_retry.py``). The
provisioners create more functions while the platform runs (per-pipeline node and
trigger functions, per-connector ingest functions, satellite copies), which that
aspect cannot reach. They add these variables with :func:`with_sdk_retry_env`.

The policy must stay identical to ``constants.Lambda.sdk_retry_env`` in infra;
``infra/tests/test_sdk_retry_defaults.py`` compares the two. No imports beyond the
standard library, so that test can load this file on its own.
"""

from __future__ import annotations

from collections.abc import Mapping

#: Exponential backoff with full jitter; throttling retried with a 1 s base.
SDK_RETRY_MODE = "standard"
#: A function of at most this many seconds is treated as in-request.
SDK_IN_REQUEST_TIMEOUT_SECONDS = 60
#: At most 1 + 2 + 4 = 7 s of throttle backoff.
SDK_MAX_ATTEMPTS_IN_REQUEST = 4
#: At most 1 + 2 + 4 + 8 + 16 + 20 + 20 = 71 s of throttle backoff.
SDK_MAX_ATTEMPTS_BACKGROUND = 8

RETRY_MODE_ENV = "AWS_RETRY_MODE"
MAX_ATTEMPTS_ENV = "AWS_MAX_ATTEMPTS"


def sdk_retry_env(timeout_seconds: int | None) -> dict[str, str]:
    """``AWS_RETRY_MODE`` / ``AWS_MAX_ATTEMPTS`` for a function with this timeout.

    ``None`` is Lambda's default timeout (3 s), so it is in-request.
    """
    in_request = (timeout_seconds or 3) <= SDK_IN_REQUEST_TIMEOUT_SECONDS
    attempts = SDK_MAX_ATTEMPTS_IN_REQUEST if in_request else SDK_MAX_ATTEMPTS_BACKGROUND
    return {RETRY_MODE_ENV: SDK_RETRY_MODE, MAX_ATTEMPTS_ENV: str(attempts)}


def with_sdk_retry_env(env: Mapping[str, str], timeout_seconds: int | None) -> dict[str, str]:
    """``env`` plus the retry settings for ``timeout_seconds``.

    The policy wins over a value already in ``env``, as the CDK aspect's does, so a
    redeploy brings an older function onto the current policy.
    """
    return {**env, **sdk_retry_env(timeout_seconds)}


def with_background_sdk_retry_env(env: Mapping[str, str]) -> dict[str, str]:
    """``env`` plus the background budget, for compute with no Lambda timeout.

    Fargate tasks and Batch jobs run as long as their work takes, so they get the
    background attempts regardless of any timeout.
    """
    return {**env, **sdk_retry_env(SDK_IN_REQUEST_TIMEOUT_SECONDS + 1)}
