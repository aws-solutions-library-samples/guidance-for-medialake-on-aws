"""Media access-session domain: mint a tenant-scoped CloudFront cookie set.

Pure logic for ``POST /v1/media/access-session``: given the tenant, the
CloudFront media domain, the signing key material, and an expiry, produce the
three ``CloudFront-*`` cookies (scoped to ``/media/*/tenant/{t}/*``) and the
``Set-Cookie`` header strings. No AWS calls — the handler injects the fetched
private key + the clock.

The cookie value alphabet is CloudFront's URL-safe base64 (``-_~``), all of
which are valid RFC-6265 cookie octets, so the cookies transport cleanly.

"""

from __future__ import annotations

from cryptography.hazmat.primitives.asymmetric import rsa
from domain import cloudfront_signer as sgn

#: Cookies are restricted to the media path on the (first-party) CloudFront domain.
DEFAULT_COOKIE_PATH = "/media"


def tenant_cookie_resource(media_domain: str, tenant_id: str) -> str:
    """The custom-policy ``Resource`` that scopes a session to one tenant's media."""
    return f"https://{media_domain}/media/*/tenant/{tenant_id}/*"


def mint_access_cookies(
    *,
    tenant_id: str,
    media_domain: str,
    key_pair_id: str,
    private_key_pem: rsa.RSAPrivateKey | str | bytes,
    expires_epoch: int,
) -> dict[str, str]:
    """Return the three ``CloudFront-*`` cookie name→value pairs for ``tenant_id``."""
    return sgn.signed_cookies(
        resource=tenant_cookie_resource(media_domain, tenant_id),
        expires_epoch=expires_epoch,
        key_pair_id=key_pair_id,
        private_key_pem=private_key_pem,
    )


def build_session_payload(
    *,
    tenant_id: str,
    media_domain: str,
    key_pair_id: str,
    private_key_pem: rsa.RSAPrivateKey | str | bytes,
    ttl_seconds: int,
    now_epoch: int,
) -> tuple[dict, list[str]]:
    """Assemble the access-session response: ``(json_body, set_cookie_headers)``.

    Pure (clock injected via ``now_epoch``) so the route stays thin glue.
    """
    expires = int(now_epoch) + int(ttl_seconds)
    cookies = mint_access_cookies(
        tenant_id=tenant_id,
        media_domain=media_domain,
        key_pair_id=key_pair_id,
        private_key_pem=private_key_pem,
        expires_epoch=expires,
    )
    headers = set_cookie_headers(cookies, max_age=ttl_seconds)
    return {"expiresAt": expires, "ttlSeconds": ttl_seconds}, headers


#: The cookies CloudFront reads for a signed-cookie grant (``signed_cookies`` sets them).
COOKIE_NAMES = ("CloudFront-Policy", "CloudFront-Signature", "CloudFront-Key-Pair-Id")


def clear_cookie_headers(*, path: str = DEFAULT_COOKIE_PATH) -> list[str]:
    """``Set-Cookie`` headers that expire the CloudFront cookie set (sign-out).

    Same name, path and attributes as the mint, so the browser replaces exactly those
    cookies; an empty value with ``Max-Age=0`` deletes them. The cookies are HttpOnly, so
    the SPA cannot remove them itself.
    """
    return set_cookie_headers(dict.fromkeys(COOKIE_NAMES, ""), max_age=0, path=path)


def set_cookie_headers(
    cookies: dict[str, str],
    *,
    max_age: int,
    path: str = DEFAULT_COOKIE_PATH,
    secure: bool = True,
    http_only: bool = True,
    same_site: str = "Lax",
) -> list[str]:
    """Build ``Set-Cookie`` header strings for the CloudFront cookie set.

    First-party (no ``Domain`` attribute — the cookie defaults to the request
    host, which is the single CloudFront domain that also serves ``/media/*``).
    """
    headers: list[str] = []
    for name, value in cookies.items():
        attrs = [f"{name}={value}", f"Path={path}", f"Max-Age={int(max_age)}"]
        if secure:
            attrs.append("Secure")
        if http_only:
            attrs.append("HttpOnly")
        if same_site:
            attrs.append(f"SameSite={same_site}")
        headers.append("; ".join(attrs))
    return headers
