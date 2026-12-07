"""The one-time move of an S3 connector record onto the declared settings model.

Before connector types declared their settings, an S3 connector's record carried
them as top-level attributes in the platform's own shape (``bucket_name``,
``prefix_filter: {mode, patterns, exclude_patterns}``, ``sync_config``, ...). S3
4.0.0 declares them, and every path that runs a connector now reads the record's
``config`` and validates it against its version's declaration. A record without
``config`` therefore cannot be synced, browsed, uploaded to or upgraded.

:func:`settings_from_record` derives the declared settings from such a record, and
:data:`LEGACY_ATTRIBUTES` names the attributes removed once they are moved. The
connector provisioning worker's ``migrate-settings`` action applies it, driven by
the connector settings migration custom resource on deploy. Pure functions only:
nothing here reads AWS.

"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = [
    "LEGACY_ATTRIBUTES",
    "OWNERSHIP_VALUES",
    "SettingsNotDerivable",
    "ownership_from_record",
    "settings_from_record",
]

#: The record attributes that carried an S3 connector's settings before ``config``.
#: ``deployment_account_id`` / ``deployment_region`` stay: they say where the Worker
#: was built, which the settings do not.
LEGACY_ATTRIBUTES = (
    "bucket_name",
    "bucket_region",
    "prefix",
    "iam_role_arn",
    "upload_permission",
    "bucket_ownership",
    "prefix_filter",
    "deduplication_config",
    "processing_config",
    "sync_config",
    "tams_config",
)

#: The record's ``ownership`` values: Media Lake deployed the bucket, or a customer did.
OWNERSHIP_VALUES = ("managed", "customer")

_UPLOAD_PERMISSIONS = ("read_only", "read_write")
_DEDUP_STRATEGIES = (
    "link_and_review",
    "link_auto_accept",
    "independent_copy",
    "merge",
    "prevent",
)


class SettingsNotDerivable(ValueError):
    """The record does not say enough to derive the settings (no bucket)."""


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _patterns(value: Any) -> list[str]:
    if not isinstance(value, list | tuple):
        return []
    return [p for p in (_text(v) for v in value) if p]


def _prefix_filter(stored: Any) -> dict[str, list[str]] | None:
    """``{mode, patterns, exclude_patterns}`` as ``{include, exclude}``.

    ``whitelist`` ingested a key matching a pattern and no exclude pattern: the
    patterns are the includes. ``blacklist`` ingested every key matching no pattern:
    its patterns are excludes, beside the exclude patterns.
    """
    if not isinstance(stored, Mapping):
        return None
    patterns = _patterns(stored.get("patterns"))
    excludes = _patterns(stored.get("exclude_patterns") or stored.get("excludePatterns"))
    if stored.get("mode") == "blacklist":
        include, exclude = [], patterns + [p for p in excludes if p not in patterns]
    else:
        include, exclude = patterns, excludes
    if not (include or exclude):
        return None
    return {"include": include, "exclude": exclude}


def settings_from_record(
    item: Mapping[str, Any],
    *,
    primary_account_id: str = "",
    max_concurrency: int | None = None,
) -> dict[str, Any]:
    """The declared S3 settings a pre-declaration record describes.

    Only what the record actually set is returned: the target version's declaration
    fills its defaults when the settings are validated. ``max_concurrency`` is the cap
    the Worker's event-source mapping actually has — the record's
    ``processing_config.lambda_concurrency`` was a create-time default that reached
    the mapping only when edited, so the mapping, not the record, says what runs.

    Raises :class:`SettingsNotDerivable` when the record names no bucket.
    """
    bucket = _text(item.get("bucket_name"))
    if not bucket:
        raise SettingsNotDerivable("the record names no bucket")
    config: dict[str, Any] = {"bucketName": bucket}

    region = _text(item.get("bucket_region"))
    if region:
        config["bucketRegion"] = region
    account = _text(item.get("deployment_account_id"))
    if account and account != primary_account_id:
        config["bucketAccountId"] = account
    prefix = _text(item.get("prefix"))
    if prefix:
        config["prefix"] = prefix
    role = _text(item.get("iam_role_arn"))
    if role:
        config["iamRoleArn"] = role
    permission = _text(item.get("upload_permission"))
    if permission in _UPLOAD_PERMISSIONS:
        config["uploadPermission"] = permission

    prefix_filter = _prefix_filter(item.get("prefix_filter"))
    if prefix_filter:
        config["prefixFilter"] = prefix_filter

    dedup = item.get("deduplication_config")
    strategy = _text(dedup.get("strategy")) if isinstance(dedup, Mapping) else ""
    if strategy in _DEDUP_STRATEGIES:
        config["dedupStrategy"] = strategy

    if max_concurrency is not None:
        config["maxConcurrency"] = int(max_concurrency)

    sync = item.get("sync_config")
    schedule = ""
    if isinstance(sync, Mapping):
        schedule = _text(sync.get("full_sync_schedule") or sync.get("fullSyncSchedule"))
    if schedule:
        config["fullSyncSchedule"] = schedule
    return config


def ownership_from_record(item: Mapping[str, Any]) -> str:
    """The record's ``ownership``: what it says already, else its ``bucket_ownership``."""
    for value in (item.get("ownership"), item.get("bucket_ownership")):
        if value in OWNERSHIP_VALUES:
            return str(value)
    return "customer"
