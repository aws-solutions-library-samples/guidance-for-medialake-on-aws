"""Shared webhook library — signing, verification and key caching.

Used by the webhooks domain ingress (inbound) and by the outbound webhook delivery
channel.

Modules:
    signing    — HMAC, Standard Webhooks sign/verify, timestamp tolerance
    verifiers  — the verifier registry, presets and auth-policy evaluation
    jwks       — cached JWKS fetch for asymmetric-signature providers
"""

from shared_utilities.webhooks.signing import (
    DEFAULT_TOLERANCE_SECONDS,
    SignatureError,
    sign_standard_webhook,
    verify_standard_webhook,
)
from shared_utilities.webhooks.verifiers import (
    PRESETS,
    REGISTRY,
    AuthMode,
    AuthPolicy,
    InboundRequest,
    PolicyResult,
    SecretMaterial,
    VerifierConfigError,
    VerifierSpec,
    VerifyResult,
    evaluate_policy,
    validate_verifier,
)

__all__ = [
    "DEFAULT_TOLERANCE_SECONDS",
    "PRESETS",
    "REGISTRY",
    "AuthMode",
    "AuthPolicy",
    "InboundRequest",
    "PolicyResult",
    "SecretMaterial",
    "SignatureError",
    "VerifierConfigError",
    "VerifierSpec",
    "VerifyResult",
    "evaluate_policy",
    "sign_standard_webhook",
    "validate_verifier",
    "verify_standard_webhook",
]
