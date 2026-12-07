"""boto3 clients for the ``lambda-container`` driver, injectable for tests, and its retry.

Both Lambda clients are built with botocore retries OFF:

* ``invoke`` (the data plane): a retried ``Invoke`` after a lost answer would run the
  function twice, so the caller must see that answer as ``ambiguous``.
* ``lambda_`` (the control plane): Lambda's control plane allows 15 requests per second
  for the whole account, shared with the pipeline provisioner. The driver retries
  ``TooManyRequestsException`` itself, per call, with exponential backoff through
  :func:`call_with_retry`, as ``_create_lambda_with_retry`` does, so the retry is visible
  and tested instead of hidden in botocore's defaults.

The error helpers here are the only place the driver inspects ``botocore`` errors.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Any

from botocore.config import Config
from botocore.exceptions import ClientError

__all__ = [
    "CONFLICT_CODES",
    "SERVICES",
    "THROTTLE_CODES",
    "LambdaClients",
    "call_with_retry",
    "error_code",
    "http_status",
    "is_not_found",
]

SERVICES: dict[str, str] = {
    "lambda_": "lambda",
    "invoke": "lambda",
    "logs": "logs",
    "s3": "s3",
}

THROTTLE_CODES = frozenset({"TooManyRequestsException", "ThrottlingException", "Throttling"})
#: "An update is in progress for resource" — the function is still applying a change.
CONFLICT_CODES = frozenset({"ResourceConflictException"})

_CONTROL = Config(retries={"max_attempts": 1, "mode": "standard"})
#: The function timeout is at most 900 s; the socket must outlive it.
_INVOKE = Config(retries={"max_attempts": 1, "mode": "standard"}, read_timeout=905)


def _default_factory(service: str, region: str, config: Config | None) -> Any:
    import boto3  # noqa: PLC0415 — lazily, so importing the driver opens no client

    return boto3.client(service, region_name=region, config=config)


class LambdaClients:
    """Lazily built clients; ``overrides`` maps an attribute name to a ready client."""

    def __init__(
        self,
        region: str,
        *,
        overrides: Mapping[str, Any] | None = None,
        factory: Callable[[str, str, Config | None], Any] = _default_factory,
    ) -> None:
        unknown = set(overrides or {}) - set(SERVICES)
        if unknown:
            raise ValueError(f"unknown client override(s): {sorted(unknown)}")
        self._region = region
        self._clients: dict[str, Any] = dict(overrides or {})
        self._factory = factory

    def _get(self, attr: str) -> Any:
        if attr not in self._clients:
            config = {"lambda_": _CONTROL, "invoke": _INVOKE}.get(attr)
            self._clients[attr] = self._factory(SERVICES[attr], self._region, config)
        return self._clients[attr]

    @property
    def lambda_(self) -> Any:
        return self._get("lambda_")

    @property
    def invoke(self) -> Any:
        return self._get("invoke")

    @property
    def logs(self) -> Any:
        return self._get("logs")

    @property
    def s3(self) -> Any:
        return self._get("s3")


def error_code(exc: BaseException) -> str:
    if not isinstance(exc, ClientError):
        return ""
    return str(exc.response.get("Error", {}).get("Code", ""))


def http_status(exc: ClientError) -> int:
    return int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") or 0)


def is_not_found(exc: BaseException) -> bool:
    return error_code(exc) in {
        "ResourceNotFoundException",
        "NoSuchKey",
        "NotFound",
        "404",
    }


def call_with_retry(
    call: Callable[..., Any],
    *,
    sleep: Callable[[int], None],
    retry_codes: Collection[str] = THROTTLE_CODES,
    attempts: int = 6,
    base_seconds: int = 1,
    cap_seconds: int = 16,
    **kwargs: Any,
) -> Any:
    """``call(**kwargs)``, retrying ``retry_codes`` with 1, 2, 4, 8, 16 s backoff.

    Deterministic (no jitter) so tests and the conformance clock can follow it; the
    worker makes a few calls per install, so synchronized retries are not a concern.
    The last error is raised once ``attempts`` are spent.
    """
    for attempt in range(attempts):
        try:
            return call(**kwargs)
        except ClientError as exc:
            if error_code(exc) not in retry_codes or attempt == attempts - 1:
                raise
            sleep(min(base_seconds * 2**attempt, cap_seconds))
    raise AssertionError("unreachable")  # pragma: no cover
