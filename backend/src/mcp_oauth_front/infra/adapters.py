"""AWS adapters for the OAuth front: KMS, Cognito's OAuth endpoints, CIMD fetching."""

from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

try:  # package import (tests) vs Lambda-flat (the package root is the function root)
    from mcp_oauth_front.domain.cimd import MAX_CIMD_BYTES, ClientMetadata, validate_cimd
except ImportError:  # pragma: no cover - Lambda runtime
    from domain.cimd import MAX_CIMD_BYTES, ClientMetadata, validate_cimd


class KmsSigner:
    """HMAC via a KMS ``HMAC_256`` key: the front never holds key material."""

    def __init__(self, kms: Any, key_id: str) -> None:
        self._kms, self._key = kms, key_id

    def mac(self, data: bytes) -> bytes:
        return self._kms.generate_mac(KeyId=self._key, Message=data, MacAlgorithm="HMAC_SHA_256")[
            "Mac"
        ]

    def verify(self, data: bytes, mac: bytes) -> bool:
        try:
            return bool(
                self._kms.verify_mac(
                    KeyId=self._key, Message=data, Mac=mac, MacAlgorithm="HMAC_SHA_256"
                )["MacValid"]
            )
        except self._kms.exceptions.KMSInvalidMacException:
            return False
        except Exception:
            return False


class KmsSealer:
    """Authenticated encryption via a KMS symmetric key, bound by encryption context."""

    def __init__(self, kms: Any, key_id: str) -> None:
        self._kms, self._key = kms, key_id

    def seal(self, data: bytes, context: str) -> bytes:
        return self._kms.encrypt(
            KeyId=self._key, Plaintext=data, EncryptionContext={"purpose": context}
        )["CiphertextBlob"]

    def unseal(self, blob: bytes, context: str) -> bytes | None:
        try:
            return self._kms.decrypt(
                KeyId=self._key, CiphertextBlob=blob, EncryptionContext={"purpose": context}
            )["Plaintext"]
        except Exception:
            return None


class CognitoOAuth:
    """Cognito's public OAuth endpoints. No admin API, no secret."""

    def __init__(self, domain: str, timeout_s: float = 8.0) -> None:
        self._base = f"https://{domain}"
        self._timeout = timeout_s

    def exchange(self, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"{self._base}/oauth2/token",
            data=urllib.parse.urlencode(form).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as r:  # noqa: S310 - fixed https host
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}
        except (urllib.error.URLError, TimeoutError):
            return 503, {"error": "upstream_unavailable"}

    def revoke(self, token: str, cognito_client_id: str) -> None:
        req = urllib.request.Request(
            f"{self._base}/oauth2/revoke",
            data=urllib.parse.urlencode({"token": token, "client_id": cognito_client_id}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with contextlib.suppress(Exception):  # RFC 7009: the client gets 200 regardless
            urllib.request.urlopen(req, timeout=self._timeout).close()  # noqa: S310


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any):  # type: ignore[override]
        return None


class CimdFetcher:
    """Fetches an allowlisted CIMD over HTTPS, with a pinned copy as the fallback.

    The caller has already checked the URL is on an enabled family's allowlist. This still
    refuses non-public addresses (defence in depth), follows no redirects, caps the size,
    and caches in memory. ``pinned`` maps URL -> raw document bytes shipped with the code,
    used when the live fetch fails (claude.ai's CDN has challenged some cloud egress IPs).
    """

    def __init__(
        self, pinned: dict[str, bytes], ttl_s: int = 3600, timeout_s: float = 5.0, on_fallback=None
    ):
        self._pinned, self._ttl, self._timeout, self._on_fallback = (
            pinned,
            ttl_s,
            timeout_s,
            on_fallback,
        )
        self._cache: dict[str, tuple[float, ClientMetadata]] = {}
        self._opener = urllib.request.build_opener(_NoRedirects)

    def fetch(self, url: str) -> ClientMetadata:
        hit = self._cache.get(url)
        if hit and hit[0] > time.time():
            return hit[1]
        doc: ClientMetadata | None = None
        try:
            doc = validate_cimd(url, self._get(url))
        except Exception as e:
            if url in self._pinned:
                if self._on_fallback:
                    self._on_fallback(url, str(e))
                doc = validate_cimd(url, self._pinned[url])
            else:
                raise
        self._cache[url] = (time.time() + self._ttl, doc)
        return doc

    def _get(self, url: str) -> bytes:
        u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or not u.hostname:
            raise ValueError("cimd url must be https")
        for info in socket.getaddrinfo(u.hostname, 443, proto=socket.IPPROTO_TCP):
            ip = ipaddress.ip_address(info[4][0])
            if not ip.is_global:
                raise ValueError("cimd host resolves to a non-public address")
        req = urllib.request.Request(
            url, headers={"Accept": "application/json", "User-Agent": "medialake-oauth-front/1.0"}
        )
        with self._opener.open(req, timeout=self._timeout) as r:  # noqa: S310 - allowlisted https
            if r.status != 200:
                raise ValueError(f"cimd fetch {r.status}")
            ctype = r.headers.get("Content-Type", "")
            if "json" not in ctype:
                raise ValueError("cimd not json")
            return r.read(MAX_CIMD_BYTES + 1)


def load_pinned(directory: str) -> dict[str, bytes]:
    """``<dir>/<name>.json`` files, each a CIMD document; keyed by their ``client_id``."""
    out: dict[str, bytes] = {}
    if not os.path.isdir(directory):
        return out
    for name in os.listdir(directory):
        if name.endswith(".json"):
            with open(os.path.join(directory, name), "rb") as f:
                raw = f.read()
            try:
                out[json.loads(raw)["client_id"]] = raw
            except (ValueError, KeyError, TypeError):
                continue
    return out
