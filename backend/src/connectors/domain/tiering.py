"""Storage tiering settings and lifecycle rules for a connector — pure.

A connector maps the three storage tiers (``online`` / ``nearline`` / ``offline``) to
S3 storage classes and may opt into Media Lake writing lifecycle rules to its bucket
. Moving an object colder is done by tagging it
``medialake-tier=<CLASS>`` and letting one of those rules transition it; this module
builds the rules and merges them into whatever lifecycle configuration the bucket
already has, so enabling tiering never deletes a customer's own rules and disabling
it removes only ours.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .lifecycle_events import LANDING_OWNERSHIP, s3_storage_of


def _setting(record: Mapping[str, Any], declared: str, legacy: str) -> Any:
    """A declared setting from the record's ``config``, else the top-level field a record
    written before connector types declared their settings carries."""
    config = record.get("config") if isinstance(record.get("config"), Mapping) else {}
    value = config.get(declared)
    return value if value is not None else record.get(legacy)


#: The object tag a colder placement writes; the lifecycle rules filter on it.
TIER_TAG_KEY = "medialake-tier"

#: Worker commands the tier-object route accepts.
TIER_COMMANDS = frozenset({"restore_archived", "set_tier", "copy_class"})

#: The classes a user may select, and what each tier means by default.
SELECTABLE_CLASSES: tuple[str, ...] = (
    "STANDARD",
    "INTELLIGENT_TIERING",
    "STANDARD_IA",
    "ONEZONE_IA",
    "GLACIER_IR",
    "GLACIER",
    "DEEP_ARCHIVE",
)
DEFAULT_TIER_CLASSES: dict[str, str] = {
    "online": "STANDARD",
    "nearline": "GLACIER_IR",
    "offline": "DEEP_ARCHIVE",
}
#: Classes a lifecycle rule can transition TO (``STANDARD`` is never a transition target).
COLDER_CLASSES: tuple[str, ...] = (
    "INTELLIGENT_TIERING",
    "STANDARD_IA",
    "ONEZONE_IA",
    "GLACIER_IR",
    "GLACIER",
    "DEEP_ARCHIVE",
)

#: The S3 permissions tiering colder needs, by role.
PROVISIONER_LIFECYCLE_ACTIONS: tuple[str, ...] = (
    "s3:GetLifecycleConfiguration",
    "s3:PutLifecycleConfiguration",
)
WORKER_TAGGING_ACTIONS: tuple[str, ...] = ("s3:PutObjectTagging", "s3:GetObjectTagging")
WORKER_RESTORE_ACTIONS: tuple[str, ...] = ("s3:RestoreObject",)


class TieringSettingsError(ValueError):
    """A tiering block that names something that is not a tier or a class."""


@dataclass(frozen=True)
class TieringSettings:
    enabled: bool = False
    classes: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TIER_CLASSES))

    def as_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "classes": dict(self.classes)}


def tiering_settings(record: Mapping[str, Any] | None) -> TieringSettings:
    """The connector's settings with the platform defaults filled in."""
    block = dict((record or {}).get("tiering") or {})
    classes = dict(DEFAULT_TIER_CLASSES)
    for tier, value in (block.get("classes") or {}).items():
        if tier in classes and value:
            classes[tier] = str(value).upper()
    return TieringSettings(enabled=bool(block.get("enabled")), classes=classes)


def validate_tiering(block: Mapping[str, Any]) -> dict[str, Any]:
    """The stored shape of a tiering block from a settings request (raises on nonsense)."""
    enabled = bool(block.get("enabled", False))
    classes = dict(DEFAULT_TIER_CLASSES)
    for tier, value in (block.get("classes") or {}).items():
        if tier not in classes:
            raise TieringSettingsError(f"{tier!r} is not a storage tier")
        cls = str(value or "").upper()
        if cls not in SELECTABLE_CLASSES:
            raise TieringSettingsError(f"{value!r} is not a selectable storage class")
        classes[tier] = cls
    return {"enabled": enabled, "classes": classes}


# ---------------------------------------------------------------------------
# Lifecycle rules
# ---------------------------------------------------------------------------


def rule_id(resource_prefix: str, environment: str, storage_class: str) -> str:
    return f"{resource_prefix}-{environment}-tier-{storage_class}"


def rule_id_prefix(resource_prefix: str, environment: str) -> str:
    return f"{resource_prefix}-{environment}-tier-"


def tier_rule(*, resource_prefix: str, environment: str, prefix: str, storage_class: str) -> dict:
    """One rule: objects under ``prefix`` tagged ``medialake-tier=<class>`` move at day 0.

    ``Transitions.Days=0`` means "at the next lifecycle evaluation": S3 documents
    lifecycle actions as applied asynchronously, within about 48 hours.
    """
    tag = {"Key": TIER_TAG_KEY, "Value": storage_class}
    filter_: dict[str, Any] = {"And": {"Prefix": prefix, "Tags": [tag]}} if prefix else {"Tag": tag}
    return {
        "ID": rule_id(resource_prefix, environment, storage_class),
        "Status": "Enabled",
        "Filter": filter_,
        "Transitions": [{"Days": 0, "StorageClass": storage_class}],
    }


def tier_rules(*, resource_prefix: str, environment: str, prefix: str) -> list[dict]:
    """One rule per colder class, so a request may name any of them."""
    return [
        tier_rule(
            resource_prefix=resource_prefix,
            environment=environment,
            prefix=prefix,
            storage_class=cls,
        )
        for cls in COLDER_CLASSES
    ]


def is_ours(rule: Mapping[str, Any], *, resource_prefix: str, environment: str) -> bool:
    return str(rule.get("ID") or "").startswith(rule_id_prefix(resource_prefix, environment))


def merge_rules(
    existing: list[dict] | None,
    ours: list[dict],
    *,
    resource_prefix: str,
    environment: str,
) -> list[dict]:
    """``existing`` with our rules upserted by id; foreign rules kept byte-for-byte.

    Order is the customer's rules first (as read), then ours by class.
    """
    foreign = [
        dict(rule)
        for rule in (existing or [])
        if not is_ours(rule, resource_prefix=resource_prefix, environment=environment)
    ]
    return [*foreign, *ours]


def remove_rules(
    existing: list[dict] | None, *, resource_prefix: str, environment: str
) -> list[dict]:
    """``existing`` without our rules (what disabling tiering or deleting writes back)."""
    return [
        dict(rule)
        for rule in (existing or [])
        if not is_ours(rule, resource_prefix=resource_prefix, environment=environment)
    ]


def availability(record: Mapping[str, Any]) -> tuple[bool, str | None]:
    """Whether the connector may opt into Media Lake-managed lifecycle rules, and why not.

    * A managed bucket's lifecycle is the deployment's (CDK), not per connector.
    * A ``read_only`` connector's Worker may not tag objects, so a colder move could
      never be carried out.

    A cross-account connector is written through the customer's provisioning role
    (``MediaLakeTrustRole``), which gains the lifecycle grants with this feature; a
    satellite provisioned before that refuses the write, and the settings route turns the
    ``AccessDenied`` into ``TIERING_UNAVAILABLE`` naming the grant.
    """
    storage = s3_storage_of(record)
    if storage is None:
        return False, "only connectors with S3 storage store tierable objects"
    if storage.get("ownership") == LANDING_OWNERSHIP:
        return False, "a landing bucket's lifecycle is managed by Media Lake, not per connector"
    if (record.get("ownership") or record.get("bucket_ownership") or "customer") == "managed":
        return False, "a platform-managed bucket's lifecycle is defined by the deployment"
    if _setting(record, "uploadPermission", "upload_permission") != "read_write":
        return False, "the connector is read_only: its Worker lacks s3:PutObjectTagging"
    return True, None
