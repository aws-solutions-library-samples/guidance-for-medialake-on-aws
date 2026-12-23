"""Media gate: CloudFront's signed-cookie check, done in a Lambda behind the private UI's ALB.

With ``network.private_deployment`` there is no CloudFront distribution, so nothing enforces the
``CloudFront-*`` cookies that ``POST /v1/media/access-session`` mints. The gate does what
CloudFront would: it verifies the cookie's RSA-SHA1 signature with the key pair's public
key, checks the policy has not expired, and checks the requested URL is matched by the
policy's ``Resource`` glob (one tenant's ``/media/*/tenant/{t}/*``). Only then does it read
the object from the bucket the matching CloudFront behavior would have used.

Pure logic: no AWS calls. The worker injects the public key, the clock and the S3 reads.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

COOKIE_POLICY = "CloudFront-Policy"
COOKIE_SIGNATURE = "CloudFront-Signature"
COOKIE_KEY_PAIR_ID = "CloudFront-Key-Pair-Id"

#: The ALB rejects a Lambda reply over 1 MB, base64 included (4/3 growth), so one
#: reply carries at most this many object bytes. Browsers read a 206 shorter than
#: the range they asked for and ask again for the rest.
MAX_CHUNK_BYTES = 700 * 1024

#: ``/media/<kind>/<key>``: the kinds and the bucket each one reads, as the
#: CloudFront behaviors map them (``constructs.edge.media_delivery``).
DERIVED_KINDS = ("proxy", "thumb", "tiles")
DISPLAY_KIND = "display"

_FROM_CF_B64 = str.maketrans({"-": "+", "_": "=", "~": "/"})
_PATH = re.compile(r"^/media/(?P<kind>[a-z]+)/(?P<key>.+)$")
_RANGE = re.compile(r"^bytes=(?P<start>\d*)-(?P<end>\d*)$")


class Denied(Exception):
    """The request may not read this object. The reason is for the log, not the caller."""


@dataclass(frozen=True)
class Target:
    """Which bucket (``derived`` or ``display``) and key a ``/media`` path reads."""

    bucket: str
    key: str


@dataclass(frozen=True)
class ByteRange:
    """An inclusive byte range of an object, and the object's size."""

    start: int
    end: int
    size: int

    @property
    def length(self) -> int:
        return self.end - self.start + 1

    def content_range(self) -> str:
        return f"bytes {self.start}-{self.end}/{self.size}"


def _cf_b64_decode(value: str) -> bytes:
    try:
        return base64.b64decode(value.translate(_FROM_CF_B64), validate=True)
    except (ValueError, TypeError) as exc:
        raise Denied("cookie is not CloudFront base64") from exc


def parse_cookies(header_values: list[str]) -> dict[str, str]:
    """The cookies of one request, from every ``Cookie`` header it carried."""
    jar: dict[str, str] = {}
    for header in header_values:
        for part in header.split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name:
                jar[name] = value
    return jar


def _glob_matches(pattern: str, value: str) -> bool:
    """CloudFront's policy wildcards: ``*`` is any run of characters, ``?`` is one."""
    regex = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(regex, value, flags=re.DOTALL) is not None


def verify(
    cookies: dict[str, str],
    *,
    url: str,
    key_pair_id: str,
    public_key: rsa.RSAPublicKey,
    now_epoch: int,
) -> None:
    """Raise :class:`Denied` unless the cookies grant ``url`` now. Returns nothing on success."""
    policy_b64 = cookies.get(COOKIE_POLICY)
    signature_b64 = cookies.get(COOKIE_SIGNATURE)
    if not policy_b64 or not signature_b64:
        raise Denied("no signed cookie")
    if cookies.get(COOKIE_KEY_PAIR_ID) != key_pair_id:
        raise Denied("unknown key pair")
    policy_bytes = _cf_b64_decode(policy_b64)
    try:
        public_key.verify(
            _cf_b64_decode(signature_b64),
            policy_bytes,
            padding.PKCS1v15(),
            hashes.SHA1(),  # nosec B303  # nosemgrep: insecure-hash-algorithm-sha1 -- RSA-SHA1 is CloudFront's signed-cookie protocol
        )
    except InvalidSignature as exc:
        raise Denied("bad signature") from exc
    try:
        statements = json.loads(policy_bytes)["Statement"]
    except (ValueError, KeyError, TypeError) as exc:
        raise Denied("policy is not JSON") from exc
    for statement in statements if isinstance(statements, list) else []:
        resource = statement.get("Resource")
        condition = statement.get("Condition") or {}
        expires = (condition.get("DateLessThan") or {}).get("AWS:EpochTime")
        starts = (condition.get("DateGreaterThan") or {}).get("AWS:EpochTime")
        if not isinstance(resource, str) or not isinstance(expires, int):
            continue
        if now_epoch >= expires or (isinstance(starts, int) and now_epoch <= starts):
            continue
        if _glob_matches(resource, url):
            return
    raise Denied("policy does not grant this URL now")


def target_for(path: str) -> Target:
    """The bucket and key a ``/media/<kind>/<key>`` path reads, or :class:`Denied`."""
    match = _PATH.match(path)
    if not match:
        raise Denied("not a media path")
    kind, key = match["kind"], match["key"]
    # A key never climbs out of its kind: no empty, dot or dot-dot segment.
    if any(segment in ("", ".", "..") for segment in key.split("/")):
        raise Denied("bad key")
    if kind in DERIVED_KINDS:
        return Target("derived", key)
    if kind == DISPLAY_KIND:
        return Target("display", key)
    raise Denied(f"unknown media kind {kind!r}")


def byte_range(range_header: str | None, size: int) -> ByteRange | None:
    """The bytes one reply sends: a ``Range`` request capped at :data:`MAX_CHUNK_BYTES`.

    ``None`` means send the whole object (no ``Range`` and it fits in one reply). A
    ``Range`` that cannot be met raises ``ValueError`` (the caller answers 416).
    """
    if size <= 0:
        return None
    if not range_header:
        if size <= MAX_CHUNK_BYTES:
            return None
        return ByteRange(0, MAX_CHUNK_BYTES - 1, size)
    match = _RANGE.match(range_header.strip())
    if not match or (not match["start"] and not match["end"]):
        raise ValueError("unsupported range")
    if match["start"]:
        start = int(match["start"])
        end = int(match["end"]) if match["end"] else size - 1
    else:  # suffix range: the last N bytes
        start = max(size - int(match["end"]), 0)
        end = size - 1
    end = min(end, size - 1)
    if start > end:
        raise ValueError("range not satisfiable")
    end = min(end, start + MAX_CHUNK_BYTES - 1)
    return ByteRange(start, end, size)
