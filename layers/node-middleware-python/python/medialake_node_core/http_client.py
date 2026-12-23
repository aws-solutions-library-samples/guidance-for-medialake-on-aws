"""HTTP client used by node handlers for calls to external services.

Features:

* Default timeout of 30 seconds on every call.
* Automatic retry on 5xx responses and transport-level errors with
  exponential backoff (``0.5 * 2 ** attempt`` seconds).
* Injects the active ``correlation_id`` into the ``X-Correlation-Id``
  header on every outbound request so downstream services see the
  same trace id the middleware uses in logs.
* ``requests`` is imported lazily inside the methods so the layer
  bundle can ship without ``requests`` for unit tests; a clear
  :class:`RuntimeError` is raised if the library is missing at call
  time.

## Signing only for Media Lake and AWS

``sign`` chooses the SigV4 service (see :meth:`HttpClient._request`). A signed
request carries the node role's session credentials — the ``Authorization`` header
and ``X-Amz-Security-Token`` ARE those credentials, usable by whoever receives them
until the session expires — so signing is host-checked:

* ``sign="execute-api"`` (the default) signs only for a Media Lake service: an API
  Gateway (``*.execute-api.<region>.amazonaws.com``) or a host named by one of the
  service URL variables the deploy step injects (``PLATFORM_API_BASE_URL``,
  ``*_SERVICE_URL``, ``*_BASE_URL``). Only these receive the tenant, correlation and
  source-service headers.
* ``sign="<another AWS service>"`` (e.g. ``bedrock-agentcore``) signs only for an AWS
  endpoint host.
* ``sign=None`` sends an external call: unsigned, with no Media Lake headers.

A signed request to any other host is refused with :class:`ExternalHostRefusedError`.
A third party that needs an integration credential is ``ctx.external_http``'s job.

An S3 **presigned** URL (``X-Amz-Signature`` in its query — a Media Lake service's
short-lived download link, such as a Models Service ``resultRef``) is always sent as an
external call. It carries its own authorisation, and S3 rejects a request that also
carries a SigV4 header.

Behaviour:

* ``ctx.http`` is one of the mandatory utility helpers.
* Outbound requests carry the correlation id.
* Structured cross-service tracing.
"""

from __future__ import annotations

import json as _json
import logging
import os
import re
import time
import urllib.parse
from collections.abc import Mapping
from typing import Any

from medialake_node_core import call_recorder
from medialake_node_core.correlation import CORRELATION_HEADER

__all__ = [
    "EXECUTION_ID_HEADER",
    "PIPELINE_NODE_SERVICE_ID",
    "SOURCE_SERVICE_HEADER",
    "ExternalHostRefusedError",
    "HttpClient",
    "caller_proof_headers",
    "platform_hosts",
]


class ExternalHostRefusedError(ValueError):
    """``ctx.http`` was pointed at a host that is not a Media Lake service."""


_EXECUTE_API_HOST = re.compile(r"^[a-z0-9]+\.execute-api\.[a-z0-9-]+\.amazonaws\.com$")
_SERVICE_URL_ENV = re.compile(r"^[A-Z0-9_]*(_SERVICE_URL|_BASE_URL)$")


def platform_hosts(env: Mapping[str, str] | None = None) -> frozenset[str]:
    """Hosts named by the service URL variables in ``env`` (default: the process env)."""
    source = os.environ if env is None else env
    hosts: set[str] = set()
    for name, value in source.items():
        if not _SERVICE_URL_ENV.match(name) or not value:
            continue
        try:
            parts = urllib.parse.urlsplit(value.strip())
        except ValueError:
            continue
        if parts.scheme == "https" and parts.hostname:
            hosts.add(parts.hostname.casefold())
    return frozenset(hosts)


def _is_platform_host(host: str, region: str, env: Mapping[str, str] | None) -> bool:
    host = host.casefold()
    if _EXECUTE_API_HOST.match(host) and host.endswith(f".execute-api.{region}.amazonaws.com"):
        return True
    return host in platform_hosts(env)


def _is_presigned(parts: urllib.parse.SplitResult) -> bool:
    query = urllib.parse.parse_qs(parts.query)
    return parts.scheme == "https" and bool(query.get("X-Amz-Signature"))


#: Public AWS endpoint suffixes — the only hosts ``sign=<another AWS service>`` signs for.
_AWS_HOST_SUFFIXES: tuple[str, ...] = (".amazonaws.com", ".api.aws", ".amazonaws.com.cn")


def _is_aws_host(host: str) -> bool:
    return host.casefold().endswith(_AWS_HOST_SUFFIXES)


#: HTTP status codes we always retry on (transient server failures).
_RETRY_STATUS_CODES: frozenset[int] = frozenset({500, 502, 503, 504})

#: Throttling. Retried on every method, even when ``retry_on`` is empty: a 429 means the
#: server refused the request before doing any work, so repeating it cannot do the work
#: twice (``ctx.external_http`` treats it the same way). The wait honours
#: ``Retry-After`` up to :data:`_MAX_RETRY_AFTER_SECONDS`.
_THROTTLE_STATUS = 429

#: How many times a throttled call is retried, separately from ``max_retries``: rate
#: limits clear in seconds, and a node that reads in a loop (smart-crop polls a feed in
#: 30 s windows) meets them far more often than it meets a 5xx.
_THROTTLE_RETRIES = 6

#: Ceiling on one throttle wait, and on an honoured ``Retry-After``.
_MAX_RETRY_AFTER_SECONDS = 20.0
_THROTTLE_CAP_SECONDS = 8.0


class ThrottlingError(RuntimeError):
    """A call was still throttled (HTTP 429) after the client's own backoff.

    Named for the contract alias (``contracts/errors/error-classes.json``), so it
    classifies as :class:`~medialake_node_core.errors.NodeThrottledError` and Step
    Functions retries the step with the long throttle backoff rather than failing it. Carries the response for a caller that
    wants to read it.
    """

    def __init__(self, message: str, response: Any = None) -> None:
        super().__init__(message)
        self.response = response


def _throttle_delay(response: Any, attempt: int) -> float:
    """Seconds to wait after a 429: ``Retry-After`` when given, else jittered backoff."""
    raw = (getattr(response, "headers", None) or {}).get("Retry-After")
    if raw:
        try:
            return max(0.0, min(float(str(raw).strip()), _MAX_RETRY_AFTER_SECONDS))
        except ValueError:
            pass  # an HTTP-date; fall back to backoff
    import random

    window = min(_THROTTLE_CAP_SECONDS, 0.5 * (2**attempt))
    return random.uniform(window / 2, window)


#: Header naming WHICH of its service identities the caller acts as. Not an
#: identity: the custom authorizer resolves the caller from the signed identity
#: proof (see :mod:`medialake_node_core.identity_proof`); a pipeline role is only
#: ever ``pipeline-node``, so for a node this header is informational.
SOURCE_SERVICE_HEADER = "X-Source-Service"

#: Service identity pipeline node Lambdas call internal APIs as. Must have a
#: matching ``SERVICE#{id}`` registry item (seeded by the ApiStack) whose
#: ``allowedActions`` cover the node→service calls (asset resolve/register,
#: metadata writes, model invocation).
PIPELINE_NODE_SERVICE_ID = "pipeline-node"

#: Names the run this call belongs to. The authorizer reads the run's own record to learn
#: who started it, and decides a collections call as that person (design:
#: pipeline-run-as). It only NAMES the run: the authorizer checks the run belongs to the
#: pipeline of the role that signed, and takes the person from the record, never from here.
EXECUTION_ID_HEADER = "X-ML-Execution-Id"


def caller_proof_headers(url: str, credentials: Any) -> dict[str, str]:
    """The ``X-ML-Caller-Proof`` header for a SigV4 call to the Media Lake API.

    The authorizer verifies the proof with STS and takes a proven node's tenant
    from its pipeline role's tag (service-caller-proof design, section 8). The
    module is a copy of ``shared_utilities.caller_proof`` (a test keeps them
    equal), because container nodes copy this package but not shared-utilities.
    When the proof cannot be made, the call goes out unproven: the authorizer
    counts it, or refuses it once proofs are required.
    """
    from medialake_node_core import caller_proof

    try:
        return caller_proof.proof_headers(url, credentials=credentials)
    except Exception as err:
        logging.getLogger(__name__).warning(
            "caller proof unavailable", extra={"error": type(err).__name__}
        )
        return {}


class HttpClient:
    """Retrying HTTP client with correlation-id injection.

    Args:
        correlation_id: Correlation id stamped onto the
            ``X-Correlation-Id`` header on every request.
        timeout: Default request timeout in seconds.
        max_retries: Maximum number of retries on top of the initial
            request (``0`` disables retries).
        sleep: Sleep function used between retries.  Injectable for
            tests; defaults to :func:`time.sleep`.
    """

    def __init__(
        self,
        *,
        correlation_id: str,
        tenant_id: str = "",
        execution_id: str = "",
        region: str | None = None,
        credentials_provider: Any = None,
        timeout: float = 30.0,
        max_retries: int = 2,
        sleep: Any = None,
    ) -> None:
        self.correlation_id = correlation_id
        # Tenant the node acts on behalf of. Sent as ``X-Tenant-Id`` so the
        # service authorizer scopes IAM/service-principal calls to the right
        # tenant (it otherwise defaults service principals to ``system``).
        self.tenant_id = tenant_id
        # The run this node is a step of (see ``EXECUTION_ID_HEADER``).
        self.execution_id = execution_id
        self.region = region or os.environ.get("AWS_REGION", "us-east-1")
        self._credentials_provider = credentials_provider
        self.timeout = timeout
        self.max_retries = max_retries
        self._sleep = sleep if sleep is not None else time.sleep

    def _get_credentials(self) -> Any:
        """Return botocore credentials for SigV4, or ``None`` (tests/local)."""
        if self._credentials_provider is not None:
            return self._credentials_provider()
        try:
            import boto3

            return boto3.Session().get_credentials()
        except Exception:  # pragma: no cover - no creds available
            return None

    def _sign_headers(
        self,
        method: str,
        url: str,
        body: str,
        headers: dict[str, str],
        service: str = "execute-api",
    ) -> dict[str, str]:
        """SigV4-sign the request, returning signed headers.

        For ``execute-api`` (Media Lake's own services) the request also carries
        the node's identity proof (``X-ML-Identity-Proof``, a presigned
        ``sts:GetCallerIdentity``): API Gateway does not verify SigV4 on the
        custom-authorized API, so the proof is what the authorizer verifies — at
        STS — to learn this node's pipeline role, and through the role's tags its
        tenant and pipeline. Added before signing, so it is inside the signature.

        Falls back to the unsigned headers when no credentials are available
        (unit tests / local).
        """
        credentials = self._get_credentials()
        if credentials is None:
            return headers
        try:
            from botocore.auth import SigV4Auth
            from botocore.awsrequest import AWSRequest
        except ImportError:  # pragma: no cover - botocore ships in the runtime
            return headers
        frozen = (
            credentials.get_frozen_credentials()
            if hasattr(credentials, "get_frozen_credentials")
            else credentials
        )
        if service == "execute-api":
            from medialake_node_core.identity_proof import (
                IDENTITY_PROOF_HEADER,
                audience_for_url,
                mint_identity_proof,
            )

            headers = {
                **headers,
                IDENTITY_PROOF_HEADER: mint_identity_proof(
                    audience=audience_for_url(url), credentials=frozen, region=self.region
                ),
            }
            # The caller proof (X-ML-Caller-Proof) too, also inside the signature:
            # the authorizer checks each proof with its own verifier.
            headers = {**headers, **caller_proof_headers(url, credentials)}
        aws_request = AWSRequest(method=method, url=url, data=body, headers=headers)
        SigV4Auth(frozen, service, self.region).add_auth(aws_request)
        return dict(aws_request.headers)

    # ------------------------------------------------------------------
    # Public verbs
    # ------------------------------------------------------------------

    def get(self, url: str, **kwargs: Any) -> Any:
        """Issue a GET request, retrying on 5xx and transport errors."""
        return self._request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Any:
        """Issue a POST request, retrying on 5xx and transport errors."""
        return self._request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> Any:
        """Issue a PUT request, retrying on 5xx and transport errors."""
        return self._request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> Any:
        """Issue a PATCH request, retrying on 5xx and transport errors."""
        return self._request("PATCH", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> Any:
        """Issue a DELETE request, retrying on 5xx and transport errors."""
        return self._request("DELETE", url, **kwargs)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _request(
        self,
        method: str,
        url: str,
        *,
        sign: str | None = "execute-api",
        retry_on: frozenset[int] | None = None,
        retry_throttled: bool = True,
        **kwargs: Any,
    ) -> Any:
        """Execute a request with correlation-id injection and retries.

        ``sign`` is the SigV4 service to sign for: ``"execute-api"`` (the
        default, for Media Lake's own services), another AWS service name such
        as ``"bedrock-agentcore"``, or ``None`` for an external endpoint (sent
        without SigV4). The Media Lake service headers — correlation id, tenant,
        source-service — are sent to ``execute-api`` only: they mean nothing to
        any other service and should not leave the platform. ``retry_on`` overrides the status codes
        that are retried (default 500/502/503/504); pass ``frozenset()`` for a
        call that must not repeat, such as one that starts work.

        Throttling is separate: a 429 is retried with backoff whatever ``retry_on`` says
        (the server did no work, so a POST cannot run twice), then raised as
        :class:`ThrottlingError`, which the middleware classifies as throttled so Step
        Functions retries the step later. ``retry_throttled=False`` returns the 429.
        """
        try:
            import requests
        except ImportError as exc:  # pragma: no cover - only hit on broken layer
            msg = (
                "The 'requests' library is not installed; HttpClient cannot "
                "issue HTTP requests. Add 'requests' to the layer bundle."
            )
            raise RuntimeError(msg) from exc

        if not retry_throttled:
            kwargs["_retry_throttled"] = False
        # Fold query parameters into the URL BEFORE signing.
        #
        # SigV4 signs a canonical query string, so the signature must be computed
        # over the URL the request is actually sent to. Leaving ``params`` for
        # ``requests`` to append means signing a bare path and sending a
        # different URL, which API Gateway rejects with a 403
        # "signature we calculated does not match" — a failure that reads like a
        # credential problem and is invisible in local tests, because unsigned
        # requests (no credentials) work fine.
        params = kwargs.pop("params", None)
        if params:
            from urllib.parse import urlencode

            # ``requests`` accepts a mapping OR a sequence of two-tuples (which
            # is how a caller sends a repeated key, e.g. ?tag=a&tag=b). Calling
            # ``.items()`` on the sequence form raises AttributeError, which the
            # node middleware classifies as RETRYABLE — so a perfectly valid call
            # would be retried to exhaustion. Normalize both shapes first.
            pairs = params.items() if hasattr(params, "items") else params
            query = urlencode([(k, v) for k, v in pairs if v is not None], doseq=True)
            if query:
                url = f"{url}{'&' if '?' in url else '?'}{query}"

        # Serialize a JSON body once so the SigV4 signature covers the exact
        # bytes sent (sign over ``data``, not requests' own json serialization).
        json_body = kwargs.pop("json", None)
        data = kwargs.pop("data", None)
        if json_body is not None and data is None:
            data = _json.dumps(json_body)

        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        if sign is not None and _is_presigned(parts):
            # A presigned URL carries its own authorisation, and S3 rejects a request
            # that also carries SigV4 — so it goes out as an external call: unsigned,
            # and without the Media Lake headers.
            sign = None
        # Checked only when there ARE credentials to leak, so a unit test that points
        # the client at a fake host without AWS credentials still runs.
        if sign is not None and self._get_credentials() is not None:
            if sign == "execute-api" and not _is_platform_host(host, self.region, None):
                raise ExternalHostRefusedError(
                    f"ctx.http signs requests with this node's AWS credentials and only "
                    f"calls Media Lake services; {host or 'this URL'} is not one. "
                    "Use ctx.external_http for third-party APIs (or sign=None for an "
                    "unauthenticated one)."
                )
            if sign != "execute-api" and not _is_aws_host(host):
                raise ExternalHostRefusedError(
                    f"ctx.http will not sign for {sign!r} with this node's AWS credentials "
                    f"to {host or 'this URL'}, which is not an AWS endpoint. "
                    "Use ctx.external_http for third-party APIs."
                )

        headers = dict(kwargs.pop("headers", None) or {})
        if data is not None:
            headers.setdefault("Content-Type", "application/json")
        if sign is None:
            # External endpoint: no platform headers, no signature.
            kwargs.setdefault("timeout", self.timeout)
            return self._send(requests, method, url, data, headers, retry_on, kwargs)
        if sign == "execute-api":
            # Media Lake service headers go to Media Lake services only.
            headers.setdefault(CORRELATION_HEADER, self.correlation_id)
            if self.tenant_id:
                headers.setdefault("X-Tenant-Id", self.tenant_id)
            # Which service identity this call acts as. Informational for a node —
            # the authorizer resolves the caller from the identity proof added in
            # _sign_headers, and a pipeline role is only ever pipeline-node.
            headers.setdefault(SOURCE_SERVICE_HEADER, PIPELINE_NODE_SERVICE_ID)
            if self.execution_id:
                headers.setdefault(EXECUTION_ID_HEADER, self.execution_id)
        headers = self._sign_headers(method, url, data or "", headers, service=sign)
        # ``requests`` strips ``Authorization`` on a cross-host redirect but not
        # ``X-Amz-Security-Token``; a service has no reason to redirect a signed
        # call, so a redirect is returned, not followed.
        kwargs.setdefault("allow_redirects", False)
        kwargs.setdefault("timeout", self.timeout)
        return self._send(requests, method, url, data, headers, retry_on, kwargs)

    def _send(
        self,
        requests: Any,
        method: str,
        url: str,
        data: Any,
        headers: dict[str, str],
        retry_on: frozenset[int] | None,
        kwargs: dict[str, Any],
    ) -> Any:
        """Send with retries, recording every attempt.

        A 429 is retried with backoff (honouring ``Retry-After``) on every method, then
        raised as :class:`ThrottlingError`; ``retry_throttled=False`` on the request
        returns it instead. The flag rides in ``kwargs`` (popped here) so ``_send``'s
        signature stays what node tests that replace it expect.
        """
        retry_throttled = bool(kwargs.pop("_retry_throttled", True))
        retry_codes = _RETRY_STATUS_CODES if retry_on is None else retry_on
        transport_errors: tuple[type[BaseException], ...] = (
            requests.ConnectionError,
            requests.Timeout,
        )

        throttled = 0
        attempt = 0
        while True:
            # Every attempt is recorded, retries included: "it failed twice
            # with 503, then worked" is exactly what the step inspector should
            # show (call_recorder; a no-op outside a node run).
            started = time.perf_counter()
            try:
                response = requests.request(method, url, data=data, headers=headers, **kwargs)
            except transport_errors as exc:
                call_recorder.record(
                    kind="http",
                    target=url,
                    operation=method.upper(),
                    request={
                        "headers": call_recorder.headers(headers),
                        "body": call_recorder.parse_body(data),
                    },
                    duration_ms=(time.perf_counter() - started) * 1000,
                    error=f"{type(exc).__name__}: {exc}",
                )
                if attempt >= self.max_retries:
                    raise
                self._sleep(0.5 * (2**attempt))
                attempt += 1
                continue
            call_recorder.record(
                kind="http",
                target=url,
                operation=method.upper(),
                request={
                    "headers": call_recorder.headers(headers),
                    "body": call_recorder.parse_body(data),
                },
                response={
                    "headers": call_recorder.headers(getattr(response, "headers", None)),
                    "body": call_recorder.parse_body(getattr(response, "content", None)),
                },
                status=getattr(response, "status_code", None),
                duration_ms=(time.perf_counter() - started) * 1000,
            )

            if response.status_code == _THROTTLE_STATUS and retry_throttled:
                if throttled >= _THROTTLE_RETRIES:
                    host = urllib.parse.urlsplit(url).hostname or "the service"
                    raise ThrottlingError(
                        f"{host} kept throttling (HTTP 429) after {throttled} retries",
                        response,
                    )
                self._sleep(_throttle_delay(response, throttled))
                throttled += 1
                continue

            if response.status_code in retry_codes and attempt < self.max_retries:
                self._sleep(0.5 * (2**attempt))
                attempt += 1
                continue

            return response
