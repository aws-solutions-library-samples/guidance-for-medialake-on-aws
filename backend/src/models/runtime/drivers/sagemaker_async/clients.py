"""boto3 clients for the ``sagemaker-async`` driver, injectable for tests.

Clients are created lazily, one per service, in the location's region — except the AWS
Price List, which is served only from a few regions (``us-east-1`` is used). A test
passes ``overrides`` (fake clients or botocore-stubbed ones) and nothing touches AWS.

``sagemaker-runtime`` is built with retries OFF: a retried ``InvokeEndpointAsync``
after a lost answer would enqueue the request twice, and the caller must see that
answer as ``ambiguous`` instead.

The error helpers here are the only place the driver inspects ``botocore`` errors.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from botocore.config import Config
from botocore.exceptions import ClientError

__all__ = [
    "PRICING_REGION",
    "SERVICES",
    "SageMakerClients",
    "error_code",
    "http_status",
    "is_access_denied",
    "is_not_found",
]

#: attribute name → boto3 service name
SERVICES: dict[str, str] = {
    "sagemaker": "sagemaker",
    "runtime": "sagemaker-runtime",
    "autoscaling": "application-autoscaling",
    "cloudwatch": "cloudwatch",
    "s3": "s3",
    "service_quotas": "service-quotas",
    "logs": "logs",
    "pricing": "pricing",
}
PRICING_REGION = "us-east-1"

_NO_RETRY = Config(retries={"max_attempts": 1, "mode": "standard"})


def _default_factory(service: str, region: str, config: Config | None) -> Any:
    import boto3  # noqa: PLC0415 — lazily, so importing the driver opens no client

    return boto3.client(service, region_name=region, config=config)


class SageMakerClients:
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
            region = PRICING_REGION if attr == "pricing" else self._region
            config = _NO_RETRY if attr == "runtime" else None
            self._clients[attr] = self._factory(SERVICES[attr], region, config)
        return self._clients[attr]

    @property
    def sagemaker(self) -> Any:
        return self._get("sagemaker")

    @property
    def runtime(self) -> Any:
        return self._get("runtime")

    @property
    def autoscaling(self) -> Any:
        return self._get("autoscaling")

    @property
    def cloudwatch(self) -> Any:
        return self._get("cloudwatch")

    @property
    def s3(self) -> Any:
        return self._get("s3")

    @property
    def logs(self) -> Any:
        return self._get("logs")

    @property
    def service_quotas(self) -> Any:
        return self._get("service_quotas")

    @property
    def pricing(self) -> Any:
        return self._get("pricing")


# ---------------------------------------------------------------------------
# Error shapes
# ---------------------------------------------------------------------------

_NOT_FOUND_CODES = frozenset(
    {
        "ResourceNotFound",
        "ResourceNotFoundException",
        "ObjectNotFoundException",  # Application Auto Scaling
        "NotFoundException",
        "NoSuchKey",
        "NotFound",
        "404",
    }
)
_VALIDATION_CODES = frozenset({"ValidationException", "ValidationError"})
#: SageMaker reports a missing model / config / endpoint as ``ValidationException:
#: Could not find …``; moto reports a missing scalable target as ``No scalable target
#: found``. The shapes the deprovision sweeper also accepts (resource_sweeper.py).
_NOT_FOUND_MESSAGES = ("could not find", "no scalable target found")


def error_code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", ""))


def http_status(exc: ClientError) -> int:
    return int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") or 0)


def is_not_found(exc: BaseException) -> bool:
    """Both not-found shapes: a not-found code, or ``ValidationException`` 'Could not find'."""
    if not isinstance(exc, ClientError):
        return False
    code = error_code(exc)
    if code in _NOT_FOUND_CODES:
        return True
    message = str(exc.response.get("Error", {}).get("Message", "") or exc).lower()
    return code in _VALIDATION_CODES and any(m in message for m in _NOT_FOUND_MESSAGES)


def is_access_denied(exc: BaseException) -> bool:
    return isinstance(exc, ClientError) and error_code(exc) in {
        "AccessDenied",
        "AccessDeniedException",
        "UnauthorizedOperation",
    }
