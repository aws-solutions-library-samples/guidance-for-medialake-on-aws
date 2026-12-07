"""Versioned retryable/terminal error taxonomy — pure, no I/O.

A single source of truth for how a failed unit of work is classified, platform-wide.
Consumed by:

- **workers** deciding retry-in-place versus escalate to the failed-message store,
- the **DLQ escalator**, which stamps the verdict onto every escalated message, and
- the **UI**, which shows retryable-versus-terminal and a severity for triage.

Classification is by **error code** — a stable string — never by exception type or
message text, both of which change without notice and cannot be relied on across
service boundaries.

An **unknown** code is deliberately treated as ``retryable``. That is the safe
default in both directions: the work flows through the normal retry path and only
lands in the failed-message store once retries are exhausted, so an unrecognised
error is never silently dropped *and* never permanently escalated on its first
occurrence.

``TAXONOMY_VERSION`` is stamped onto every stored classification so a record
written today remains interpretable after the taxonomy evolves.

Originally the connector-local ``connectors/domain/error_taxonomy.py``; promoted
here unchanged when the failed-message inbox became a platform capability rather
than a per-domain one.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "TAXONOMY_VERSION",
    "ErrorClassification",
    "FailureClass",
    "Retryability",
    "Severity",
    "classify",
    "failure_class",
    "is_retryable",
    "severity",
]

TAXONOMY_VERSION = 1


class Retryability(StrEnum):
    """Whether an error should be retried (transient) or escalated (permanent)."""

    RETRYABLE = "retryable"
    TERMINAL = "terminal"


class FailureClass(StrEnum):
    """Coarse failure category — part of the failed-message deterministic natural key."""

    DELIVERY = "delivery"  # transport/availability/access: can't reach or fetch
    PROCESSING = "processing"  # the receiving service rejected it
    CLASSIFICATION = "classification"  # the object could not be classified


class Severity(StrEnum):
    """Operator-facing severity for failed-message display and triage."""

    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


@dataclass(frozen=True)
class ErrorClassification:
    """The taxonomy verdict for one error code."""

    code: str
    retryability: Retryability
    failure_class: FailureClass
    severity: Severity
    taxonomy_version: int = TAXONOMY_VERSION

    @property
    def is_retryable(self) -> bool:
        return self.retryability is Retryability.RETRYABLE


# Canonical code → (retryability, failure_class, severity). Codes are normalized to
# UPPER_SNAKE before lookup. Keep this the ONLY place these decisions are made.
_TAXONOMY: dict[str, tuple[Retryability, FailureClass, Severity]] = {
    # ---- Retryable (transient): throttling, transient downstream, timeouts ----
    "THROTTLED": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.MEDIUM),
    "THROTTLING": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.MEDIUM),
    "TOO_MANY_REQUESTS": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.MEDIUM),
    "QUOTA_EXCEEDED": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.CRITICAL),
    "TIMEOUT": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.HIGH),
    "ASSET_SERVICE_UNAVAILABLE": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.HIGH),
    "CONNECTION_ERROR": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.HIGH),
    "ASSET_SERVICE_ERROR": (Retryability.RETRYABLE, FailureClass.PROCESSING, Severity.HIGH),
    "INTERNAL_ERROR": (Retryability.RETRYABLE, FailureClass.PROCESSING, Severity.HIGH),
    "SERVICE_UNAVAILABLE": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.HIGH),
    # ---- Terminal (permanent): access denied, invalid config, unresolvable class ----
    "ACCESS_DENIED": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.CRITICAL),
    "BUCKET_ACCESS_DENIED": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.CRITICAL),
    "INVALID_CONFIGURATION": (Retryability.TERMINAL, FailureClass.PROCESSING, Severity.HIGH),
    "CONFIGURATION_ERROR": (Retryability.TERMINAL, FailureClass.PROCESSING, Severity.HIGH),
    "VALIDATION_ERROR": (Retryability.TERMINAL, FailureClass.PROCESSING, Severity.MEDIUM),
    "PREFIX_FILTER_REJECTED": (Retryability.TERMINAL, FailureClass.PROCESSING, Severity.LOW),
    # ---- EventBridge rule-target dead-letter codes (ERROR_CODE message attribute) ----
    # A record carrying one of these is a TRANSPORT failure: EventBridge could not
    # hand the event to its target (for Media Lake, the consumer's SQS queue). It
    # never reached the consumer, so replaying it to the queue is always safe.
    "NO_PERMISSIONS": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.CRITICAL),
    "FAILED_TO_ASSUME_ROLE": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.CRITICAL),
    "NO_RESOURCE": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.CRITICAL),
    "INVALID_PARAMETER": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.HIGH),
    "INVALID_JSON": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.HIGH),
    "RESOURCE_LIMIT_EXCEEDED": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.HIGH),
    "RESOURCE_MODIFICATION_COLLISION": (
        Retryability.RETRYABLE,
        FailureClass.DELIVERY,
        Severity.MEDIUM,
    ),
    "TRANSIENT_ASSUME_ROLE": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.MEDIUM),
    "CONNECTION_FAILURE": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.HIGH),
    "SDK_CLIENT_ERROR": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.HIGH),
    "ERROR_FROM_TARGET": (Retryability.RETRYABLE, FailureClass.DELIVERY, Severity.HIGH),
    "EVENT_ENCRYPTION_FAILURE": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.CRITICAL),
    "EVENT_DECRYPTION_FAILURE": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.CRITICAL),
    "RULE_DECRYPTION_FAILURE": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.CRITICAL),
    "ACTION_DECRYPTION_FAILURE": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.CRITICAL),
    "CROSS_ACCOUNT_INGESTION_FAILED": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.HIGH),
    "CROSS_REGION_INGESTION_FAILED": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.HIGH),
    "THIRD_ACCOUNT_HOP_DETECTED": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.HIGH),
    "THIRD_REGION_HOP_DETECTED": (Retryability.TERMINAL, FailureClass.DELIVERY, Severity.HIGH),
    "EVENTS_IN_BATCH_REQUEST_REJECTED": (
        Retryability.RETRYABLE,
        FailureClass.DELIVERY,
        Severity.HIGH,
    ),
    "UNRESOLVABLE_CLASSIFICATION": (
        Retryability.TERMINAL,
        FailureClass.CLASSIFICATION,
        Severity.MEDIUM,
    ),
    "CLASSIFICATION_FAILED": (
        Retryability.TERMINAL,
        FailureClass.CLASSIFICATION,
        Severity.MEDIUM,
    ),
}

# Unknown/unmapped codes: retry (never drop, never first-strike escalate).
_UNKNOWN = (Retryability.RETRYABLE, FailureClass.PROCESSING, Severity.MEDIUM)


def _normalize(error_code: str | None) -> str:
    return (error_code or "").strip().upper()


def classify(error_code: str | None) -> ErrorClassification:
    """Return the taxonomy verdict for an error code (unknown → retryable/processing)."""
    code = _normalize(error_code)
    retry, fclass, sev = _TAXONOMY.get(code, _UNKNOWN)
    return ErrorClassification(
        code=code or "UNKNOWN",
        retryability=retry,
        failure_class=fclass,
        severity=sev,
    )


def is_retryable(error_code: str | None) -> bool:
    """True if the error should be retried; False if it is terminal."""
    return classify(error_code).is_retryable


def failure_class(error_code: str | None) -> str:
    """The failure class string used in the failed-message deterministic natural key."""
    return classify(error_code).failure_class.value


def severity(error_code: str | None) -> str:
    """The operator-facing severity string for failed-message display."""
    return classify(error_code).severity.value
