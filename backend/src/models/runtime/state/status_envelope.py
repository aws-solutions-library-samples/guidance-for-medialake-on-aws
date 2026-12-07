"""Signed status from location agents.

Pure: the envelope, its RFC 8785 canonical form and digest, the checks a home verifier makes
before and after the signature, and the per-stream "newer replaces" rule. The signature itself is
checked in ``infra/status_signature.py`` (ECDSA P-256 over the digest, as KMS ``Sign`` with
``MessageType=DIGEST`` and ``ECDSA_SHA_256`` produces it).

An event's ``detail`` is ``{envelope, signature, keyFingerprint}``. The verifier refuses, in this
order: an unknown location, an envelope whose ``detailType``, ``accountId`` or ``region`` differs
from the EventBridge event or from the location's satellite, an unpinned key fingerprint, and a bad
signature. A verified envelope then updates its stream only when its ``seq`` is greater than the
stored one; an equal or smaller ``seq`` is skipped, never raised.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import Field

from shared_utilities.models import InternalModel

__all__ = [
    "DETAIL_TYPES",
    "Envelope",
    "StatusRefusal",
    "canonical_json",
    "check_event",
    "envelope_digest",
    "fingerprint",
    "stream_key",
]

#: The detail types a location agent emits.
DETAIL_TYPES = frozenset(
    {
        "ModelDeploymentObserved",
        "ModelReplicaObserved",
        "ModelLocationHealth",
        "ModelCleanupVerified",
    }
)
_ENTITY_FOR = {
    "ModelDeploymentObserved": "Deployment",
    "ModelReplicaObserved": "Replica",
    "ModelLocationHealth": "LocationHealth",
    "ModelCleanupVerified": "Deployment",
}
_FINGERPRINT = re.compile(r"^sha256:[0-9a-f]{64}$")


class Envelope(InternalModel):
    """What the agent signs. ``snapshot`` is the entity's full state, never a delta."""

    detail_type: str
    account_id: str = Field(pattern=r"^\d{12}$")
    region: str = Field(min_length=1)
    location_id: str = Field(min_length=1)
    entity_kind: Literal["Deployment", "Replica", "LocationHealth"]
    entity_id: str = Field(min_length=1)
    seq: int = Field(ge=1)
    desired_state_version: int = Field(ge=0)
    observed_at: str
    snapshot: dict[str, Any]

    def wire(self) -> dict[str, Any]:
        """The camelCase form the agent signs and sends."""
        return {
            "detailType": self.detail_type,
            "accountId": self.account_id,
            "region": self.region,
            "locationId": self.location_id,
            "entityKind": self.entity_kind,
            "entityId": self.entity_id,
            "seq": self.seq,
            "desiredStateVersion": self.desired_state_version,
            "observedAt": self.observed_at,
            "snapshot": self.snapshot,
        }

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Envelope:
        return cls(
            detail_type=raw["detailType"],
            account_id=raw["accountId"],
            region=raw["region"],
            location_id=raw["locationId"],
            entity_kind=raw["entityKind"],
            entity_id=raw["entityId"],
            seq=raw["seq"],
            desired_state_version=raw["desiredStateVersion"],
            observed_at=raw["observedAt"],
            snapshot=raw["snapshot"],
        )


def _canon(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        # RFC 8785 numbers are ES6 Number serialization; envelopes carry integers only, so a
        # float is refused rather than serialized in a way two implementations could disagree on.
        if math.isfinite(value) and value.is_integer():
            return str(int(value))
        raise ValueError("status envelopes carry integers only, not floats")
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, Mapping):
        keys = sorted(value, key=lambda k: str(k).encode("utf-16-be"))
        return (
            "{"
            + ",".join(f"{json.dumps(str(k), ensure_ascii=False)}:{_canon(value[k])}" for k in keys)
            + "}"
        )
    if isinstance(value, list | tuple):
        return "[" + ",".join(_canon(v) for v in value) + "]"
    raise ValueError(f"cannot canonicalize {type(value).__name__}")


def canonical_json(value: Any) -> bytes:
    """RFC 8785 (JCS) serialization of ``value``: keys sorted by UTF-16 code units, no whitespace."""
    return _canon(value).encode("utf-8")


def envelope_digest(wire: Mapping[str, Any]) -> bytes:
    """SHA-256 of the canonical envelope: what KMS signs with ``MessageType=DIGEST``."""
    return hashlib.sha256(canonical_json(wire)).digest()


def fingerprint(public_key_der: bytes) -> str:
    """``sha256:<hex>`` of a DER SubjectPublicKeyInfo (KMS ``GetPublicKey``), the pinned form."""
    return "sha256:" + hashlib.sha256(public_key_der).hexdigest()


def stream_key(envelope: Envelope) -> str:
    """The ``STREAM#`` partition of one entity stream: sequences are per stream."""
    return f"STREAM#{envelope.location_id}#{envelope.entity_kind}#{envelope.entity_id}"


@dataclass(frozen=True)
class StatusRefusal:
    """Why an event was refused; the verifier audits it (``code`` names the check)."""

    code: Literal[
        "MALFORMED",
        "UNKNOWN_DETAIL_TYPE",
        "UNKNOWN_LOCATION",
        "DETAIL_TYPE_MISMATCH",
        "ACCOUNT_MISMATCH",
        "REGION_MISMATCH",
        "LOCATION_MISMATCH",
        "UNPINNED_KEY",
        "BAD_SIGNATURE",
    ]
    message: str


def check_event(
    event: Mapping[str, Any],
    *,
    locations: Mapping[str, Mapping[str, Any]],
) -> tuple[Envelope, bytes, bytes, str] | StatusRefusal:
    """Everything a verifier checks before the signature.

    ``locations`` maps a location id to ``{account_id, region, fingerprints}``: account and region
    from the location's satellite record, fingerprints from its ``model_runtime`` extension.
    Returns ``(envelope, digest, signature, fingerprint)`` for the signature check, or a refusal.
    """
    detail = event.get("detail")
    if not isinstance(detail, Mapping):
        return StatusRefusal("MALFORMED", "the event has no detail object")
    if event.get("detail-type") not in DETAIL_TYPES:
        return StatusRefusal(
            "UNKNOWN_DETAIL_TYPE", f"{event.get('detail-type')!r} is not a status type"
        )
    try:
        wire = detail["envelope"]
        envelope = Envelope.from_wire(wire)
        signature = base64.b64decode(str(detail["signature"]), validate=True)
        key = str(detail["keyFingerprint"])
        digest = envelope_digest(wire)
    except (KeyError, TypeError, ValueError) as exc:
        return StatusRefusal("MALFORMED", f"the envelope is malformed: {type(exc).__name__}")
    if not _FINGERPRINT.fullmatch(key):
        return StatusRefusal("MALFORMED", "the key fingerprint is malformed")
    location = locations.get(envelope.location_id)
    if location is None:
        return StatusRefusal("UNKNOWN_LOCATION", f"no location {envelope.location_id}")
    if envelope.detail_type != event.get("detail-type"):
        return StatusRefusal(
            "DETAIL_TYPE_MISMATCH", "the envelope's detail type is not the event's"
        )
    if _ENTITY_FOR[envelope.detail_type] != envelope.entity_kind:
        return StatusRefusal("DETAIL_TYPE_MISMATCH", "the entity kind does not fit the detail type")
    if envelope.account_id != event.get("account") or envelope.account_id != location.get(
        "account_id"
    ):
        return StatusRefusal(
            "ACCOUNT_MISMATCH", "the envelope account is not the event's and the location's"
        )
    if envelope.region != event.get("region") or envelope.region != location.get("region"):
        return StatusRefusal(
            "REGION_MISMATCH", "the envelope region is not the event's and the location's"
        )
    if key not in set(location.get("fingerprints") or ()):
        return StatusRefusal("UNPINNED_KEY", "the signing key is not pinned for this location")
    return envelope, digest, signature, key
