"""Neptune Database openCypher client with IAM SigV4 authentication.

Provides an async client that runs openCypher queries against a Neptune Database
(Serverless) cluster's ``/openCypher`` HTTPS endpoint, signs every request with
SigV4 for the ``neptune-db`` service, enforces a tenant id on every query, and
retries the failures Neptune documents as retryable with exponential backoff.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from typing import Any
from urllib.parse import urlencode

import httpx
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.session import Session

logger = logging.getLogger(__name__)

# SigV4 service name for the Neptune Database data plane.
SIGV4_SERVICE = "neptune-db"

# Environment variables the CDK construct sets on every graph Lambda.
ENV_ENDPOINT = "NEPTUNE_ENDPOINT"
ENV_PORT = "NEPTUNE_PORT"
DEFAULT_PORT = 8182

# Path of the openCypher HTTPS endpoint.
OPENCYPHER_PATH = "/openCypher"

# Timeout configuration
CONNECTION_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 30

# Retry configuration
MAX_RETRY_ATTEMPTS = 3
RETRY_BASE_DELAY_MS = 200
RETRY_MAX_DELAY_MS = 4000

#: Neptune engine error codes that are safe to retry, per the Neptune "Graph Engine
#: Error Messages and Codes" table. ``ConcurrentModificationException`` is the one
#: that matters most: two MERGEs of one shared vertex (the lineage projector's
#: prompt/model/invocation vertices under fan-in) collide and Neptune asks the client
#: to retry. ``ConstraintViolationException`` is a 400 that Neptune nevertheless
#: documents as transient for the same reason (an edge's endpoint mid-write).
RETRYABLE_ERROR_CODES = frozenset(
    {
        "ConcurrentModificationException",
        "ConstraintViolationException",
        "ThrottlingException",
        "TooManyRequestsException",
        "MemoryLimitExceededException",
        "QueryLimitExceededException",
    }
)

#: Engine error codes that are NOT retryable even though Neptune returns them as a
#: 5xx. ``TimeLimitExceededException`` is "maybe" in Neptune's table: a query that
#: hit the server timeout will hit it again, and retrying it only triples the load
#: that caused it.
NON_RETRYABLE_SERVER_CODES = frozenset(
    {
        "InternalFailureException",
        "TimeLimitExceededException",
    }
)


class TenantIsolationError(Exception):
    """Raised when a query is attempted without a tenant_id.

    Prevents any query from reaching Neptune without tenant isolation, enforcing
    multi-tenancy at the client level.
    """

    def __init__(self, message: str = "tenant_id is required for all Neptune queries"):
        super().__init__(message)


class NeptuneClientError(Exception):
    """Raised when Neptune returns an error (after retries, where retryable).

    Attributes:
        status_code: HTTP status code from Neptune (``None`` for connection errors).
        response_body: Raw response body for debugging.
        code: Neptune engine error code (e.g. ``MalformedQueryException``), when the
            response carried one.
    """

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        response_body: str | None = None,
        code: str | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body
        self.code = code


def error_code(body: str | None) -> str | None:
    """The ``code`` field of a Neptune JSON error body, if there is one."""
    if not body:
        return None
    try:
        parsed = json.loads(body)
    except ValueError:
        return None
    code = parsed.get("code") if isinstance(parsed, dict) else None
    return code if isinstance(code, str) else None


def is_retryable(status_code: int, body: str | None) -> bool:
    """Whether a non-200 Neptune response should be retried.

    Codes Neptune documents as retryable are retried whatever their status (one,
    ``ConstraintViolationException``, is a 400). Codes listed as not retryable on
    a 5xx are not. Everything else, including an unlisted code and a code-less
    load balancer 502/503/504, falls back to the status: retried when it is a 5xx
    or a 429, not otherwise.
    """
    code = error_code(body)
    if code in RETRYABLE_ERROR_CODES:
        return True
    if code in NON_RETRYABLE_SERVER_CODES:
        return False
    return status_code == 429 or status_code >= 500


class NeptuneClient:
    """SigV4-authenticated async openCypher client for a Neptune Database cluster.

    Configuration:
        - HTTP/1.1 (Neptune's REST endpoints do not support HTTP/2)
        - Connection timeout: 5 seconds; read timeout: 30 seconds
        - Retry: 3 attempts with exponential backoff on retryable engine errors,
          coded-less 5xx/429 and connection errors

    Args:
        endpoint: Cluster or reader endpoint host (no scheme, no port).
        port: Cluster port (default 8182).
        region: AWS region. Defaults to AWS_REGION or AWS_DEFAULT_REGION.
    """

    def __init__(self, endpoint: str, port: int = DEFAULT_PORT, region: str | None = None) -> None:
        if not endpoint:
            raise ValueError("Neptune endpoint is required")
        self._endpoint = endpoint
        self._port = int(port)
        self._region = (
            region
            or os.environ.get("AWS_REGION")
            or os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
        )
        self._session = Session()
        self._http_client: httpx.AsyncClient | None = None

    @classmethod
    def from_env(cls) -> NeptuneClient:
        """Build a client from ``NEPTUNE_ENDPOINT`` / ``NEPTUNE_PORT``.

        The CDK construct sets the writer endpoint on Lambdas that write and the read
        endpoint on read-only ones, so callers never choose an endpoint themselves.

        Raises:
            KeyError: If ``NEPTUNE_ENDPOINT`` is not set.
        """
        return cls(
            endpoint=os.environ[ENV_ENDPOINT],
            port=int(os.environ.get(ENV_PORT) or DEFAULT_PORT),
        )

    @property
    def endpoint(self) -> str:
        return self._endpoint

    @property
    def port(self) -> int:
        return self._port

    @property
    def region(self) -> str:
        return self._region

    @property
    def _client(self) -> httpx.AsyncClient:
        """Lazy-initialize the async HTTP client with configured timeouts."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    connect=CONNECTION_TIMEOUT_SECONDS,
                    read=READ_TIMEOUT_SECONDS,
                    write=READ_TIMEOUT_SECONDS,
                    pool=CONNECTION_TIMEOUT_SECONDS,
                ),
                http2=False,
            )
        return self._http_client

    async def close(self) -> None:
        """Close the underlying HTTP client and release resources."""
        if self._http_client and not self._http_client.is_closed:
            await self._http_client.aclose()
            self._http_client = None

    def _sign_request(self, method: str, url: str, headers: dict, body: str) -> dict:
        """Sign an HTTP request with SigV4 for the ``neptune-db`` service.

        Returns:
            Headers dict with the SigV4 authorization headers added.
        """
        credentials = self._session.get_credentials()
        if credentials is None:
            raise NeptuneClientError("No AWS credentials available for SigV4 signing")

        request = AWSRequest(method=method, url=url, headers=headers, data=body)
        SigV4Auth(credentials.get_frozen_credentials(), SIGV4_SERVICE, self._region).add_auth(
            request
        )
        return dict(request.headers)

    def _validate_tenant_id(self, tenant_id: str | None) -> None:
        if not tenant_id:
            raise TenantIsolationError()

    async def _post_with_retry(
        self, path: str, form: dict[str, str], read_timeout: float | None = None
    ) -> dict:
        """POST a form-encoded request with SigV4 signing and retries.

        ``read_timeout`` replaces :data:`READ_TIMEOUT_SECONDS` for each attempt of this
        request.

        Raises:
            NeptuneClientError: On a non-retryable error, or once retries run out.
        """
        url = f"https://{self._endpoint}:{self._port}{path}"
        body = urlencode(form)
        last_error: NeptuneClientError | None = None
        extra: dict[str, Any] = {}
        if read_timeout is not None:
            extra["timeout"] = httpx.Timeout(
                connect=CONNECTION_TIMEOUT_SECONDS,
                read=read_timeout,
                write=read_timeout,
                pool=CONNECTION_TIMEOUT_SECONDS,
            )

        for attempt in range(MAX_RETRY_ATTEMPTS):
            try:
                headers = {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                    "x-amz-content-sha256": hashlib.sha256(body.encode()).hexdigest(),
                    "host": f"{self._endpoint}:{self._port}",
                }
                signed_headers = self._sign_request("POST", url, headers, body)
                response = await self._client.request(
                    method="POST",
                    url=url,
                    content=body.encode(),
                    headers=signed_headers,
                    **extra,
                )

                if response.status_code == 200:
                    try:
                        return response.json()
                    except ValueError as e:
                        # A 200 whose body is not JSON: Neptune streamed part of the
                        # result and failed mid-response. Not safe to retry blindly.
                        raise NeptuneClientError(
                            f"Neptune returned an unreadable 200 response: {e}",
                            status_code=200,
                            response_body=response.text,
                        ) from e

                error = NeptuneClientError(
                    f"Neptune returned {response.status_code}: {response.text}",
                    status_code=response.status_code,
                    response_body=response.text,
                    code=error_code(response.text),
                )
                if not is_retryable(response.status_code, response.text):
                    raise error
                last_error = error

            except (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ConnectError) as e:
                last_error = NeptuneClientError(f"Connection error: {e}")
            except NeptuneClientError:
                raise
            except Exception as e:  # surfaced as a typed client error
                last_error = NeptuneClientError(f"Unexpected error: {e}")

            if attempt < MAX_RETRY_ATTEMPTS - 1:
                delay_seconds = min(RETRY_BASE_DELAY_MS * (2**attempt), RETRY_MAX_DELAY_MS) / 1000.0
                logger.warning(
                    "Neptune request failed (attempt %d/%d), retrying in %.3fs: %s",
                    attempt + 1,
                    MAX_RETRY_ATTEMPTS,
                    delay_seconds,
                    last_error,
                )
                await asyncio.sleep(delay_seconds)

        raise last_error  # type: ignore[misc]

    async def execute_query(
        self,
        query: str,
        parameters: dict[str, Any] | None = None,
        *,
        tenant_id: str,
        read_timeout: float | None = None,
    ) -> dict:
        """Execute an openCypher query.

        All queries require a tenant_id for multi-tenancy isolation. The client
        validates it before making any network request.

        Args:
            query: openCypher query string.
            parameters: Optional query parameters (sent as the ``parameters`` JSON
                form field).
            tenant_id: Tenant identifier for isolation. Required.
            read_timeout: Seconds each attempt may wait for the response, in place of
                :data:`READ_TIMEOUT_SECONDS`. A caller behind API Gateway's 29-second
                limit passes a shorter one for a bounded query, so a read that hangs
                is retried before the gateway gives up on the request.

        Returns:
            The parsed JSON response, ``{"results": [...]}``.

        Raises:
            TenantIsolationError: If tenant_id is missing or empty.
            NeptuneClientError: If the request fails.
        """
        self._validate_tenant_id(tenant_id)

        form = {"query": query}
        if parameters:
            form["parameters"] = json.dumps(parameters)
        return await self._post_with_retry(OPENCYPHER_PATH, form, read_timeout)
