"""Credential redaction for structured Lambda logs.

This is the BACKSTOP, not the primary control. The primary control is that API
handlers never hand raw requests to the logger: ``api_middleware`` no longer logs
the incoming event by default and instead writes one access record built from an
allowlist of fields (see ``shared_utilities.middleware``). Redaction exists for what
slips past that — an ad-hoc ``extra=``, an exception message that quotes a payload,
or an operator turning event logging on with ``POWERTOOLS_LOGGER_LOG_EVENT=true``
while debugging.

Two passes over every log record, applied in the formatter so nothing reaches
stdout (and therefore CloudWatch) unscrubbed:

* **By key name.** A string value under a key whose name ENDS in a credential word
  (``password``, ``token``, ``secret``, ``authorization``, ``cookie``, ``apiKey``,
  ``privateKey``, ...) is replaced. Matching the end of the normalized name keeps
  ``access_token`` / ``currentPassword`` / ``X-Api-Key`` masked while leaving
  ``token_count`` or ``authorization_decision`` readable. Only strings are masked: a
  number or boolean under such a key (``has_token: true``, ``input_tokens: 812``) is
  not a credential and is useful. A list of strings under such a key is masked too
  (``multiValueHeaders["Set-Cookie"]``).
* **By container key.** A key that holds signed URLs by definition (``get_urls``,
  ``signedUrl``, ``presignedUrls``, ...) is masked whole, whatever its value type:
  a TAMS ``get_urls`` list is a list of objects whose ``url`` is a bearer
  credential for the media object until it expires.
* **By value pattern.** Every string, at any depth and including the message, is
  scanned for credential shapes: JWTs, ``Bearer``/``ApiKey`` scheme values, AWS
  access key ids, ``"password": "..."`` inside a JSON string (a raw API Gateway
  ``body``), ``password=...`` in a query string, and presigned URLs. A URL whose
  query names a signing parameter (S3 SigV4 ``X-Amz-Signature`` /
  ``X-Amz-Credential`` / ``X-Amz-Security-Token``, SigV2 ``AWSAccessKeyId`` /
  ``Signature``, CloudFront ``Signature`` / ``Key-Pair-Id`` / ``Policy``, Azure
  ``sig``) keeps its scheme, host and path and loses the whole query
  (``https://bucket.s3.amazonaws.com/key?[REDACTED]``); the same parameters seen as
  bare ``name=value`` text (a signed-cookie header) are masked one by one.
  A URL with no signing parameter (``?timerange=...``) is left readable.

Applied to logs here (:func:`install_log_redaction`) and to X-Ray metadata by
``shared_utilities.trace_capture``, so both sinks share one deny-list.

Deny-lists are inherently incomplete, which is exactly why this is not the primary
control. Keep the patterns cheap: this runs on every log line.
"""

from __future__ import annotations

import re
from typing import Any

#: Replacement for a redacted value. Fixed width, so a log never reveals a length.
REDACTED = "[REDACTED]"

#: A key is sensitive when its normalized form (lower-case, separators removed)
#: ends with one of these.
_SENSITIVE_KEY_SUFFIXES: tuple[str, ...] = (
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "authorization",
    "cookie",
    "apikey",
    "privatekey",
    "secretkey",
    "accesskey",
    "credential",
    "credentials",
    "sessionid",
    "signature",
    "keypairid",
)

#: Exact normalized key names that are sensitive but do not end in a suffix above.
_SENSITIVE_KEY_NAMES: frozenset[str] = frozenset(
    {"cloudfrontpolicy", "cloudfrontsignature", "cloudfrontkeypairid"}
)

#: Keys whose value is a signed URL or a collection of them, masked whole whatever
#: the value type (normalized form).
_SIGNED_URL_CONTAINER_KEYS: frozenset[str] = frozenset(
    {
        "geturls",
        "signedurl",
        "signedurls",
        "presignedurl",
        "presignedurls",
    }
)

_KEY_NORMALIZE = re.compile(r"[^a-z0-9]")

#: Credential names that may appear as a JSON key or a query parameter INSIDE a
#: string value. Narrower than the key suffixes: a false positive here rewrites
#: free text, so it only lists names that are always credentials.
_EMBEDDED_NAMES = (
    r"[A-Za-z_\-]*(?:password|passwd|secret|token|api[_\-]?key|authorization|cookie|"
    r"private[_\-]?key|credentials?)"
)

#: Query parameters that make a URL a bearer credential (case-insensitive).
_SIGNING_PARAMS = (
    r"(?:x-amz-signature|x-amz-credential|x-amz-security-token|awsaccesskeyid|"
    r"signature|key-pair-id|policy|sig)"
)

#: An http(s) URL with a query. Group 1 is everything before ``?``; group 2 the
#: query. Stops at whitespace, quotes, angle brackets, a backslash (an escaped
#: quote in JSON text) and a fragment.
_URL_WITH_QUERY = re.compile(r"(\bhttps?://[^\s\"'<>\\?#]+)\?([^\s\"'<>\\#]*)", re.IGNORECASE)

_SIGNING_PARAM_IN_QUERY = re.compile(rf"(?:^|[&;]){_SIGNING_PARAMS}=", re.IGNORECASE)


def _mask_signed_query(match: re.Match[str]) -> str:
    if _SIGNING_PARAM_IN_QUERY.search(match.group(2)):
        return f"{match.group(1)}?{REDACTED}"
    return match.group(0)


_VALUE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Bare signing parameters outside a URL: a signed-cookie header
    # ("CloudFront-Signature=...; CloudFront-Key-Pair-Id=...") or a query string
    # logged without its host.
    (
        re.compile(rf"(\b{_SIGNING_PARAMS}=)[^&;\s\"'\\]+", re.IGNORECASE),
        rf"\1{REDACTED}",
    ),
    # "currentPassword": "hunter2"  (inside a JSON string such as event["body"])
    (
        re.compile(rf'("{_EMBEDDED_NAMES}"\s*:\s*)"(?:[^"\\]|\\.)*"', re.IGNORECASE),
        rf'\1"{REDACTED}"',
    ),
    # ?password=hunter2&next=...
    (
        re.compile(rf"(\b{_EMBEDDED_NAMES}=)[^&\s\"']+", re.IGNORECASE),
        rf"\1{REDACTED}",
    ),
    # Authorization scheme values: "Bearer eyJ...", "ApiKey ml_abc..."
    (
        re.compile(r"\b(Bearer|ApiKey|Basic)\s+[A-Za-z0-9._~+/=\-]{8,}", re.IGNORECASE),
        rf"\1 {REDACTED}",
    ),
    # Any JWT (three base64url segments, header starts with {"  -> eyJ)
    (
        re.compile(r"\beyJ[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]*"),
        REDACTED,
    ),
    # AWS access key ids (long-term AKIA, temporary ASIA)
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), REDACTED),
    # Hugging Face tokens
    (re.compile(r"hf_[A-Za-z0-9]{30,}"), REDACTED),
)

#: Nesting depth beyond which values are dropped rather than scanned — a guard
#: against pathological or self-referential structures, not a normal limit.
_MAX_DEPTH = 12


def _normalize_key(key: str) -> str:
    return _KEY_NORMALIZE.sub("", key.lower())


def is_sensitive_key(key: Any) -> bool:
    """Whether a mapping key names a credential (see module docstring)."""
    if not isinstance(key, str):
        return False
    normalized = _normalize_key(key)
    return bool(normalized) and (
        normalized.endswith(_SENSITIVE_KEY_SUFFIXES) or normalized in _SENSITIVE_KEY_NAMES
    )


def is_signed_url_container_key(key: Any) -> bool:
    """Whether a mapping key holds signed URLs by definition (``get_urls``)."""
    return isinstance(key, str) and _normalize_key(key) in _SIGNED_URL_CONTAINER_KEYS


def _is_string_list(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value)


def redact_text(value: str) -> str:
    """Mask credential-shaped substrings in free text."""
    # Presigned URLs first: the whole query goes, so the per-parameter pattern
    # below only has bare (host-less) parameters left to find.
    value = _URL_WITH_QUERY.sub(_mask_signed_query, value)
    for pattern, replacement in _VALUE_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


def redact(value: Any, _depth: int = 0) -> Any:
    """Return a copy of ``value`` with credentials masked. Never mutates the input."""
    if _depth > _MAX_DEPTH:
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            masked_type = isinstance(item, str) or (_is_string_list(item) and bool(item))
            if is_signed_url_container_key(key) or (masked_type and is_sensitive_key(key)):
                out[key] = REDACTED
            else:
                out[key] = redact(item, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(item, _depth + 1) for item in value]
    return value


def install_log_redaction(logger: Any) -> None:
    """Make ``logger``'s formatter redact every record before it is serialized.

    Wraps the registered Powertools formatter's ``serialize`` in place rather than
    swapping the formatter, so the service name, appended keys, key order and any
    custom formatter the function configured are all kept. Child loggers
    (``Logger(child=True)``) write through the parent's handler, so they are
    covered too. Idempotent: installing twice does not double-wrap.

    Anything that is not a Powertools logger (a test double, a stdlib logger) is
    left untouched.
    """
    formatter = getattr(logger, "registered_formatter", None)
    serialize = getattr(formatter, "serialize", None)
    if serialize is None or not callable(serialize):
        return
    if getattr(serialize, "_ml_redacting", False):
        return

    def redacting_serialize(log: dict[str, Any]) -> str:
        return serialize(log=redact(log))

    redacting_serialize._ml_redacting = True  # type: ignore[attr-defined]
    try:
        formatter.serialize = redacting_serialize  # type: ignore[union-attr]
    except (AttributeError, TypeError):  # pragma: no cover - read-only formatter
        return
