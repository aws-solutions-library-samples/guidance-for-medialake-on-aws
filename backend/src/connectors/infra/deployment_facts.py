"""Facts of the deployment the connectors service reads from SSM, not from its environment.

The connectors API function's environment sits at Lambda's 4 KB limit, and Lambda enforces
that limit only when the function is created: the first live deploy of the landing
connectors failed there by 32 bytes. So a fact this service needs only now and then is a
parameter, read when it is needed and kept for a few minutes:

* the landing bucket key's ARN: ``/{prefix}/{env}/core/kms-key-arn``, written by the core
  stack;
* the outbound OIDC issuer address: ``/{prefix}/{env}/connectors/outbound-oidc-issuer``,
  written by the connector service stack only when
  ``connectors.outbound_identity_federation`` is on.

``{prefix}`` and ``{env}`` are ``RESOURCE_PREFIX`` and ``ENVIRONMENT``. An environment
variable of the fact's own name, when it is set at all, wins over the parameter: a test or
a local run names the value without an AWS call.

A parameter that is not there is an ordinary answer (``""``): the feature it belongs to is
off. A read that fails for another reason is logged and also answers ``""``, so the caller
refuses the work that needed the fact instead of guessing a value.
"""

from __future__ import annotations

import os
import time
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: An explicit value of each fact, for tests and local runs.
LANDING_BUCKET_KMS_KEY_ENV = "LANDING_BUCKET_KMS_KEY_ARN"
OUTBOUND_OIDC_ISSUER_ENV = "OUTBOUND_OIDC_ISSUER_URL"

#: A value that was read is kept this long; "not there" is asked again sooner, so a feature
#: turned on by a later deploy is seen without a new container.
FOUND_TTL_SECONDS = 300.0
ABSENT_TTL_SECONDS = 60.0

_cache: dict[str, tuple[float, str]] = {}
_client: Any = None


def landing_bucket_kms_key_parameter(resource_prefix: str, environment: str) -> str:
    """The parameter the core stack writes its key's ARN to (``SSMPaths.core_kms_key_arn``)."""
    return f"/{resource_prefix}/{environment}/core/kms-key-arn"


def outbound_oidc_issuer_parameter(resource_prefix: str, environment: str) -> str:
    """The parameter the connector service stack writes the issuer address to
    (``ConnectorService.SSMPaths.outbound_oidc_issuer``)."""
    return f"/{resource_prefix}/{environment}/connectors/outbound-oidc-issuer"


def _ssm() -> Any:
    global _client  # noqa: PLW0603 - one client per container
    if _client is None:
        import boto3

        _client = boto3.client("ssm")
    return _client


def read_parameter(name: str) -> str:
    """The parameter's value, or ``""`` when it is not there or cannot be read."""
    cached = _cache.get(name)
    now = time.monotonic()
    if cached is not None and cached[0] > now:
        return cached[1]
    try:
        value = str(_ssm().get_parameter(Name=name)["Parameter"]["Value"]).strip()
    except Exception as exc:  # noqa: BLE001 - refused work, never a guessed value
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", "")
        if code == "ParameterNotFound":
            _cache[name] = (now + ABSENT_TTL_SECONDS, "")
            return ""
        logger.warning(
            "A deployment fact could not be read",
            extra={"parameter": name, "error": type(exc).__name__, "error_code": code},
        )
        return ""
    _cache[name] = (now + (FOUND_TTL_SECONDS if value else ABSENT_TTL_SECONDS), value)
    return value


def _fact(env_name: str, parameter: Any) -> str:
    explicit = os.environ.get(env_name)
    if explicit is not None:
        return explicit.strip()
    prefix = os.environ.get("RESOURCE_PREFIX", "")
    environment = os.environ.get("ENVIRONMENT", "")
    if not prefix or not environment:
        return ""
    return read_parameter(parameter(prefix, environment))


def landing_bucket_kms_key_arn() -> str:
    """The key a landing bucket's default encryption names, or ``""`` when unknown."""
    return _fact(LANDING_BUCKET_KMS_KEY_ENV, landing_bucket_kms_key_parameter)


def outbound_oidc_issuer_url() -> str:
    """The deployment's outbound OIDC issuer address as stored, or ``""`` when the
    deployment has not turned AWS outbound identity federation on. Not validated here."""
    return _fact(OUTBOUND_OIDC_ISSUER_ENV, outbound_oidc_issuer_parameter)


def forget() -> None:
    """Drop every kept value (tests)."""
    _cache.clear()
