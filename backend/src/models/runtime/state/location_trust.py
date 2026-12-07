"""Cross-account trust and sessions for runtime-model locations.

Pure: the policy documents and request parameters, built from the location's records. The STS
call is ``infra/location_session.py``; the foundation renders the trust policy and the
home stack the location-manager policy from the same functions, so the three cannot disagree.

Home reaches a location's agent only by assuming ``{prefix}-{env}-modelctl-{region}-location`` in
the location account as ``{prefix}-{env}-modelctl-location-manager``, with:

* the **model-location** external ID (never the satellite's);
* a source identity ``user.<id>`` or ``system.<component>``, validated before STS is called;
* exactly three session tags, ``medialake:deployment``, ``medialake:location`` and
  ``medialake:operation``, the last from an allowlist that excludes ``replicate-image`` (that
  operation is the image replicator's, through a separate trust statement);
* a 900-second session whose session policy allows only invoking the agent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ..errors import ErrorCode, StateError

__all__ = [
    "LOCATION_MANAGER_OPERATIONS",
    "SESSION_SECONDS",
    "SOURCE_IDENTITY_PATTERN",
    "LocationSessionRequest",
    "agent_function_name",
    "location_manager_policy",
    "location_manager_role_name",
    "location_role_name",
    "location_scope",
    "location_role_trust_policy",
    "replicator_role_name",
    "session_request",
    "source_identity",
]

#: Operations the location manager may assume the model role for (the first trust statement).
LOCATION_MANAGER_OPERATIONS = (
    "apply",
    "remove",
    "probe",
    "resync",
    "cleanupLocation",
    "verifyReplica",
    "driver",
)
#: Home-side check before STS (STS itself allows 2–64 characters of ``[\\w+=,.@-]``).
SOURCE_IDENTITY_PATTERN = re.compile(r"^(user|system)\.[A-Za-z0-9+=,.@_-]{1,56}$")
#: Location-manager sessions last 900 s (at most 1800 s).
SESSION_SECONDS = 900
TAG_DEPLOYMENT = "medialake:deployment"
TAG_LOCATION = "medialake:location"
TAG_OPERATION = "medialake:operation"
_TAG_KEYS = [TAG_DEPLOYMENT, TAG_LOCATION, TAG_OPERATION]
_ROLE_ARN = re.compile(r"^arn:aws:iam::(\d{12}):role/(.+)$")


def location_scope(prefix: str, environment: str, region: str) -> str:
    """The prefix of a location's IAM names. IAM names are account-wide, so they carry the region:
    two locations in one account, or one in home's account, never collide."""
    return f"{prefix}-{environment}-modelctl-{region}"


def location_role_name(prefix: str, environment: str, region: str) -> str:
    return f"{location_scope(prefix, environment, region)}-location"


def location_manager_role_name(prefix: str, environment: str) -> str:
    return f"{prefix}-{environment}-modelctl-location-manager"


def agent_function_name(prefix: str, environment: str) -> str:
    return f"{prefix}-{environment}-modelctl-agent"


def source_identity(kind: str, value: str) -> str:
    """``user.<userId>`` or ``system.<component>``, or ``SOURCE_IDENTITY_INVALID``."""
    identity = f"{kind}.{value}"
    if kind not in ("user", "system") or not SOURCE_IDENTITY_PATTERN.fullmatch(identity):
        raise StateError(
            ErrorCode.SOURCE_IDENTITY_INVALID,
            "a source identity is user.<id> or system.<component>, 2 to 64 characters of "
            "letters, digits and +=,.@_-",
        )
    return identity


def location_role_trust_policy(
    *,
    home_account: str,
    prefix: str,
    environment: str,
    location_id: str,
    external_id: str,
    epoch: int = 0,
    replicator_role_arn: str | None = None,
) -> dict[str, Any]:
    """The model location role's trust policy.

    ``epoch`` > 0 suffixes the statement ids, so the document changes and a reapply calls
    ``UpdateAssumeRolePolicy``: IAM pins a trusted role by its unique id, so after home's location
    manager is recreated only a rewritten trust policy admits it again.

    Identical for same-account and cross-account locations. With ``replicator_role_arn`` (task
    8.4) a separate ``Replicator`` ``AssumeRole`` statement admits that exact role with the same
    external ID, a ``system.replicator`` source identity and ``replicate-image`` only; the
    manager's ``AssumeRole`` never admits ``replicate-image``. The ``TagSession`` and
    ``SetSourceIdentity`` statements are shared by both principals: they only allow the session
    tags and identity, which each principal's ``AssumeRole`` statement then pins exactly. That
    keeps the document inside IAM's 2,048-character trust policy limit, as do the short Sids and
    the tag-key limits, which live only on ``TagSession`` (the action that admits session tags).

    Three statements, one per STS action, because STS authorizes each action of a chained
    ``AssumeRole`` with its own request context: ``sts:ExternalId`` is present only for
    ``sts:AssumeRole``, so one statement carrying every condition refuses ``sts:TagSession`` and
    ``sts:SetSourceIdentity`` (found live in release testing). ``AssumeRole`` still requires every
    condition: external ID, tag values, tag keys and source identity.
    """
    manager = f"arn:aws:iam::{home_account}:role/{location_manager_role_name(prefix, environment)}"
    common = {
        f"aws:RequestTag/{TAG_DEPLOYMENT}": f"{prefix}-{environment}",
        f"aws:RequestTag/{TAG_LOCATION}": location_id,
    }
    tags = {
        "StringEquals": {
            **common,
            f"aws:RequestTag/{TAG_OPERATION}": list(LOCATION_MANAGER_OPERATIONS),
        },
        "ForAllValues:StringEquals": {"aws:TagKeys": list(_TAG_KEYS)},
        "Null": {"aws:TagKeys": "false"},
    }
    identity = {
        "Null": {"sts:SourceIdentity": "false"},
        "StringLike": {"sts:SourceIdentity": ["user.*", "system.*"]},
    }

    suffix = f"E{epoch}" if epoch else ""

    both = [manager, replicator_role_arn] if replicator_role_arn else manager

    def statement(
        sid: str, action: str, condition: dict[str, Any], principal: Any = manager
    ) -> dict[str, Any]:
        return {
            "Sid": f"{sid}{suffix}",
            "Effect": "Allow",
            "Principal": {"AWS": principal},
            "Action": action,
            "Condition": condition,
        }

    # The tag values are pinned per principal by its AssumeRole statement (the AssumeRole
    # request carries the session tags); TagSession only limits which keys may be set.
    shared_tags = {
        "ForAllValues:StringEquals": tags["ForAllValues:StringEquals"],
        "Null": tags["Null"],
    }
    replicator: list[dict[str, Any]] = []
    if replicator_role_arn:
        replicator.append(
            statement(
                "Repl",
                "sts:AssumeRole",
                {
                    "StringEquals": {
                        "sts:ExternalId": external_id,
                        "sts:SourceIdentity": "system.replicator",
                        **common,
                        f"aws:RequestTag/{TAG_OPERATION}": "replicate-image",
                    },
                },
                replicator_role_arn,
            )
        )

    return {
        "Version": "2012-10-17",
        "Statement": [
            statement(
                "Manager",
                "sts:AssumeRole",
                {
                    "StringEquals": {"sts:ExternalId": external_id, **tags["StringEquals"]},
                    "Null": identity["Null"],
                    "StringLike": identity["StringLike"],
                },
            ),
            *replicator,
            statement("Tags", "sts:TagSession", shared_tags, both),
            statement("Identity", "sts:SetSourceIdentity", identity, both),
        ],
    }


def replicator_role_name(prefix: str, environment: str) -> str:
    return f"{prefix}-{environment}-modelctl-replicator-build"


def transfer_broker_role_name(prefix: str, environment: str) -> str:
    """Home's transfer broker: writes job inputs into a location's I/O bucket."""
    return f"{prefix}-{environment}-models-transfer-broker"


def location_manager_policy(
    *,
    prefix: str,
    environment: str,
    accounts: Iterable[str] = (),
    organization_id: str | None = None,
) -> dict[str, Any]:
    """Home ``modelctl-location-manager`` identity policy.

    Only the model location role, only in the registered location accounts (or the configured
    Organization). With neither, it allows nothing: no location is registered yet.
    """
    accounts = sorted(set(accounts))
    if organization_id:
        condition = {"StringEquals": {"aws:ResourceOrgID": organization_id}}
    elif accounts:
        condition = {"StringEquals": {"aws:ResourceAccount": accounts}}
    else:
        return {"Version": "2012-10-17", "Statement": []}
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "AssumeModelLocationRoles",
                "Effect": "Allow",
                "Action": ["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"],
                "Resource": f"arn:aws:iam::*:role/{prefix}-{environment}-modelctl-*-location",
                "Condition": condition,
            }
        ],
    }


@dataclass(frozen=True)
class LocationSessionRequest:
    """The ``sts:AssumeRole`` parameters for one operation on one location."""

    role_arn: str
    external_id: str
    session_name: str
    source_identity: str
    tags: tuple[tuple[str, str], ...]
    policy: str
    duration_seconds: int = SESSION_SECONDS

    def as_kwargs(self) -> dict[str, Any]:
        return {
            "RoleArn": self.role_arn,
            "RoleSessionName": self.session_name,
            "ExternalId": self.external_id,
            "SourceIdentity": self.source_identity,
            "Tags": [{"Key": k, "Value": v} for k, v in self.tags],
            "Policy": self.policy,
            "DurationSeconds": self.duration_seconds,
        }


def _session_policy(account: str, region: str, prefix: str, environment: str) -> str:
    """The one thing a location-manager session may do: invoke the location's agent."""
    agent = f"arn:aws:lambda:{region}:{account}:function:{agent_function_name(prefix, environment)}"
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "InvokeAgent",
                    "Effect": "Allow",
                    "Action": "lambda:InvokeFunction",
                    "Resource": agent,
                }
            ],
        },
        separators=(",", ":"),
        sort_keys=True,
    )


def session_request(
    *,
    extension: Mapping[str, Any],
    satellite: Mapping[str, Any],
    location_id: str,
    operation: str,
    identity: str,
    prefix: str,
    environment: str,
) -> LocationSessionRequest:
    """Build the AssumeRole request, or refuse.

    The role ARN and external ID come only from the satellite's ``model_runtime`` extension; the
    account and region only from the satellite record. A role ARN in another account than the
    satellite's, or with another name than the model location role, is refused.
    """
    if operation not in LOCATION_MANAGER_OPERATIONS:
        raise StateError(
            ErrorCode.OPERATION_NOT_ALLOWED,
            f"the location manager cannot request {operation!r}",
        )
    if not SOURCE_IDENTITY_PATTERN.fullmatch(identity):
        raise StateError(ErrorCode.SOURCE_IDENTITY_INVALID, "the source identity is malformed")
    if extension.get("location_id") != location_id:
        raise StateError(ErrorCode.STATE_CONFLICT, "the satellite hosts another location")
    role_arn = str(extension.get("location_role_arn") or "")
    external_id = str(extension.get("external_id") or "")
    match = _ROLE_ARN.fullmatch(role_arn)
    if not match or not external_id:
        raise StateError(
            ErrorCode.LOCATION_NOT_READY,
            "the location's foundation has not recorded its model location role yet",
        )
    account, region = str(satellite.get("account_id") or ""), str(satellite.get("region") or "")
    if match.group(1) != account or match.group(2) != location_role_name(
        prefix, environment, region
    ):
        raise StateError(
            ErrorCode.STATE_CONFLICT,
            "the recorded model location role is not this satellite's model location role",
        )
    return LocationSessionRequest(
        role_arn=role_arn,
        external_id=external_id,
        session_name=f"modelctl-{operation}-{location_id}"[:64],
        source_identity=identity,
        tags=(
            (TAG_DEPLOYMENT, f"{prefix}-{environment}"),
            (TAG_LOCATION, location_id),
            (TAG_OPERATION, operation),
        ),
        policy=_session_policy(account, region, prefix, environment),
    )
