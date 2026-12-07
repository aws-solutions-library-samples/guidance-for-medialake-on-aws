"""Pure connectivity-gate logic for connector activation.

The connectivity test (`POST /connectors/{id}/test`) reports four checks; a connector may
only *activate* when the test passes. This module holds the pure pass/fail predicate plus
actionable per-step remediation hints, so the test route AND the registration/activation
path agree on the gate. Pure — no I/O, no AWS.
"""

from __future__ import annotations

#: Actionable remediation hints keyed by connectivity check step.
STEP_HINTS: dict[str, str] = {
    "assumeRole": (
        "The cross-account IAM role could not be assumed. Verify the role trusts Media Lake "
        "and that the External ID matches the one shown during enablement."
    ),
    "listBucket": (
        "The bucket could not be listed. Grant s3:ListBucket on the bucket (scoped to the "
        "connector's prefix) to the connector's role."
    ),
    "readObject": (
        "Objects could not be read. Grant s3:GetObject on the bucket's objects to the "
        "connector's role."
    ),
    "eventBridge": (
        "EventBridge notifications are not enabled on the bucket. Enable them "
        "(s3:PutBucketNotificationConfiguration) so new objects are ingested."
    ),
    "general": "An unexpected error occurred while testing connectivity. Retry, then review the connector's role and bucket configuration.",
}


def hint_for(step: str) -> str:
    """Return the actionable remediation hint for a connectivity step ("" if unknown)."""
    return STEP_HINTS.get(step, "")


def connectivity_passed(
    *,
    can_assume_role: bool | None,
    can_list_bucket: bool,
    can_read_objects: bool,
    event_bridge_configured: bool,
) -> bool:
    """Return True only when the connector may activate (a hard gate).

    ``can_assume_role`` is ``None`` for a same-account connector where no cross-account role
    is configured — that is not-applicable, not a failure. A connector may activate only when
    it can list the bucket, read objects, and EventBridge is configured (otherwise no S3
    events would ever arrive), and — when a cross-account role IS configured — that role can
    be assumed.
    """
    assume_ok = can_assume_role is not False  # True or None (N/A) both pass; only False blocks
    return bool(assume_ok and can_list_bucket and can_read_objects and event_bridge_configured)
