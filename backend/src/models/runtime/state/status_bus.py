"""The home ``modelctl-status`` bus policy.

Pure. One statement per location: ``events:PutEvents`` only from that location's exact
status-delivery role, only for the four status detail types and the status source. EventBridge's
``PutPermission`` takes a whole policy document and replaces the bus policy, so the location
worker always renders the full policy from the set of pinned locations.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

__all__ = ["STATUS_DETAIL_TYPES", "STATUS_SOURCE", "status_bus_policy", "statement_id"]

STATUS_SOURCE = "media-lake.modelctl"
STATUS_DETAIL_TYPES = (
    "ModelDeploymentObserved",
    "ModelReplicaObserved",
    "ModelLocationHealth",
    "ModelCleanupVerified",
)
_ROLE = re.compile(r"^arn:aws:iam::\d{12}:role/[\w+=,.@-]+$")
_SID = re.compile(r"[^A-Za-z0-9]")


def statement_id(location_id: str) -> str:
    return "Location" + _SID.sub("", location_id.title())[:56]


def status_bus_policy(bus_arn: str, deliveries: Iterable[tuple[str, str]]) -> dict[str, Any] | None:
    """The full policy for ``(location_id, status_delivery_role_arn)`` pairs, or ``None``.

    ``None`` means no location may deliver: the caller removes the policy instead.
    """
    statements = []
    for location_id, role_arn in sorted(set(deliveries)):
        if not _ROLE.fullmatch(role_arn):
            raise ValueError(f"not an exact role ARN: {role_arn!r}")
        statements.append(
            {
                "Sid": statement_id(location_id),
                "Effect": "Allow",
                "Principal": {"AWS": role_arn},
                "Action": "events:PutEvents",
                "Resource": bus_arn,
                # PutEvents carries several entries, so the keys are multi-valued: every entry
                # must match, and the keys must be present (ForAllValues alone passes on none).
                "Condition": {
                    "ForAllValues:StringEquals": {
                        "events:source": [STATUS_SOURCE],
                        "events:detail-type": list(STATUS_DETAIL_TYPES),
                    },
                    "Null": {"events:source": "false", "events:detail-type": "false"},
                },
            }
        )
    if not statements:
        return None
    return {"Version": "2012-10-17", "Statement": statements}
