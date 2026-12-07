"""``ctx.external_http`` — calling third-party APIs, with or without an API key.

``ctx.http`` is for Media Lake's own services: it SigV4-signs every request with the
node role's session credentials, so it must never be pointed at anyone else. This
client is the other half. It never signs, and it is built to be pointed at URLs a
third party chose.

## Fetch policy (every hop, including redirects)

* **https only.**
* The host must resolve **only to public addresses** — loopback, private, link-local
  (including ``169.254.169.254``), carrier-grade NAT, multicast and reserved ranges are
  refused, on every address the name returns, not just the first.
* The connection is made **to the address that was checked**, not re-resolved, so a
  name cannot pass the check and then resolve somewhere else (DNS rebinding). TLS still
  verifies the certificate against the hostname, via SNI.
* **Redirects are followed by hand**, a bounded number of times, each hop checked again.
* The body is read to a **byte ceiling**; a declared ``Content-Length`` over it is
  refused before reading. ``Accept-Encoding: identity`` keeps the ceiling honest.
* 429 and 5xx are retried with backoff, honouring ``Retry-After`` up to a cap, and
  never past the **deadline** (by default, the invocation's remaining time less a
  margin for the middleware to persist the result). 5xx is retried only for ``GET``
  and ``HEAD``: a retried ``POST`` could do its work twice.

## Credentials

A credential travels only as ``auth=`` — an :class:`~medialake_node_core.credentials.Auth`
from ``ctx.credentials``::

    cred = ctx.credentials.optional("europeanaIntegration")
    resp = ctx.external_http.get(url, auth=cred.as_header("X-Api-Key"))

* **Host binding.** The request is refused, before anything is sent, unless the URL's
  host is one the binding allows: the node manifest's ``hosts`` (narrowed by the
  integration's own ``allowed_hosts``), or for a node-type-scoped field such as HTTP
  Request's, the integration's ``allowed_hosts`` (``*.domain`` patterns allowed), or any
  host when the integration names none. SSRF checks apply either way.
* **Redirects.** The credential is sent again only to the SAME origin. A redirect that
  leaves it drops the credential; if the new URL still carries the key (a server that
  echoes the query string into ``Location``), the redirect is refused.
* **Nowhere else.** Before each hop the outgoing URL, headers and body are checked for
  any registered secret that did not arrive through ``auth=`` for that host. Such a
  request is refused: a key pasted into ``headers=`` or ``params=`` bypasses host
  binding, so it is not allowed to leave.
* **Query-string keys** (DPLA, Flickr) are added per hop and removed from the returned
  :attr:`Response.url`. Messages and log lines name the host only, never a URL.
* **Rotation.** On a 401 or 403 from a host the credential was sent to, the secret is
  re-read; if its version changed (the key was rotated since this container cached it)
  the request is retried once with the new key. Otherwise the 401/403 is returned for
  the node to report as a bad key.
* **OAuth 2.0 client credentials** (``auth=cred.as_oauth2()``): an access token is
  obtained from the integration's token URL first (:mod:`medialake_node_core.oauth2`)
  and sent as the bearer token. On a 401 or 403 the cached token is dropped and the
  request retried once with a new one (and the new secret, if it was rotated).

## What raises

Non-2xx responses are RETURNED — what a 404 or 403 means is the caller's to decide. Only
a policy violation (:class:`FetchRefusedError`, a ``ValueError``: permanent) or exhausting
the retries or the deadline (:class:`TransientFetchError`, a ``ConnectionError``:
retryable) raises.

## Recorded

Every hop that is sent is recorded for the step's Calls tab
(:mod:`medialake_node_core.call_recorder`), like ``ctx.http``'s calls: the URL before
``auth=`` is applied, the caller's own headers (allowlisted), and the response. The
credential is never part of what is recorded.

"""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import socket
import ssl
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from medialake_node_core import call_recorder, oauth2, redaction
from medialake_node_core.credentials import Auth, CredentialStore

__all__ = [
    "DEFAULT_USER_AGENT",
    "ExternalHttp",
    "FetchRefusedError",
    "Response",
    "TransientFetchError",
    "is_public_address",
]

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "MediaLake-Node/1.0 "
    "(+https://github.com/aws-solutions-library-samples/guidance-for-media-lake-on-aws)"
)

_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_AUTH_REJECTED = frozenset({401, 403})
_IDEMPOTENT = frozenset({"GET", "HEAD"})
_MAX_REDIRECTS = 4
_MAX_RETRY_AFTER_SECONDS = 10.0
_DEFAULT_MAX_BYTES = 4 * 1024 * 1024


class FetchRefusedError(ValueError):
    """The URL, where it led, or what it would have carried broke policy. Never retried."""


class TransientFetchError(ConnectionError):
    """The target could not be reached, or kept refusing, within the budget.

    ``status`` is the last HTTP status when the target answered (429 or a 5xx) and
    ``None`` when it could not be reached at all; ``retry_after`` is its last
    ``Retry-After``. A caller that must classify a rate limit differently from an
    outage (``NodeThrottledError`` vs a transient failure) reads them.
    """

    def __init__(
        self, message: str, *, status: int | None = None, retry_after: str | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


@dataclass(frozen=True)
class Response:
    status: int
    #: The final URL, with any query-string credential removed.
    url: str
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def host(self) -> str:
        return _host(self.url)

    def text(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding, errors="replace")

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError as exc:
            raise TransientFetchError(f"{self.host} returned non-JSON") from exc


def is_public_address(address: str) -> bool:
    """Whether ``address`` is globally routable unicast.

    ``is_global`` excludes private, loopback, link-local, shared (100.64/10) and
    documentation ranges; multicast and reserved are checked separately because they
    are not all covered by it. An IPv4-mapped IPv6 address is judged as the IPv4 address
    it wraps, so ``::ffff:127.0.0.1`` is refused.
    """
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global and not ip.is_multicast and not ip.is_reserved)


def _host(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or "<no host>"
    except ValueError:
        return "<unparseable URL>"


def _origin(url: str) -> tuple[str, str, int]:
    parts = urllib.parse.urlsplit(url)
    return parts.scheme, (parts.hostname or "").casefold(), parts.port or 443


def _default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    return list(dict.fromkeys(info[4][0] for info in infos))


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """An HTTPS connection to a pre-checked address, verified against the hostname."""

    def __init__(
        self, host: str, address: str, *, port: int, timeout: float, context: ssl.SSLContext
    ) -> None:
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._pinned_address = address

    def connect(self) -> None:  # pragma: no cover - exercised against real sockets
        sock = socket.create_connection((self._pinned_address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _default_connection_factory(host: str, address: str, port: int, timeout: float) -> Any:
    return _PinnedHTTPSConnection(
        host, address, port=port, timeout=timeout, context=ssl.create_default_context()
    )


def _without_param(url: str, name: str) -> str:
    """``url`` with every ``name=`` query parameter removed."""
    parts = urllib.parse.urlsplit(url)
    if not parts.query:
        return url
    kept = [
        (k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k != name
    ]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(kept)))


def _with_param(url: str, name: str, value: str) -> str:
    parts = urllib.parse.urlsplit(url)
    extra = urllib.parse.urlencode({name: value})
    query = f"{parts.query}&{extra}" if parts.query else extra
    return urllib.parse.urlunsplit(parts._replace(query=query))


class _Guard:
    """Which secrets a hop may not carry outside ``auth=``."""

    def __init__(self, auth: Auth | None) -> None:
        self._own: redaction.Redactor | None = None
        if auth is not None:
            # The redactor the middleware installed already holds this value; a
            # private one covers a client used outside an invocation (tests, tools).
            self._own = redaction.Redactor()
            self._own.register(auth.credential.secret, label=auth.credential.field)
            if auth.token:
                self._own.register(auth.token, label=auth.credential.field)

    def carries_secret(self, *parts: str | bytes | None) -> bool:
        checkers = [r for r in (redaction.current(), self._own) if r is not None and r.active]
        return any(c.contains(p) for c in checkers for p in parts if p)


class ExternalHttp:
    """Unsigned HTTPS to third parties. See the module doc for the policy.

    ``resolver``, ``connection_factory``, ``sleep`` and ``clock`` are injectable so
    tests can exercise every refusal without the network.
    """

    def __init__(
        self,
        *,
        credentials: CredentialStore | None = None,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 12.0,
        max_retries: int = 2,
        deadline: float | None = None,
        resolver: Callable[[str, int], list[str]] | None = None,
        connection_factory: Callable[[str, str, int, float], Any] | None = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.credentials = credentials
        self.user_agent = user_agent
        self.timeout = timeout
        self.max_retries = max_retries
        #: Absolute, on ``clock``'s scale. ``None`` means no deadline.
        self.deadline = deadline
        self._resolve = resolver or _default_resolver
        self._connect = connection_factory or _default_connection_factory
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic

    # -- derivation -------------------------------------------------------

    def with_options(
        self,
        *,
        user_agent: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        budget: float | None = None,
    ) -> ExternalHttp:
        """A copy with different defaults. ``budget`` can only SHORTEN the deadline."""
        deadline = self.deadline
        if budget is not None:
            candidate = self._clock() + max(float(budget), 0.0)
            deadline = candidate if deadline is None else min(deadline, candidate)
        return ExternalHttp(
            credentials=self.credentials,
            user_agent=user_agent or self.user_agent,
            timeout=self.timeout if timeout is None else float(timeout),
            max_retries=self.max_retries if max_retries is None else int(max_retries),
            deadline=deadline,
            resolver=self._resolve,
            connection_factory=self._connect,
            sleep=self._sleep,
            clock=self._clock,
        )

    def with_budget(self, seconds: float) -> ExternalHttp:
        return self.with_options(budget=seconds)

    def remaining(self) -> float | None:
        """Seconds left before the deadline, or ``None`` when there is none."""
        return None if self.deadline is None else self.deadline - self._clock()

    # -- requests ---------------------------------------------------------

    def get(
        self,
        url: str,
        *,
        auth: Auth | None = None,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        accept: str = "*/*",
        max_bytes: int = _DEFAULT_MAX_BYTES,
    ) -> Response:
        return self.request(
            "GET",
            url,
            auth=auth,
            params=params,
            headers=headers,
            accept=accept,
            max_bytes=max_bytes,
        )

    def get_json(self, url: str, **kwargs: Any) -> tuple[int, Any]:
        """``get`` expecting JSON: ``(status, parsed)``; parsed is ``None`` off 2xx."""
        kwargs.setdefault("accept", "application/json")
        result = self.get(url, **kwargs)
        return result.status, (result.json() if result.ok else None)

    def post_json(self, url: str, payload: Any, **kwargs: Any) -> Response:
        headers = {"Content-Type": "application/json", **dict(kwargs.pop("headers", None) or {})}
        kwargs.setdefault("accept", "application/json")
        return self.request(
            "POST", url, body=json.dumps(payload).encode("utf-8"), headers=headers, **kwargs
        )

    def request(
        self,
        method: str,
        url: str,
        *,
        auth: Auth | None = None,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        accept: str = "*/*",
        max_bytes: int = _DEFAULT_MAX_BYTES,
    ) -> Response:
        method = method.upper()
        if params:
            sep = "&" if urllib.parse.urlsplit(url).query else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(dict(params), doseq=True)}"
        if auth is not None and not auth.allows(_host(url)):
            raise FetchRefusedError(
                f"the credential for {auth.credential.field!r} may not be sent to "
                f"{_host(url)}; it is bound to {list(auth.credential.hosts)}"
            )
        if auth is not None and self.credentials is not None:
            newest = self.credentials.latest(auth.credential)
            if newest is not auth.credential:
                auth = auth.with_credential(newest)
        if auth is not None and auth.placement == "oauth2":
            auth = auth.with_token(oauth2.access_token(self, auth.credential, clock=self._clock))
        result = self._with_retries(method, url, auth, dict(headers or {}), body, accept, max_bytes)
        if (
            auth is not None
            and auth.placement == "oauth2"
            and result.status in _AUTH_REJECTED
            and auth.allows(result.host)
        ):
            # The token may be revoked or the secret rotated: one retry with a new token.
            oauth2.forget(auth.credential)
            fresh = self.credentials.refresh(auth.credential) if self.credentials else None
            retry = auth.with_credential(fresh or auth.credential)
            logger.info(
                "external_http: %s rejected the token for %r; retrying once with a new one",
                result.host,
                auth.credential.field,
            )
            retry = retry.with_token(oauth2.access_token(self, retry.credential, clock=self._clock))
            return self._with_retries(
                method, url, retry, dict(headers or {}), body, accept, max_bytes
            )
        if (
            auth is not None
            and self.credentials is not None
            and result.status in _AUTH_REJECTED
            and auth.allows(result.host)
        ):
            fresh = self.credentials.refresh(auth.credential)
            if fresh is not None:
                logger.info(
                    "external_http: %s rejected %r; retrying once with its rotated value",
                    result.host,
                    auth.credential.field,
                )
                result = self._with_retries(
                    method,
                    url,
                    auth.with_credential(fresh),
                    dict(headers or {}),
                    body,
                    accept,
                    max_bytes,
                )
        return result

    # -- internals --------------------------------------------------------

    def _with_retries(
        self,
        method: str,
        url: str,
        auth: Auth | None,
        headers: dict[str, str],
        body: bytes | None,
        accept: str,
        max_bytes: int,
    ) -> Response:
        last_error = ""
        last_status: int | None = None
        last_retry_after: str | None = None
        for attempt in range(self.max_retries + 1):
            self._check_budget(url)
            try:
                result = self._follow(method, url, auth, headers, body, accept, max_bytes)
            except FetchRefusedError:
                raise
            except (OSError, http.client.HTTPException) as exc:
                # The exception's own text can quote the URL; keep only its class.
                last_error = type(exc).__name__
                delay = 0.5 * (2**attempt)
                if method not in _IDEMPOTENT:
                    raise TransientFetchError(f"{_host(url)} failed: {last_error}") from None
            else:
                retryable = result.status == 429 or (
                    result.status in _RETRY_STATUSES and method in _IDEMPOTENT
                )
                if not retryable:
                    return result
                last_error = f"HTTP {result.status}"
                last_status = result.status
                last_retry_after = result.headers.get("retry-after")
                delay = _retry_after(result.headers) or 0.5 * (2**attempt)
            if attempt < self.max_retries:
                logger.warning(
                    "external_http: %s from %s, retrying in %.1fs", last_error, _host(url), delay
                )
                self._sleep(self._bounded(delay))
        raise TransientFetchError(
            f"{_host(url)} unreachable after {self.max_retries + 1} attempts: {last_error}",
            status=last_status,
            retry_after=last_retry_after,
        )

    def _check_budget(self, url: str) -> None:
        left = self.remaining()
        if left is not None and left <= 0:
            raise TransientFetchError(f"time budget exhausted before calling {_host(url)}")

    def _bounded(self, seconds: float) -> float:
        left = self.remaining()
        return max(0.0, min(seconds, left if left is not None else seconds))

    def _follow(
        self,
        method: str,
        url: str,
        auth: Auth | None,
        headers: dict[str, str],
        body: bytes | None,
        accept: str,
        max_bytes: int,
    ) -> Response:
        guard = _Guard(auth)
        origin = _origin(url)
        current = url
        hop_auth = auth
        for _ in range(_MAX_REDIRECTS + 1):
            status, response_headers, data = self._one(
                method, current, hop_auth, headers, body, accept, max_bytes, guard
            )
            location = response_headers.get("location")
            if status in _REDIRECT_STATUSES and location:
                current = urllib.parse.urljoin(current, location)
                if hop_auth is not None and hop_auth.placement == "query":
                    current = _without_param(current, hop_auth.name)
                if hop_auth is not None and _origin(current) != origin:
                    hop_auth = None
                if status == 303 or (status in (301, 302) and method == "POST"):
                    method, body = "GET", None
                continue
            final = current
            if auth is not None and auth.placement == "query":
                final = _without_param(final, auth.name)
            return Response(status=status, url=final, body=data, headers=response_headers)
        raise FetchRefusedError(f"more than {_MAX_REDIRECTS} redirects from {_host(url)}")

    def _one(
        self,
        method: str,
        url: str,
        auth: Auth | None,
        headers: dict[str, str],
        body: bytes | None,
        accept: str,
        max_bytes: int,
        guard: _Guard,
    ) -> tuple[int, dict[str, str], bytes]:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        if parts.scheme != "https":
            raise FetchRefusedError(f"refusing a non-https URL on {host or '<no host>'}")
        if not host:
            raise FetchRefusedError("URL has no host")
        if auth is not None and not auth.allows(host):
            # Unreachable through ``request`` (checked there, and dropped on a
            # cross-origin redirect) — kept so the invariant holds at the send.
            raise FetchRefusedError(
                f"the credential for {auth.credential.field!r} may not go to {host}"
            )

        # Nothing may carry a secret except ``auth=`` — checked BEFORE it is added.
        header_values = [f"{k}:{v}" for k, v in headers.items()]
        if guard.carries_secret(url, *header_values, body):
            raise FetchRefusedError(
                f"refusing a request to {host} that carries a credential outside auth="
            )

        port = parts.port or 443
        addresses = self._resolve(host, port)
        if not addresses:
            raise FetchRefusedError(f"{host} did not resolve")
        # EVERY address must be public: a name returning one public and one private
        # address would otherwise be a coin toss away from the metadata service.
        if any(not is_public_address(a) for a in addresses):
            raise FetchRefusedError(f"{host} resolves to a non-public address")

        send_headers = {
            "Host": host if port == 443 else f"{host}:{port}",
            "User-Agent": self.user_agent,
            "Accept": accept,
            "Accept-Encoding": "identity",
            **headers,
        }
        send_url = url
        # What goes on the wire; ``body`` stays the caller's, which is what is recorded.
        send_body = body
        if auth is not None:
            pair = auth.header()
            if pair is not None:
                send_headers[pair[0]] = pair[1]
            query = auth.query()
            if query is not None:
                send_url = _with_param(url, *query)
            form = auth.form()
            if form is not None:
                encoded = urllib.parse.urlencode(form).encode("ascii")
                send_body = body + b"&" + encoded if body else encoded
        send_parts = urllib.parse.urlsplit(send_url)
        path = send_parts.path or "/"
        if send_parts.query:
            path = f"{path}?{send_parts.query}"

        timeout = self.timeout
        left = self.remaining()
        if left is not None:
            timeout = max(1.0, min(timeout, left))
        conn = self._connect(host, addresses[0], port, timeout)
        started = time.perf_counter()
        try:
            conn.request(method, path, body=send_body, headers=send_headers)
            response = conn.getresponse()
            response_headers = {k.lower(): v for k, v in response.getheaders()}
            declared = response_headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise FetchRefusedError(f"{host} declared {declared} bytes, over {max_bytes}")
            data = b"" if method == "HEAD" else _read_capped(response, max_bytes, host)
        except Exception as exc:
            _record(method, url, headers, body, started, error=type(exc).__name__)
            raise
        finally:
            conn.close()
        _record(
            method,
            url,
            headers,
            body,
            started,
            status=response.status,
            response_headers=response_headers,
            data=data,
        )
        return response.status, response_headers, data


def _record(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes | None,
    started: float,
    *,
    status: int | None = None,
    response_headers: Mapping[str, str] | None = None,
    data: bytes | None = None,
    error: str | None = None,
) -> None:
    """Record one hop for the step's Calls tab (a no-op outside a node run).

    ``url`` is the hop's URL BEFORE ``auth=`` is applied and ``headers`` are the
    caller's own, so the credential is never recorded; the recorder also keeps only
    allowlisted headers. ``error`` is the exception class only — its text can quote
    the URL, which is why messages here name the host alone.
    """
    if not call_recorder.is_recording():
        return
    call_recorder.record(
        kind="http",
        target=url,
        operation=method,
        request={"headers": call_recorder.headers(headers), "body": call_recorder.parse_body(body)},
        response=None
        if error
        else {
            "headers": call_recorder.headers(response_headers),
            "body": call_recorder.parse_body(data),
        },
        status=status,
        duration_ms=(time.perf_counter() - started) * 1000,
        error=error,
    )


def _read_capped(response: Any, limit: int, host: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(64 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise FetchRefusedError(f"{host} sent more than {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _retry_after(headers: dict[str, str]) -> float | None:
    raw = headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, min(float(raw.strip()), _MAX_RETRY_AFTER_SECONDS))
    except ValueError:
        return None
