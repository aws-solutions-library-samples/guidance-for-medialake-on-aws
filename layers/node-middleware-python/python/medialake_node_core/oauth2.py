"""OAuth 2.0 client-credentials tokens for node credentials (RFC 6749).

A node sends an ``oauth2_client_credentials`` integration with
``auth=cred.as_oauth2``.:class:`~medialake_node_core.external_http.ExternalHttp`
calls :func:`access_token` before the request: it POSTs
``grant_type=client_credentials`` to the integration's ``tokenUrl`` and sends the
returned access token as ``Authorization: Bearer``.

* **The token endpoint goes through ``external_http`` too**, so it is held to the same
  rules as any other call: https, public addresses only, the deadline, and the call
  recorder. The client secret is sent only to the token URL's host, with HTTP Basic
  (``client_secret_basic``, which every server must accept); a server that answers
  ``invalid_client`` to Basic is tried once with the id and secret in the form body
  (``client_secret_post``) instead.
* **Redaction.** The access token is registered with the invocation's redactor as soon
  as it is read, so it is scrubbed from logs, errors, outputs and the Calls tab like the
  client secret.
* **Caching.** A token is reused, per warm container, until 60 seconds before its
  ``expires_in`` (one hour when the server gives none). It is keyed by the secret's ARN
  and version, so a rotated secret never reuses a token issued for the old one.
  :func:`forget` drops it: ``external_http`` does that when the API answers 401 or 403,
  then retries once with a new token.

A refused exchange raises :class:`~medialake_node_core.errors.NodeCredentialError`
(permanent: the id, secret, scope or audience is wrong). Running out of retries or of
time raises ``TransientFetchError`` from ``external_http``, which is retryable.

"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from medialake_node_core import redaction
from medialake_node_core.credentials import Auth, Credential
from medialake_node_core.errors import NodeCredentialError

if TYPE_CHECKING:  # pragma: no cover
    from medialake_node_core.external_http import ExternalHttp

__all__ = ["access_token", "clear_token_cache", "forget"]

#: Reuse a token until this long before it expires.
_EXPIRY_MARGIN_SECONDS = 60.0
#: When the server gives no ``expires_in``.
_DEFAULT_LIFETIME_SECONDS = 3600.0
#: A token response is small; anything bigger is not one.
_MAX_TOKEN_RESPONSE_BYTES = 64 * 1024

_CacheKey = tuple[str, str, tuple[str, ...], str]
_CACHE: dict[_CacheKey, tuple[str, float]] = {}
_LOCK = threading.Lock()


def clear_token_cache() -> None:
    with _LOCK:
        _CACHE.clear()


class _TokenEndpointAuth(Auth):
    """The client id and secret, allowed to go to the token URL's host only."""

    __slots__ = ()

    def allows(self, host: str | None) -> bool:
        oauth = self.credential.oauth
        return bool(host) and oauth is not None and str(host).casefold() == oauth.token_host

    def with_credential(self, credential: Credential) -> Auth:
        return _TokenEndpointAuth(credential, placement=self.placement, name=self.name)


def _key(credential: Credential) -> _CacheKey:
    oauth = credential.oauth
    assert oauth is not None
    return (credential.secret_arn, credential.version_id, oauth.scopes, oauth.audience)


def forget(credential: Credential) -> None:
    """Drop the cached token for ``credential`` (the API rejected it)."""
    if credential.oauth is None:
        return
    with _LOCK:
        _CACHE.pop(_key(credential), None)


def access_token(
    http: ExternalHttp, credential: Credential, *, clock: Callable[[], float] | None = None
) -> str:
    """A current access token for ``credential``: cached, or exchanged now."""
    oauth = credential.oauth
    if oauth is None:
        raise NodeCredentialError(
            f"integration {credential.field!r} is not an OAuth 2.0 client-credentials integration"
        )
    now = (clock or time.monotonic)()
    key = _key(credential)
    with _LOCK:
        cached = _CACHE.get(key)
    if cached is not None and cached[1] > now:
        _register(cached[0], credential)
        return cached[0]

    token, lifetime = _exchange(http, credential)
    expires_at = now + max(lifetime - _EXPIRY_MARGIN_SECONDS, 0.0)
    if expires_at > now:
        with _LOCK:
            _CACHE[key] = (token, expires_at)
    return token


def _exchange(http: ExternalHttp, credential: Credential) -> tuple[str, float]:
    oauth = credential.oauth
    assert oauth is not None
    form: dict[str, str] = {"grant_type": "client_credentials"}
    if oauth.scopes:
        form["scope"] = " ".join(oauth.scopes)
    if oauth.audience:
        form["audience"] = oauth.audience
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    label = f"integration {credential.field!r}"

    basic = _TokenEndpointAuth(credential, placement="basic", name="Authorization", prefix="Basic ")
    response = http.request(
        "POST",
        oauth.token_url,
        auth=basic,
        headers=headers,
        body=urllib.parse.urlencode(form).encode("ascii"),
        accept="application/json",
        max_bytes=_MAX_TOKEN_RESPONSE_BYTES,
    )
    if response.status in (400, 401) and _error_code(response.body) == "invalid_client":
        # Some servers take the client id and secret only in the form body; the
        # ``post`` placement adds them at the send (``Auth.form``).
        response = http.request(
            "POST",
            oauth.token_url,
            auth=_TokenEndpointAuth(credential, placement="post", name=""),
            headers=headers,
            body=urllib.parse.urlencode(form).encode("ascii"),
            accept="application/json",
            max_bytes=_MAX_TOKEN_RESPONSE_BYTES,
        )
    if not response.ok:
        code = _error_code(response.body)
        detail = f" ({code})" if code else ""
        raise NodeCredentialError(
            f"{label}: the token endpoint on {response.host} refused the client credentials "
            f"with {response.status}{detail}; check the client id, secret, scopes and audience"
        )
    try:
        payload = json.loads(response.body)
    except ValueError:
        raise NodeCredentialError(
            f"{label}: the token endpoint on {response.host} did not return JSON"
        ) from None
    token = payload.get("access_token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise NodeCredentialError(
            f"{label}: the token endpoint on {response.host} returned no access_token"
        )
    token = token.strip()
    token_type = str(payload.get("token_type") or "bearer")
    if token_type.casefold() != "bearer":
        raise NodeCredentialError(
            f"{label}: the token endpoint issued a {token_type!r} token; only bearer is supported"
        )
    _register(token, credential)
    return token, _lifetime(payload.get("expires_in"))


def _register(token: str, credential: Credential) -> None:
    red = redaction.current()
    if red is not None:
        try:
            red.register(token, label=credential.field)
        except redaction.SecretTooShortError:
            raise NodeCredentialError(
                f"integration {credential.field!r}: the access token is too short to handle safely"
            ) from None


def _lifetime(raw: Any) -> float:
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return _DEFAULT_LIFETIME_SECONDS
    return seconds if seconds > 0 else _DEFAULT_LIFETIME_SECONDS


def _error_code(body: bytes) -> str:
    """The RFC 6749 ``error`` code from a token response, or ``""``."""
    try:
        payload = json.loads(body)
    except ValueError:
        return ""
    code = payload.get("error") if isinstance(payload, dict) else None
    return code if isinstance(code, str) and code.isascii() and len(code) <= 64 else ""
