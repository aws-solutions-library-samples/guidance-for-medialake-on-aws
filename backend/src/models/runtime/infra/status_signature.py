"""Verify a location agent's status signature.

The agent signs ``envelope_digest(envelope)`` with KMS ``Sign`` (``MessageType=DIGEST``,
``ECDSA_SHA_256``), which returns a DER-encoded ECDSA signature. Home verifies it locally against
the location's **pinned** public key (DER SubjectPublicKeyInfo from KMS ``GetPublicKey``), whose
fingerprint must be the one the event names: no call to the location's KMS key, so a compromised
location cannot answer for its own signatures.
"""

from __future__ import annotations

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from ..state.status_envelope import fingerprint

__all__ = ["verify_digest_signature"]


def verify_digest_signature(
    *, public_key_der: bytes, expected_fingerprint: str, digest: bytes, signature: bytes
) -> bool:
    """Whether ``signature`` is a valid ECDSA P-256 signature of ``digest`` by the pinned key."""
    if fingerprint(public_key_der) != expected_fingerprint:
        return False
    try:
        key = serialization.load_der_public_key(public_key_der)
    except ValueError:
        return False
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
        return False
    try:
        key.verify(signature, digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
    except InvalidSignature:
        return False
    return True
