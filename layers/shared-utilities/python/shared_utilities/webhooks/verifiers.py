"""Webhook verifiers — the pluggable checks an endpoint's auth policy is made of.

An endpoint carries an **auth policy**: a mode (``all`` / ``any``) and a list of
verifier configurations. Each verifier is a pure check over the inbound request, its
own validated config and the endpoint's secret material. Nothing here performs I/O
except the fal verifier's JWKS lookup, which goes through an injected
:class:`~shared_utilities.webhooks.jwks.JwksCache`.

Adding a verifier
-----------------
Implement :class:`Verifier`, give it a pydantic config model, and register it in
:data:`REGISTRY`. A **preset** (``jira``, ``github``, ``box``) is not a new verifier: it is a
fixed ``hmac`` configuration, expanded by :func:`expand_preset` before validation so the
stored policy names the preset and the evaluated policy is plain ``hmac``.

Tenant-supplied code is never executed here.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, ClassVar, Literal, Protocol

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
)

from shared_utilities.webhooks.jwks import JwksCache, JwksError
from shared_utilities.webhooks.signing import (
    DEFAULT_TOLERANCE_SECONDS,
    Encoding,
    SignatureError,
    check_timestamp,
    constant_time_equals,
    encode_digest,
    hmac_sha256,
    verify_standard_webhook,
)

__all__ = [
    "PRESETS",
    "REGISTRY",
    "AuthMode",
    "AuthPolicy",
    "InboundRequest",
    "PolicyResult",
    "SecretMaterial",
    "SecretResolver",
    "Verifier",
    "VerifierConfigError",
    "VerifierSpec",
    "VerifyResult",
    "evaluate_policy",
    "expand_preset",
    "validate_verifier",
]

FAL_JWKS_URL = "https://rest.fal.ai/.well-known/jwks.json"


# ---------------------------------------------------------------------------
# Request, secrets, results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InboundRequest:
    """What a verifier may look at. Header names are matched case-insensitively."""

    headers: Mapping[str, str]
    body: bytes
    source_ip: str
    now: int
    endpoint_id: str = ""
    _lower: dict[str, str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "_lower", {str(k).lower(): str(v) for k, v in (self.headers or {}).items()}
        )

    def header(self, name: str) -> str | None:
        return self._lower.get(name.lower())


@dataclass(frozen=True)
class SecretMaterial:
    """One secret reference's values: current, plus previous during a rotation window."""

    current: str
    previous: str | None = None
    previous_valid_until: int | None = None

    def candidates(self, now: int) -> list[str]:
        values = [self.current] if self.current else []
        if self.previous and self.previous_valid_until and now < self.previous_valid_until:
            values.append(self.previous)
        return values


#: Resolves a verifier's ``secret_ref`` to its material. Raises ``KeyError`` if absent.
SecretResolver = Callable[[str], SecretMaterial]


@dataclass(frozen=True)
class VerifyResult:
    """Outcome of one verifier. ``code`` is a stable reason, safe for logs and metrics."""

    ok: bool
    verifier: str
    code: str = "ok"
    #: A sender-assigned delivery id the signature covers — usable for dedupe.
    delivery_id: str | None = None
    #: Who the sender claims to be, when the scheme carries it (fal user id).
    principal: str | None = None


class VerifierConfigError(ValueError):
    """A verifier configuration is invalid or not permitted."""


class Verifier(Protocol):
    type: ClassVar[str]
    config_model: ClassVar[type[BaseModel]]
    #: True when the verifier proves possession of a secret or key. A tenant with
    #: ``require_signature`` must have at least one such verifier on every endpoint.
    proves_origin: ClassVar[bool]

    def verify(
        self, request: InboundRequest, config: BaseModel, secrets: SecretResolver
    ) -> VerifyResult: ...


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


def _fail(verifier: str, code: str) -> VerifyResult:
    return VerifyResult(ok=False, verifier=verifier, code=code)


def _secrets(secrets: SecretResolver, ref: str, now: int) -> list[str] | None:
    try:
        values = secrets(ref).candidates(now)
    except KeyError:
        return None
    return values or None


# ---------------------------------------------------------------------------
# hmac — generic
# ---------------------------------------------------------------------------


class HmacConfig(_Config):
    secret_ref: str = Field(min_length=1, alias="secretRef")
    header: str = Field(min_length=1, max_length=128)
    prefix: str = Field(default="", max_length=32)
    encoding: Encoding = Encoding.HEX
    #: ``{body}`` and optionally ``{timestamp}``; e.g. ``"{timestamp}.{body}"``.
    signed_payload: str = Field(default="{body}", alias="signedPayload", max_length=64)
    timestamp_header: str | None = Field(default=None, alias="timestampHeader", max_length=128)
    #: How ``timestamp_header`` is written: integer epoch seconds, or an RFC 3339 date-time.
    timestamp_format: Literal["epoch", "rfc3339"] = Field(default="epoch", alias="timestampFormat")
    tolerance_seconds: int = Field(
        default=DEFAULT_TOLERANCE_SECONDS, alias="toleranceSeconds", ge=30, le=3600
    )

    @field_validator("signed_payload")
    @classmethod
    def _template(cls, value: str) -> str:
        if "{body}" not in value:
            raise ValueError("signedPayload must include {body}")
        leftover = value.replace("{body}", "").replace("{timestamp}", "")
        if "{" in leftover or "}" in leftover:
            raise ValueError("signedPayload supports only {body} and {timestamp}")
        return value


class HmacVerifier:
    type = "hmac"
    config_model = HmacConfig
    proves_origin = True

    def verify(
        self, request: InboundRequest, config: BaseModel, secrets: SecretResolver
    ) -> VerifyResult:
        assert isinstance(config, HmacConfig)
        presented = request.header(config.header)
        if not presented:
            return _fail(self.type, "signature_missing")
        if config.prefix:
            if not presented.lower().startswith(config.prefix.lower()):
                return _fail(self.type, "signature_malformed")
            presented = presented[len(config.prefix) :]
        presented = presented.strip()

        timestamp = ""
        if "{timestamp}" in config.signed_payload:
            if not config.timestamp_header:
                return _fail(self.type, "config_invalid")
            timestamp = request.header(config.timestamp_header) or ""
        if config.timestamp_header:
            try:
                check_timestamp(
                    timestamp or request.header(config.timestamp_header) or "",
                    now=request.now,
                    tolerance_seconds=config.tolerance_seconds,
                    rfc3339=config.timestamp_format == "rfc3339",
                )
            except SignatureError as exc:
                return _fail(self.type, exc.code)

        head, _, tail = config.signed_payload.partition("{body}")
        message = (
            head.replace("{timestamp}", timestamp).encode()
            + request.body
            + tail.replace("{timestamp}", timestamp).encode()
        )
        candidates = _secrets(secrets, config.secret_ref, request.now)
        if candidates is None:
            return _fail(self.type, "secret_unavailable")
        for secret in candidates:
            expected = encode_digest(hmac_sha256(secret, message), config.encoding)
            # Hex is case-insensitive on the wire; base64 is not.
            if config.encoding is Encoding.HEX:
                matched = constant_time_equals(expected, presented.lower())
            else:
                matched = constant_time_equals(expected, presented)
            if matched:
                return VerifyResult(ok=True, verifier=self.type)
        return _fail(self.type, "signature_mismatch")


# ---------------------------------------------------------------------------
# standard_webhooks
# ---------------------------------------------------------------------------


class StandardWebhooksConfig(_Config):
    secret_ref: str = Field(min_length=1, alias="secretRef")
    tolerance_seconds: int = Field(
        default=DEFAULT_TOLERANCE_SECONDS, alias="toleranceSeconds", ge=30, le=3600
    )


class StandardWebhooksVerifier:
    type = "standard_webhooks"
    config_model = StandardWebhooksConfig
    proves_origin = True

    def verify(
        self, request: InboundRequest, config: BaseModel, secrets: SecretResolver
    ) -> VerifyResult:
        assert isinstance(config, StandardWebhooksConfig)
        candidates = _secrets(secrets, config.secret_ref, request.now)
        if candidates is None:
            return _fail(self.type, "secret_unavailable")
        msg_id = request.header("webhook-id") or ""
        try:
            verify_standard_webhook(
                candidates,
                msg_id=msg_id,
                timestamp=request.header("webhook-timestamp") or "",
                signature_header=request.header("webhook-signature") or "",
                body=request.body,
                now=request.now,
                tolerance_seconds=config.tolerance_seconds,
            )
        except SignatureError as exc:
            return _fail(self.type, exc.code)
        return VerifyResult(ok=True, verifier=self.type, delivery_id=msg_id)


# ---------------------------------------------------------------------------
# bearer
# ---------------------------------------------------------------------------


class BearerConfig(_Config):
    secret_ref: str = Field(min_length=1, alias="secretRef")
    header: str = Field(default="Authorization", min_length=1, max_length=128)
    #: Scheme stripped before comparison; empty for a bare-token header like X-Api-Key.
    scheme: str = Field(default="Bearer", max_length=32)


class BearerVerifier:
    type = "bearer"
    config_model = BearerConfig
    proves_origin = True

    def verify(
        self, request: InboundRequest, config: BaseModel, secrets: SecretResolver
    ) -> VerifyResult:
        assert isinstance(config, BearerConfig)
        presented = request.header(config.header)
        if not presented:
            return _fail(self.type, "credential_missing")
        if config.scheme:
            scheme, _, token = presented.partition(" ")
            if scheme.lower() != config.scheme.lower() or not token:
                return _fail(self.type, "credential_malformed")
            presented = token
        presented = presented.strip()
        candidates = _secrets(secrets, config.secret_ref, request.now)
        if candidates is None:
            return _fail(self.type, "secret_unavailable")
        # Compare digests so the comparison is constant-time regardless of length.
        presented_digest = hashlib.sha256(presented.encode()).digest()
        for secret in candidates:
            if constant_time_equals(hashlib.sha256(secret.encode()).digest(), presented_digest):
                return VerifyResult(ok=True, verifier=self.type)
        return _fail(self.type, "credential_mismatch")


# ---------------------------------------------------------------------------
# ip_allowlist
# ---------------------------------------------------------------------------


class IpAllowlistConfig(_Config):
    cidrs: list[str] = Field(min_length=1, max_length=64)

    @field_validator("cidrs")
    @classmethod
    def _parse(cls, value: list[str]) -> list[str]:
        for cidr in value:
            ipaddress.ip_network(cidr, strict=False)
        return value


class IpAllowlistVerifier:
    type = "ip_allowlist"
    config_model = IpAllowlistConfig
    proves_origin = False

    def verify(
        self, request: InboundRequest, config: BaseModel, secrets: SecretResolver
    ) -> VerifyResult:
        assert isinstance(config, IpAllowlistConfig)
        try:
            address = ipaddress.ip_address(request.source_ip)
        except ValueError:
            return _fail(self.type, "source_ip_invalid")
        for cidr in config.cidrs:
            if address in ipaddress.ip_network(cidr, strict=False):
                return VerifyResult(ok=True, verifier=self.type)
        return _fail(self.type, "source_ip_denied")


# ---------------------------------------------------------------------------
# url_secret — the endpoint id is the only secret
# ---------------------------------------------------------------------------


class UrlSecretConfig(_Config):
    #: Explicit acknowledgement stored on the policy, set by the UI's warning dialog.
    acknowledged: Literal[True]


class UrlSecretVerifier:
    """Accepts any request that reached the endpoint.

    Permitted only when the platform allows it AND the tenant opts in — enforced at
    policy validation, not here. For senders that can neither sign nor set a header.
    """

    type = "url_secret"
    config_model = UrlSecretConfig
    proves_origin = False

    def verify(
        self, request: InboundRequest, config: BaseModel, secrets: SecretResolver
    ) -> VerifyResult:
        return VerifyResult(ok=True, verifier=self.type)


# ---------------------------------------------------------------------------
# twelvelabs — TL-Signature: t=<unix>,v1=<hex HMAC-SHA256("{t}.{body}")>
# ---------------------------------------------------------------------------


class TwelveLabsConfig(_Config):
    secret_ref: str = Field(min_length=1, alias="secretRef")
    tolerance_seconds: int = Field(
        default=DEFAULT_TOLERANCE_SECONDS, alias="toleranceSeconds", ge=30, le=3600
    )


class TwelveLabsVerifier:
    """TwelveLabs webhook signature (docs.twelvelabs.io, v1.3, verified 2026-09-30).

    The header is regenerated on every retry, so the dedupe key is the body's ``id``
    (``whe_…``), returned as ``delivery_id`` once the signature verifies.
    """

    type = "twelvelabs"
    config_model = TwelveLabsConfig
    proves_origin = True

    def verify(
        self, request: InboundRequest, config: BaseModel, secrets: SecretResolver
    ) -> VerifyResult:
        assert isinstance(config, TwelveLabsConfig)
        header = request.header("TL-Signature")
        if not header:
            return _fail(self.type, "signature_missing")
        parts: dict[str, list[str]] = {}
        for item in header.split(","):
            key, _, value = item.strip().partition("=")
            if key and value:
                parts.setdefault(key, []).append(value)
        timestamp = (parts.get("t") or [""])[0]
        signatures = parts.get("v1") or []
        if not timestamp or not signatures:
            return _fail(self.type, "signature_malformed")
        try:
            check_timestamp(timestamp, now=request.now, tolerance_seconds=config.tolerance_seconds)
        except SignatureError as exc:
            return _fail(self.type, exc.code)
        candidates = _secrets(secrets, config.secret_ref, request.now)
        if candidates is None:
            return _fail(self.type, "secret_unavailable")
        message = f"{timestamp}.".encode() + request.body
        for secret in candidates:
            expected = hmac_sha256(secret, message).hex()
            if any(constant_time_equals(expected, sig.lower()) for sig in signatures):
                return VerifyResult(
                    ok=True, verifier=self.type, delivery_id=_twelvelabs_notification_id(request)
                )
        return _fail(self.type, "signature_mismatch")


def _twelvelabs_notification_id(request: InboundRequest) -> str | None:
    """The body's ``id`` (``whe_…``) — stable across retries, unlike the signature.

    Read only after the signature verified, so the id is covered by it.
    """
    try:
        notification_id = json.loads(request.body).get("id")
    except (ValueError, AttributeError, UnicodeDecodeError):
        return None
    return notification_id if isinstance(notification_id, str) and notification_id else None


# ---------------------------------------------------------------------------
# fal — ED25519 over request-id, user-id, timestamp, sha256(body) (verified 2026-09-30)
# ---------------------------------------------------------------------------


class FalConfig(_Config):
    #: The fal account the tenant's integration belongs to. When set, a delivery
    #: signed for any other fal account is refused even though fal signed it.
    expected_user_id: str | None = Field(default=None, alias="expectedUserId", max_length=256)
    jwks_url: str = Field(default=FAL_JWKS_URL, alias="jwksUrl", pattern=r"^https://")
    tolerance_seconds: int = Field(
        default=DEFAULT_TOLERANCE_SECONDS, alias="toleranceSeconds", ge=30, le=3600
    )


class FalVerifier:
    type = "fal"
    config_model = FalConfig
    proves_origin = True

    def __init__(self, jwks: JwksCache | None = None) -> None:
        self._jwks = jwks or JwksCache()

    def verify(
        self, request: InboundRequest, config: BaseModel, secrets: SecretResolver
    ) -> VerifyResult:
        assert isinstance(config, FalConfig)
        request_id = request.header("X-Fal-Webhook-Request-Id")
        user_id = request.header("X-Fal-Webhook-User-Id")
        timestamp = request.header("X-Fal-Webhook-Timestamp")
        signature_hex = request.header("X-Fal-Webhook-Signature")
        if not (request_id and user_id and timestamp and signature_hex):
            return _fail(self.type, "signature_missing")
        try:
            check_timestamp(timestamp, now=request.now, tolerance_seconds=config.tolerance_seconds)
        except SignatureError as exc:
            return _fail(self.type, exc.code)
        if config.expected_user_id and not constant_time_equals(user_id, config.expected_user_id):
            return _fail(self.type, "principal_mismatch")
        try:
            signature = bytes.fromhex(signature_hex)
        except ValueError:
            return _fail(self.type, "signature_malformed")

        message = "\n".join(
            [request_id, user_id, timestamp, hashlib.sha256(request.body).hexdigest()]
        ).encode("utf-8")

        try:
            keys = self._jwks.keys(config.jwks_url)
        except JwksError:
            return _fail(self.type, "keys_unavailable")
        if _ed25519_verify_any(keys, message, signature):
            return VerifyResult(
                ok=True, verifier=self.type, delivery_id=request_id, principal=user_id
            )
        # One forced refresh: fal may have rotated to a key we have not cached yet.
        try:
            keys = self._jwks.keys(config.jwks_url, force_refresh=True)
        except JwksError:
            return _fail(self.type, "signature_mismatch")
        if _ed25519_verify_any(keys, message, signature):
            return VerifyResult(
                ok=True, verifier=self.type, delivery_id=request_id, principal=user_id
            )
        return _fail(self.type, "signature_mismatch")


def _b64url_decode(value: str) -> bytes:
    import base64

    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _ed25519_verify_any(keys: list[dict[str, Any]], message: bytes, signature: bytes) -> bool:
    # Imported lazily: ``cryptography`` ships in the webhooks domain layer, not in
    # shared-utilities, so only the verifier that needs it pays for it.
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PublicKey,
    )

    for key in keys:
        x = key.get("x")
        if not isinstance(x, str) or key.get("crv", "Ed25519") != "Ed25519":
            continue
        try:
            Ed25519PublicKey.from_public_bytes(_b64url_decode(x)).verify(signature, message)
            return True
        except (InvalidSignature, ValueError):
            continue
    return False


# ---------------------------------------------------------------------------
# jwt — a signed token in a header, verified against the issuer's JWKS
# ---------------------------------------------------------------------------

_JWT_ALGORITHMS = ("RS256", "ES256", "EdDSA")
_JWT_MAX_REQUIRED_CLAIMS = 8


class JwtConfig(_Config):
    issuer: str = Field(min_length=1, max_length=512)
    audience: str = Field(min_length=1, max_length=512)
    jwks_url: str = Field(alias="jwksUrl", pattern=r"^https://", max_length=2048)
    algorithms: list[Literal["RS256", "ES256", "EdDSA"]] = Field(
        default_factory=lambda: list(_JWT_ALGORITHMS), min_length=1
    )
    header: str = Field(default="Authorization", min_length=1, max_length=128)
    scheme: str = Field(default="Bearer", max_length=32)
    leeway_seconds: int = Field(default=60, alias="leewaySeconds", ge=0, le=300)
    #: Refuse tokens whose ``exp - iat`` exceeds this — a long-lived token in a webhook
    #: sender's config is a standing credential, not a per-request proof.
    max_lifetime_seconds: int = Field(default=3600, alias="maxLifetimeSeconds", ge=60, le=86400)
    #: Claims the token must carry with exactly this value (same JSON type: ``true`` is not
    #: ``"true"`` and not ``1``). Google's push token needs ``email`` and ``email_verified``
    #: checked, as its page says. At most :data:`_JWT_MAX_REQUIRED_CLAIMS` entries.
    required_claims: dict[str, StrictBool | StrictInt | StrictStr] = Field(
        default_factory=dict, alias="requiredClaims", max_length=_JWT_MAX_REQUIRED_CLAIMS
    )

    @field_validator("required_claims")
    @classmethod
    def _claim_names(cls, value: dict[str, bool | int | str]) -> dict[str, bool | int | str]:
        for name in value:
            if not name or len(name) > 64:
                raise ValueError("a required claim name is 1 to 64 characters")
        return value


class JwtVerifier:
    """Compact JWS with RS256, ES256 or EdDSA. ``alg: none`` and HMAC are never accepted.

    HMAC algorithms are excluded on purpose: with a JWKS-configured verifier, accepting
    ``HS256`` is the classic key-confusion hole (the public key used as the HMAC secret).
    """

    type = "jwt"
    config_model = JwtConfig
    proves_origin = True

    def __init__(self, jwks: JwksCache | None = None) -> None:
        self._jwks = jwks or JwksCache()

    def verify(
        self, request: InboundRequest, config: BaseModel, secrets: SecretResolver
    ) -> VerifyResult:
        assert isinstance(config, JwtConfig)
        presented = request.header(config.header)
        if not presented:
            return _fail(self.type, "credential_missing")
        if config.scheme:
            scheme, _, presented = presented.partition(" ")
            if scheme.lower() != config.scheme.lower() or not presented:
                return _fail(self.type, "credential_malformed")
        parts = presented.strip().split(".")
        if len(parts) != 3:
            return _fail(self.type, "token_malformed")
        try:
            header = json.loads(_b64url_decode(parts[0]))
            claims = json.loads(_b64url_decode(parts[1]))
            signature = _b64url_decode(parts[2])
        except (ValueError, UnicodeDecodeError):
            return _fail(self.type, "token_malformed")
        if not isinstance(header, dict) or not isinstance(claims, dict):
            return _fail(self.type, "token_malformed")
        alg = header.get("alg")
        if alg not in config.algorithms:
            return _fail(self.type, "algorithm_not_allowed")

        signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
        kid = header.get("kid")
        verified = False
        for refresh in (False, True):
            try:
                keys = self._jwks.keys(config.jwks_url, force_refresh=refresh)
            except JwksError:
                return _fail(self.type, "keys_unavailable")
            candidates = [k for k in keys if not kid or k.get("kid") == kid]
            if any(_jws_verify(alg, key, signing_input, signature) for key in candidates):
                verified = True
                break
            if not kid or any(k.get("kid") == kid for k in keys):
                break  # the key is known and did not verify: no point refreshing
        if not verified:
            return _fail(self.type, "signature_mismatch")

        code = _check_claims(claims, config, request.now)
        if code:
            return _fail(self.type, code)
        jti = claims.get("jti")
        sub = claims.get("sub")
        return VerifyResult(
            ok=True,
            verifier=self.type,
            delivery_id=jti if isinstance(jti, str) and jti else None,
            principal=sub if isinstance(sub, str) and sub else None,
        )


def _check_claims(claims: dict[str, Any], config: JwtConfig, now: int) -> str | None:
    if claims.get("iss") != config.issuer:
        return "issuer_mismatch"
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    if config.audience not in audiences:
        return "audience_mismatch"
    exp = claims.get("exp")
    if not isinstance(exp, int | float):
        return "token_expiry_missing"
    if exp + config.leeway_seconds < now:
        return "token_expired"
    nbf = claims.get("nbf")
    if isinstance(nbf, int | float) and nbf - config.leeway_seconds > now:
        return "token_not_yet_valid"
    iat = claims.get("iat")
    start = iat if isinstance(iat, int | float) else nbf
    if not isinstance(start, int | float):
        return "token_issued_at_missing"
    if exp - start > config.max_lifetime_seconds:
        return "token_lifetime_too_long"
    for name, expected in config.required_claims.items():
        actual = claims.get(name)
        # Same JSON type and value: ``True == 1`` in Python, a token's ``"true"`` is not ``true``.
        if type(actual) is not type(expected) or actual != expected:
            return "claim_mismatch"
    return None


def _jws_verify(alg: str, jwk: dict[str, Any], signing_input: bytes, signature: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PublicKey,
    )
    from cryptography.hazmat.primitives.asymmetric.utils import (
        encode_dss_signature,
    )

    def _int(field_name: str) -> int:
        return int.from_bytes(_b64url_decode(str(jwk[field_name])), "big")

    try:
        if alg == "RS256" and jwk.get("kty") == "RSA":
            key = rsa.RSAPublicNumbers(_int("e"), _int("n")).public_key()
            key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
            return True
        if alg == "ES256" and jwk.get("kty") == "EC" and jwk.get("crv") == "P-256":
            if len(signature) != 64:
                return False
            key = ec.EllipticCurvePublicNumbers(_int("x"), _int("y"), ec.SECP256R1()).public_key()
            der = encode_dss_signature(
                int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
            )
            key.verify(der, signing_input, ec.ECDSA(hashes.SHA256()))
            return True
        if alg == "EdDSA" and jwk.get("kty") == "OKP" and jwk.get("crv") == "Ed25519":
            Ed25519PublicKey.from_public_bytes(_b64url_decode(str(jwk["x"]))).verify(
                signature, signing_input
            )
            return True
    except (InvalidSignature, KeyError, ValueError, TypeError):
        return False
    return False


# ---------------------------------------------------------------------------
# Registry, presets, policy
# ---------------------------------------------------------------------------

REGISTRY: dict[str, Verifier] = {
    v.type: v
    for v in (
        HmacVerifier(),
        StandardWebhooksVerifier(),
        BearerVerifier(),
        IpAllowlistVerifier(),
        UrlSecretVerifier(),
        TwelveLabsVerifier(),
        FalVerifier(),
        JwtVerifier(),
    )
}

#: Presets expand to a fixed ``hmac`` configuration plus whatever the user supplies
#: (only ``secretRef``). Header formats are the vendors' documented ones.
PRESETS: dict[str, dict[str, Any]] = {
    # Jira Cloud webhook secret: WebSub-style ``X-Hub-Signature: sha256=<hex>``.
    "jira": {"header": "X-Hub-Signature", "prefix": "sha256=", "encoding": "hex"},
    "github": {"header": "X-Hub-Signature-256", "prefix": "sha256=", "encoding": "hex"},
    # Box V2 webhooks: base64 HMAC-SHA256 over the body bytes followed by the bytes of the
    # ``BOX-DELIVERY-TIMESTAMP`` header (RFC 3339), refused when more than ten minutes
    # from now. Box signs with two keys at once; each has its own header, so a policy
    # lists ``box`` (primary key) and ``box_secondary`` (secondary key) in ``any`` mode.
    "box": {
        "header": "BOX-SIGNATURE-PRIMARY",
        "encoding": "base64",
        "signedPayload": "{body}{timestamp}",
        "timestampHeader": "BOX-DELIVERY-TIMESTAMP",
        "timestampFormat": "rfc3339",
        "toleranceSeconds": 600,
    },
    "box_secondary": {
        "header": "BOX-SIGNATURE-SECONDARY",
        "encoding": "base64",
        "signedPayload": "{body}{timestamp}",
        "timestampHeader": "BOX-DELIVERY-TIMESTAMP",
        "timestampFormat": "rfc3339",
        "toleranceSeconds": 600,
    },
}


class AuthMode(StrEnum):
    ALL = "all"
    ANY = "any"


class VerifierSpec(BaseModel):
    """One entry of an auth policy as stored: a type (or preset) and its config."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str = Field(min_length=1, max_length=64)
    config: dict[str, Any] = Field(default_factory=dict)


class AuthPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: AuthMode = AuthMode.ALL
    verifiers: list[VerifierSpec] = Field(min_length=1, max_length=8)


def expand_preset(spec: VerifierSpec) -> tuple[str, dict[str, Any]]:
    """``(registry type, config)`` for a stored spec, expanding presets."""
    if spec.type in PRESETS:
        allowed = {"secretRef", "secret_ref"}
        extra = set(spec.config) - allowed
        if extra:
            raise VerifierConfigError(
                f"preset '{spec.type}' only accepts secretRef, got {sorted(extra)}"
            )
        return "hmac", {**PRESETS[spec.type], **spec.config}
    return spec.type, dict(spec.config)


def validate_verifier(spec: VerifierSpec) -> tuple[Verifier, BaseModel]:
    """Resolve and validate one spec. Raises :class:`VerifierConfigError`."""
    verifier_type, config = expand_preset(spec)
    verifier = REGISTRY.get(verifier_type)
    if verifier is None:
        raise VerifierConfigError(f"unknown verifier type '{spec.type}'")
    try:
        return verifier, verifier.config_model.model_validate(config)
    except ValidationError as exc:
        raise VerifierConfigError(f"invalid config for '{spec.type}': {exc}") from exc


@dataclass(frozen=True)
class PolicyResult:
    ok: bool
    results: list[VerifyResult]

    @property
    def code(self) -> str:
        """The first failure's code, or ``ok``."""
        for result in self.results:
            if not result.ok:
                return result.code
        return "ok"

    @property
    def delivery_id(self) -> str | None:
        for result in self.results:
            if result.ok and result.delivery_id:
                return result.delivery_id
        return None

    @property
    def principal(self) -> str | None:
        for result in self.results:
            if result.ok and result.principal:
                return result.principal
        return None


def evaluate_policy(
    policy: AuthPolicy,
    request: InboundRequest,
    secrets: SecretResolver,
    *,
    registry: Mapping[str, Verifier] | None = None,
) -> PolicyResult:
    """Run every verifier in the policy and combine by mode.

    ``all`` stops at the first failure; ``any`` stops at the first success. A spec that
    fails validation counts as a failure with code ``config_invalid`` — a stored policy
    that no longer validates (a removed verifier type) must deny, never allow.
    """
    reg = registry or REGISTRY
    results: list[VerifyResult] = []
    for spec in policy.verifiers:
        try:
            verifier_type, raw = expand_preset(spec)
            verifier = reg.get(verifier_type)
            if verifier is None:
                raise VerifierConfigError(verifier_type)
            config = verifier.config_model.model_validate(raw)
            result = verifier.verify(request, config, secrets)
        except (VerifierConfigError, ValidationError):
            result = VerifyResult(ok=False, verifier=spec.type, code="config_invalid")
        except Exception:
            # A verifier bug must deny. The caller logs the code; the exception text
            # could carry secret-derived values and is not propagated.
            result = VerifyResult(ok=False, verifier=spec.type, code="verifier_error")
        results.append(result)
        if policy.mode is AuthMode.ALL and not result.ok:
            return PolicyResult(ok=False, results=results)
        if policy.mode is AuthMode.ANY and result.ok:
            return PolicyResult(ok=True, results=results)
    return PolicyResult(ok=policy.mode is AuthMode.ALL, results=results)
