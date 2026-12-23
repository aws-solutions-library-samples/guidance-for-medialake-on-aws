"""Media gate Lambda: the ``/media/*`` target of the private UI's load balancer.

``network.private_deployment`` serves the app from an internal ALB, with no CloudFront. This
function stands where CloudFront's signed ``/media/*`` behaviors stand in public mode:
it checks the ``CloudFront-*`` cookies (``domain.media_gate``), then returns the object
from the Derived or Display bucket, in chunks the ALB can carry.

Reads only. The public key is fetched from CloudFront by the cookie's key-pair id (the
key the signer's private key belongs to), so the function never holds the private key.

Environment:
    SITE_DOMAIN: the private site's host name, the domain the cookies were minted for.
    KEY_PAIR_ID_SSM_PARAM: SSM parameter holding the CloudFront public-key id.
    DERIVED_BUCKET / DISPLAY_BUCKET: the bucket names.
"""

from __future__ import annotations

import base64
import os
import time
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from domain import media_gate as gate

logger = Logger(service="media-gate")

#: How long a warm container trusts the key it loaded before asking again.
_KEY_TTL_SECONDS = 300

_clients: dict[str, Any] = {}
_key_cache: dict[str, Any] = {"loaded_at": 0.0, "key_pair_id": None, "public_key": None}


def _client(name: str) -> Any:
    if name not in _clients:
        _clients[name] = boto3.client(name)
    return _clients[name]


def _signing_key() -> tuple[str, rsa.RSAPublicKey]:
    """The CloudFront key-pair id and its public key, cached for a few minutes."""
    now = time.time()
    if _key_cache["public_key"] is not None and now - _key_cache["loaded_at"] < _KEY_TTL_SECONDS:
        return _key_cache["key_pair_id"], _key_cache["public_key"]
    param = os.environ["KEY_PAIR_ID_SSM_PARAM"]
    key_pair_id = _client("ssm").get_parameter(Name=param)["Parameter"]["Value"].strip()
    encoded = _client("cloudfront").get_public_key(Id=key_pair_id)["PublicKey"]["PublicKeyConfig"][
        "EncodedKey"
    ]
    public_key = serialization.load_pem_public_key(encoded.encode("ascii"))
    if not isinstance(public_key, rsa.RSAPublicKey):
        msg = "CloudFront media key is not RSA"
        raise TypeError(msg)
    _key_cache.update(loaded_at=now, key_pair_id=key_pair_id, public_key=public_key)
    return key_pair_id, public_key


def _reply(
    status: int, *, body: bytes = b"", headers: dict[str, str] | None = None
) -> dict[str, Any]:
    base = {"Cache-Control": "private, no-store"} if status >= 400 else {}
    merged = {**base, **(headers or {})}
    return {
        "statusCode": status,
        "statusDescription": f"{status} {_REASONS.get(status, '')}".strip(),
        "isBase64Encoded": True,
        "headers": merged,
        # The target group has multi-value headers on (so every Cookie header arrives).
        # The load balancer then reads the reply's headers from multiValueHeaders ONLY:
        # found live, a 206 reached the browser without its Content-Range and the
        # video player refused it.
        "multiValueHeaders": {name: [value] for name, value in merged.items()},
        "body": base64.b64encode(body).decode("ascii"),
    }


_REASONS = {
    200: "OK",
    206: "Partial Content",
    304: "Not Modified",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    416: "Range Not Satisfiable",
    500: "Internal Server Error",
}


def _header(event: dict[str, Any], name: str) -> str | None:
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    value = headers.get(name.lower())
    if value is None:
        multi = {k.lower(): v for k, v in (event.get("multiValueHeaders") or {}).items()}
        values = multi.get(name.lower()) or []
        value = values[0] if values else None
    return value


def _cookie_headers(event: dict[str, Any]) -> list[str]:
    multi = {k.lower(): v for k, v in (event.get("multiValueHeaders") or {}).items()}
    if multi.get("cookie"):
        return list(multi["cookie"])
    single = _header(event, "cookie")
    return [single] if single else []


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:  # noqa: ARG001
    method = (event.get("httpMethod") or "GET").upper()
    if method not in ("GET", "HEAD"):
        return _reply(405, headers={"Allow": "GET, HEAD"})
    path = event.get("path") or ""
    site = os.environ["SITE_DOMAIN"]
    # The cookie's Resource names the site, so the URL checked is the site's, whatever
    # port or host the request came in on; the ALB rule already pinned the host.
    url = f"https://{site}{path}"
    try:
        target = gate.target_for(path)
        key_pair_id, public_key = _signing_key()
        gate.verify(
            gate.parse_cookies(_cookie_headers(event)),
            url=url,
            key_pair_id=key_pair_id,
            public_key=public_key,
            now_epoch=int(time.time()),
        )
    except gate.Denied as exc:
        logger.info("media request denied", extra={"path": path, "reason": str(exc)})
        return _reply(403)

    bucket = (
        os.environ["DERIVED_BUCKET"] if target.bucket == "derived" else os.environ["DISPLAY_BUCKET"]
    )
    s3 = _client("s3")
    try:
        head = s3.head_object(Bucket=bucket, Key=target.key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        # Without s3:ListBucket (on purpose) S3 answers a missing key with 403, not 404.
        # Either way the caller learns only that there is nothing to show.
        if code in ("404", "NoSuchKey", "NotFound", "403", "AccessDenied", "Forbidden"):
            return _reply(404)
        logger.exception("head_object failed", extra={"path": path})
        return _reply(500)

    size = int(head["ContentLength"])
    etag = head.get("ETag", "")
    common = {
        "Content-Type": head.get("ContentType") or "application/octet-stream",
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=3600",
        # The browser's cache must key a media answer to the caller. The gate admits
        # by the signed cookie; Authorization is named too, as every private answer
        # in the platform does (tests/guardrails/test_private_cache_varies_on_authorization).
        "Vary": "Cookie, Authorization",
        "ETag": etag,
    }
    if etag and _header(event, "if-none-match") == etag:
        return _reply(304, headers=common)
    try:
        chunk = gate.byte_range(_header(event, "range"), size)
    except ValueError:
        return _reply(416, headers={"Content-Range": f"bytes */{size}"})

    if method == "HEAD":
        return _reply(200, headers={**common, "Content-Length": str(size)})
    if chunk is None:
        body = s3.get_object(Bucket=bucket, Key=target.key)["Body"].read() if size else b""
        return _reply(200, body=body, headers=common)
    body = s3.get_object(Bucket=bucket, Key=target.key, Range=f"bytes={chunk.start}-{chunk.end}")[
        "Body"
    ].read()
    return _reply(206, body=body, headers={**common, "Content-Range": chunk.content_range()})
