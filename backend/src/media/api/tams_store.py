"""The TAMS store behind a live-source asset, read directly by the media Lambda.

Playback reads the store itself (design ``live-source-tams-playback``) with the
credentials of the integration the asset's connector names:

1. ``GET {API}/connectors/{connectorId}`` signed as ``media-service`` → the connector's
   ``config.integrationId`` (capability ``connectors:read``);
2. ``POST {API}/integrations/{id}/resolve`` signed as ``media-service`` → the secret's
   ARN (capability ``integrations.credentials:resolve``; the access is audited there);
3. Secrets Manager → endpoint, token URL, client id/secret, scopes →
   :class:`shared_utilities.tams.TamsHttpClient`, which mints and refreshes the
   client-credentials token itself.

The client (and with it the store token) is kept per tenant + integration for
:data:`CLIENT_TTL_SECONDS`, so a rotated secret is picked up within that; a refused
credential drops it at once. Store answers are cached briefly per request
(:data:`OPEN_TTL_SECONDS` for anything that can still grow, :data:`CLOSED_TTL_SECONDS`
for a closed range) so viewers polling one live edge cost one store call.

The connector-creation preview (``routes/tams_preview.py``, live-source) has no connector: it names the integration itself and reads the store through
:func:`store_for_integration` / :func:`get_for_integration`, which the per-asset
:func:`store` / :func:`get` call after their connector lookup, so both surfaces share the
client, the token and the page caches. An integration that can never serve a TAMS read
(not found in the request's tenant, inactive, not ``tams``, not ``storage_connector``)
raises :class:`IntegrationUnfit`, which each surface answers its own way; a failure that
may pass on retry stays a 503 (``_unavailable``).

Every playback request has one deadline (:func:`request_deadline`,
:data:`REQUEST_BUDGET_SECONDS` from the moment its scope is made), and every store call it
makes is bounded by it, so a store, a connector or a token endpoint that is down answers
503 ``PLAYBACK_SOURCE_UNAVAILABLE`` with ``Retry-After`` well inside API Gateway's 29 s
instead of the gateway's own 504:

* What the caches miss (an integration id, a store client) is built under one lock
  (:data:`_build_lock`), and one build spends at most :data:`BUILD_BUDGET_SECONDS` (never
  past the request's deadline) waiting for that lock and building: each platform call gets
  the budget that is left (never more than 8 s), the secret read starts only while its
  client's own bounded timeouts still fit, and a caller that cannot get the lock in time
  answers 503 instead of queueing. A build that fails with a 503 (the connector, the
  resolve or the secret is unreachable) is remembered for :data:`FAILURE_TTL_SECONDS`, so
  the callers waiting behind it answer the same 503 at once instead of each retrying it.
* Each store read and token fetch (:class:`_StoreHttp`) waits at most
  :data:`STORE_ATTEMPT_SECONDS` or the time left, whichever is less; it is tried again
  once, only while a whole further attempt still fits; and none starts once less than
  :data:`MIN_ATTEMPT_SECONDS` is left. A timed-out or unreachable store is a 503.

Nothing here logs a credential, a token or a segment URL.
"""

from __future__ import annotations

import contextvars
import json
import math
import re
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import source_reads
from aws_lambda_powertools import Logger
from source_reads import UpstreamError, WindowCache, _error_fields, _send

from shared_utilities.http_client import HttpClient, HttpClientConfig, RetryPolicy
from shared_utilities.http_exceptions import HttpClientError
from shared_utilities.service_signing import signed_platform_headers
from shared_utilities.service_urls import ServicePaths, service_url
from shared_utilities.tams import (
    TamsAuthenticationError,
    TamsHttpClient,
    TamsHttpClientConfig,
    TamsResponseError,
)

logger = Logger(child=True)

SOURCE_SERVICE = "media-service"
CLIENT_TTL_SECONDS = 300.0
OPEN_TTL_SECONDS = 2.0
CLOSED_TTL_SECONDS = 60.0
#: Everything one playback request may spend on the viewer check and the store, from the
#: moment its scope is made: well inside API Gateway's 29 s, with room for the longest
#: single call that may still be under way when it runs out (the secret read).
REQUEST_BUDGET_SECONDS = 20.0
#: The most one build spends waiting for :data:`_build_lock` and building what the caches
#: miss (never past the request's deadline).
BUILD_BUDGET_SECONDS = 10.0
#: The longest one platform call of a build may take.
PLATFORM_TIMEOUT_SECONDS = 8.0
#: The longest one attempt of a store read or token fetch may take. A page of 300
#: segments answers in well under a second; the old 10 s with three attempts let one
#: unreachable store outlast API Gateway.
STORE_ATTEMPT_SECONDS = 6.0
#: The connect timeout of one store attempt. ``requests`` applies a timeout per socket
#: operation, and urllib3 tries each address the host resolves to with the full connect
#: timeout, so a black-holed store (an API Gateway host resolves to six addresses) took
#: the attempt's whole timeout once per address. A store connects in milliseconds.
STORE_CONNECT_SECONDS = 1.0
#: No store attempt starts with less than this left: it could not answer in time.
MIN_ATTEMPT_SECONDS = 0.5
#: The longest the bounded secret read can take (two attempts of a 1 s connect and a
#: 2 s read, and the backoff between them); it does not start with less left.
SECRET_READ_SECONDS = 7.0
#: Two attempts at most; the second only while a whole attempt and its backoff still fit.
STORE_RETRY = RetryPolicy(
    max_attempts=2,
    base_delay_seconds=0.25,
    max_delay_seconds=0.5,
    min_remaining_ms_for_retry=int((STORE_ATTEMPT_SECONDS + 0.5) * 1000),
)
#: Store 4xx answers that say nothing of the caller's request: refused credentials (401, 403)
#: and "busy, retry" (408, 429) stay a 503 with ``Retry-After``; 404 is answered above.
_NOT_THE_CALLERS = frozenset({401, 403, 404, 408, 429})
#: How long a build's 503 is answered again without retrying it (its ``Retry-After``).
FAILURE_TTL_SECONDS = float(source_reads.RETRY_AFTER_SECONDS)

#: Test seams (``client_factory`` is set below, once :func:`_new_client` exists).
secrets_client_factory: Callable[[], Any] | None = None
_clock: Callable[[], float] = time.monotonic

#: The deadline of the request whose store read runs on this thread (set by
#: :func:`get_for_integration` around the read, on whichever pool thread runs it).
_read_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "tams_store_read_deadline", default=None
)

_integrations = WindowCache(ttl_seconds=CLIENT_TTL_SECONDS, max_entries=256)
_clients = WindowCache(ttl_seconds=CLIENT_TTL_SECONDS, max_entries=64)
_open_pages = WindowCache(ttl_seconds=OPEN_TTL_SECONDS, max_entries=512)
_closed_pages = WindowCache(ttl_seconds=CLOSED_TTL_SECONDS, max_entries=512)
#: A build's 503, answered again for :data:`FAILURE_TTL_SECONDS` without a retry.
_failures = WindowCache(ttl_seconds=FAILURE_TTL_SECONDS, max_entries=256)
#: One lookup at a time builds what the caches above miss: a segments request reads its
#: sub-ranges concurrently, and on a cold container each would otherwise resolve the
#: integration (an audited credential access) and read its secret again. A waiter gives
#: up when its build budget is spent (:func:`_build`).
_build_lock = threading.Lock()

_RETRY_AFTER = source_reads.RETRY_AFTER_SECONDS


def _signed(method: str, url: str, tenant_id: str, body: bytes | None) -> dict[str, str]:
    return signed_platform_headers(
        method,
        url,
        headers={
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if body is not None else {}),
            "X-Source-Service": SOURCE_SERVICE,
            "X-Tenant-ID": tenant_id,
        },
        body=body,
    )


class IntegrationUnfit(Exception):  # noqa: N818 — a condition, not a failure to retry
    """An integration that cannot serve a TAMS read, whatever is retried.

    Carries only a reason code (``not_found``, ``not_active``, ``not_tams``,
    ``not_storage_connector``), never the store's or the integration's details. No client
    is built or cached for it, so a later request resolves again.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


#: The integration purpose a TAMS store read needs (the TAMS connector's
#: ``integration_reference`` declares the same).
STORAGE_CONNECTOR = "storage_connector"


def _unavailable(message: str) -> UpstreamError:
    return UpstreamError(
        source_reads.RouteError(503, "PLAYBACK_SOURCE_UNAVAILABLE", message, _RETRY_AFTER)
    )


class _OutOfTime(UpstreamError):
    """This caller's build budget is spent: a 503 about the caller, never remembered."""


def _out_of_time(message: str) -> _OutOfTime:
    return _OutOfTime(
        source_reads.RouteError(503, "PLAYBACK_SOURCE_UNAVAILABLE", message, _RETRY_AFTER)
    )


def request_deadline() -> float:
    """The deadline of a playback request that starts now (:data:`REQUEST_BUDGET_SECONDS`)."""
    return _clock() + REQUEST_BUDGET_SECONDS


def _deadline(request: float | None = None) -> float:
    """A build's deadline: :data:`BUILD_BUDGET_SECONDS`, never past the request's."""
    own = _clock() + BUILD_BUDGET_SECONDS
    return own if request is None else min(own, request)


def _timeout(deadline: float) -> float:
    """The time one platform call of a build may take, or a 503 when none is left."""
    remaining = deadline - _clock()
    if remaining <= 0:
        raise _out_of_time("The store connection could not be set up in time; try again")
    return min(PLATFORM_TIMEOUT_SECONDS, remaining)


def _build(
    cache: WindowCache,
    key: tuple,
    failure_key: tuple,
    deadline: float,
    make: Callable[[float], Any],
) -> Any:
    """``cache[key]``, built by ``make(deadline)`` under :data:`_build_lock` when missing.

    A 503 the build raised within :data:`FAILURE_TTL_SECONDS` is raised again without a
    retry; a caller that cannot get the lock before ``deadline`` raises a 503. A 404, an
    :class:`IntegrationUnfit` and a spent budget are not remembered (a later request
    reads again)."""
    cached = cache.get(key)
    if cached is not None:
        return cached
    remembered = _failures.get(failure_key)
    if remembered is not None:
        raise UpstreamError(remembered)
    if not _build_lock.acquire(timeout=max(0.0, deadline - _clock())):
        raise _out_of_time("The store connection is still being set up; try again")
    try:
        cached = cache.get(key)
        if cached is not None:
            return cached
        remembered = _failures.get(failure_key)
        if remembered is not None:
            raise UpstreamError(remembered)
        try:
            return make(deadline)
        except _OutOfTime:
            raise
        except UpstreamError as exc:
            if exc.error.status == 503:
                _failures.put(failure_key, exc.error)
            raise
    finally:
        _build_lock.release()


def integration_id(tenant_id: str, connector_id: str, *, deadline: float | None = None) -> str:
    """The integration the connector reads its store with."""
    key = (tenant_id, connector_id)
    return _build(
        _integrations,
        key,
        ("connector", *key),
        _deadline(deadline),
        lambda until: _read_integration_id(key, until),
    )


def _read_integration_id(key: tuple[str, str], deadline: float) -> str:
    tenant_id, connector_id = key
    url = service_url(ServicePaths.CONNECTORS, quote(connector_id, safe=""))
    status, payload = _send(
        "GET", url, _signed("GET", url, tenant_id, None), None, _timeout(deadline)
    )
    if status != 200:
        code, _ = _error_fields(payload)
        if status == 404:
            raise UpstreamError(
                source_reads.RouteError(
                    404, "REPRESENTATION_UNAVAILABLE", "The asset's connector is gone"
                )
            )
        raise _unavailable(f"The connector read failed ({status} {code})")
    config = (payload.get("data") or {}).get("config") or {}
    value = str(config.get("integrationId") or "")
    if not value:
        raise _unavailable("The connector names no integration")
    _integrations.put(key, value)
    return value


def _secrets() -> Any:
    if secrets_client_factory is not None:
        return secrets_client_factory()
    import boto3
    from botocore.config import Config

    # Bounded so a hung Secrets Manager call cannot hold the build lock past the budget:
    # at most two attempts of a 1 s connect and a 2 s read.
    return boto3.client(
        "secretsmanager",
        config=Config(
            connect_timeout=1, read_timeout=2, retries={"max_attempts": 2, "mode": "standard"}
        ),
    )


def _config(tenant_id: str, integration: str, deadline: float) -> TamsHttpClientConfig:
    url = service_url(ServicePaths.INTEGRATIONS, f"{quote(integration, safe='')}/resolve")
    body = b"{}"
    status, payload = _send(
        "POST", url, _signed("POST", url, tenant_id, body), body, _timeout(deadline)
    )
    if status != 200:
        code, _ = _error_fields(payload)
        # The resolve looks the id up in the request's tenant only: another tenant's
        # integration is "not found" too.
        if status == 404 and code == "INTEGRATION_NOT_FOUND":
            raise IntegrationUnfit("not_found")
        if status == 400 and code == "INTEGRATION_NOT_ACTIVE":
            raise IntegrationUnfit("not_active")
        raise _unavailable(f"The integration resolve failed ({status} {code})")
    data = payload.get("data") or {}
    if str(data.get("provider") or "").casefold() != "tams":
        raise IntegrationUnfit("not_tams")
    if str(data.get("type") or "").casefold() != STORAGE_CONNECTOR:
        raise IntegrationUnfit("not_storage_connector")
    secret_arn = str(data.get("secretArn") or "")
    if not secret_arn:
        raise _unavailable("The integration has no secret")
    if deadline - _clock() < SECRET_READ_SECONDS:  # it could outlast the budget
        raise _out_of_time("The store connection could not be set up in time; try again")
    try:
        value = _secrets().get_secret_value(
            SecretId=secret_arn, VersionStage=str(data.get("versionStage") or "AWSCURRENT")
        )
    except Exception:  # noqa: BLE001 — botocore ClientError, KMS denial, transport failure
        # A deleted, rotated-away or denied secret is an outage of this playback, not a
        # 500: answer 503 with Retry-After, and never echo the AWS error (it names ARNs).
        logger.warning("TAMS integration secret could not be read")
        raise _unavailable("The TAMS integration's secret could not be read") from None
    try:
        credentials = json.loads(value["SecretString"])
        scopes = credentials.get("scopes")
        scope = " ".join(
            token
            for item in (scopes if isinstance(scopes, list) else [scopes or ""])
            for token in re.split(r"[\s,]+", str(item).strip())
            if token
        )
        return TamsHttpClientConfig(
            endpoint=str(credentials["endpoint"]).rstrip("/"),
            token_url=str(credentials["tokenUrl"]),
            client_id=str(credentials["clientId"]),
            client_secret=str(credentials["clientSecret"]),
            scope=scope,
            timeout_seconds=max(1, math.ceil(STORE_ATTEMPT_SECONDS)),
        )
    except (KeyError, TypeError, ValueError):
        # never echo the secret: name only what is wrong with its shape
        raise _unavailable("The TAMS integration's credentials are incomplete") from None


class _DeadlineContext:
    """What :class:`HttpClient` asks a Lambda context: the time left before the deadline
    of the read under way, so it retries only while a whole attempt still fits."""

    @staticmethod
    def get_remaining_time_in_millis() -> int:
        deadline = _read_deadline.get()
        if deadline is None:
            return 1 << 30  # no request deadline: the policy's attempts alone bound it
        return int((deadline - _clock()) * 1000)


class _StoreHttp(HttpClient):
    """The store's and its token endpoint's HTTP client, bounded by the request deadline.

    An attempt reads for at most :data:`STORE_ATTEMPT_SECONDS` or the time left, whichever
    is less, and connects for at most :data:`STORE_CONNECT_SECONDS` per address; none
    starts with less than :data:`MIN_ATTEMPT_SECONDS` left (a 503 instead); a retry
    (:data:`STORE_RETRY`) runs only while a whole further attempt fits."""

    def __init__(self, service_name: str, base_url: str) -> None:
        super().__init__(
            HttpClientConfig(
                service_name=service_name,
                base_url=base_url,
                timeout_seconds=max(1, math.ceil(STORE_ATTEMPT_SECONDS)),
                retry_policy=STORE_RETRY,
                propagate_context=False,
            ),
            lambda_context=_DeadlineContext(),
        )

    def request(self, method: str, path: str, *, timeout: Any = None, **kwargs: Any) -> Any:
        attempt = min(float(timeout or STORE_ATTEMPT_SECONDS), STORE_ATTEMPT_SECONDS)
        deadline = _read_deadline.get()
        if deadline is not None:
            remaining = deadline - _clock()
            if remaining < MIN_ATTEMPT_SECONDS:
                raise _out_of_time("The store did not answer in time; try again")
            attempt = min(attempt, remaining)
        bounded = (min(STORE_CONNECT_SECONDS, attempt), attempt)  # (connect, read)
        return super().request(method, path, timeout=bounded, **kwargs)  # type: ignore[arg-type]


def _new_client(config: TamsHttpClientConfig) -> TamsHttpClient:
    """The playback store client: its reads and its token fetch are :class:`_StoreHttp`."""
    return TamsHttpClient(
        config,
        http_client=_StoreHttp("tams-api", config.endpoint),
        token_http_client=_StoreHttp("tams-cognito", config.token_url),
    )


client_factory: Callable[[TamsHttpClientConfig], Any] = _new_client


def store_for_integration(
    tenant_id: str, integration: str, *, deadline: float | None = None
) -> Any:
    """The store client for one integration of ``tenant_id`` (cached per both).

    ``deadline`` is the request's (:func:`request_deadline`); the build has its own
    :data:`BUILD_BUDGET_SECONDS` within it."""
    key = (tenant_id, integration)

    def make(until: float) -> Any:
        client = client_factory(_config(tenant_id, integration, until))
        _clients.put(key, client)
        return client

    return _build(
        _clients,
        key,
        ("integration", *key),
        _deadline(deadline),
        make,
    )


def store(tenant_id: str, connector_id: str, *, deadline: float | None = None) -> tuple[str, Any]:
    """``(integration id, client)`` for the asset's connector."""
    deadline = request_deadline() if deadline is None else deadline
    integration = integration_id(tenant_id, connector_id, deadline=deadline)
    return integration, store_for_integration(tenant_id, integration, deadline=deadline)


def get(
    tenant_id: str,
    connector_id: str,
    path: str,
    params: dict[str, str] | None = None,
    *,
    closed: bool,
    deadline: float | None = None,
) -> tuple[Any, str | None]:
    """One store page (JSON, next target) for the asset's connector, cached by ``closed``.

    ``deadline`` is the request's (:func:`request_deadline`; a new one when ``None``)."""
    deadline = request_deadline() if deadline is None else deadline
    integration = integration_id(tenant_id, connector_id, deadline=deadline)
    return get_for_integration(
        tenant_id, integration, path, params, closed=closed, deadline=deadline
    )


def get_for_integration(
    tenant_id: str,
    integration: str,
    path: str,
    params: dict[str, str] | None = None,
    *,
    closed: bool,
    deadline: float | None = None,
) -> tuple[Any, str | None]:
    """One store page (JSON, next target) read with ``integration``, cached by ``closed``.

    The read (and the token fetch it may need) is bounded by ``deadline``, the request's
    (:func:`request_deadline`; a new one when ``None``): past it, or when the store times
    out or cannot be reached, it raises a 503 with ``Retry-After``."""
    deadline = request_deadline() if deadline is None else deadline
    client = store_for_integration(tenant_id, integration, deadline=deadline)
    key = (tenant_id, integration, path, tuple(sorted((params or {}).items())))
    cache = _closed_pages if closed else _open_pages
    cached = cache.get(key)
    if cached is not None:
        return cached
    token = _read_deadline.set(deadline)
    try:
        result = client.get_page(path, params=params)
    except TamsAuthenticationError:
        _clients.put(key[:2], None)
        raise _unavailable("The store refused the integration's credentials") from None
    except TamsResponseError as exc:
        raise _unavailable(f"The store answered unusably: {exc}") from None
    except HttpClientError as exc:
        status = getattr(exc, "upstream_status_code", None)
        if status == 404:
            raise UpstreamError(
                source_reads.RouteError(404, "REPRESENTATION_UNAVAILABLE", "No such flow")
            ) from None
        if isinstance(status, int) and 400 <= status < 500 and status not in _NOT_THE_CALLERS:
            # The store judged this request malformed (400, 422, ...): the caller's, not an outage.
            raise UpstreamError(
                source_reads.RouteError(
                    400, "PLAYBACK_REQUEST_INVALID", f"The store rejected the request ({status})"
                )
            ) from None
        if status == 401:
            _clients.put(key[:2], None)
        # A timeout or an unreachable store (HttpTimeoutError, HttpNetworkError) too.
        raise _unavailable(f"The store request failed ({status or type(exc).__name__})") from None
    finally:
        _read_deadline.reset(token)
    cache.put(key, result)
    return result


def clear_caches() -> None:
    """Test seam."""
    for cache in (_integrations, _clients, _open_pages, _closed_pages, _failures):
        cache.clear()
