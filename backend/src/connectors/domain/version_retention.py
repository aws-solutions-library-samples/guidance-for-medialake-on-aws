"""A connector's effective version retention.

How many SOURCE versions of each asset the catalog keeps, the current one included;
derived representations follow their source version. Media Lake never deletes a
customer's S3 objects or object versions.

Resolution order:

1. The connector's own ``version_retention`` with ``mode: fixed`` -> its ``max_versions``.
2. ``mode: match_s3`` (the connector's, or the deploy default's when the connector
   inherits) -> derived from the bucket (:func:`match_s3_policy`).
3. Otherwise the deploy default (``ASSET_VERSIONS_DEFAULT_MAX``).

The result is stored on the connector as ``effective_version_retention`` with where it
came from, so the UI can say which rule is in force and the Asset Service prunes
without reading S3 configuration itself.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any


def _setting(record: Mapping[str, Any], declared: str, legacy: str) -> Any:
    """A declared setting from the record's ``config``, else the top-level field a record
    written before connector types declared their settings carries."""
    config = record.get("config") if isinstance(record.get("config"), Mapping) else {}
    value = config.get(declared)
    return value if value is not None else record.get(legacy)


#: ``source`` values of an effective policy.
SOURCE_DEPLOY_DEFAULT = "deploy_default"
SOURCE_CONNECTOR = "connector"
SOURCE_S3_LIFECYCLE = "s3_lifecycle"
SOURCE_S3_UNVERSIONED = "s3_unversioned"
SOURCE_S3_DAYS_FALLBACK = "s3_days_fallback"
SOURCE_S3_UNREADABLE = "s3_unreadable_fallback"

#: Record field holding the effective policy.
EFFECTIVE_FIELD = "effective_version_retention"


def deploy_defaults(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The deploy-wide default from ``AssetVersionsConfig.lambda_env()``."""
    env = os.environ if env is None else env

    def _int(name: str, default: int) -> int:
        try:
            return int(env.get(name, default))
        except (TypeError, ValueError):
            return default

    mode = env.get("ASSET_VERSIONS_DEFAULT_MODE") or "fixed"
    return {
        "mode": mode if mode in ("fixed", "match_s3") else "fixed",
        "max_versions": _int("ASSET_VERSIONS_DEFAULT_MAX", 10),
        "fallback_max_versions": _int("ASSET_VERSIONS_MATCH_S3_FALLBACK_MAX", 10),
    }


def _rule_applies(rule: Mapping[str, Any], prefix: str) -> bool:
    """Whether an enabled lifecycle rule's prefix covers the connector's ``prefix``.

    A rule filtered on tags or object size may cover only some objects; it still
    counts, because some of the connector's objects follow it.
    """
    if rule.get("Status") != "Enabled":
        return False
    flt = rule.get("Filter")
    if flt is None:
        rule_prefix = rule.get("Prefix") or ""
    else:
        rule_prefix = (
            flt.get("Prefix") if "Prefix" in flt else (flt.get("And") or {}).get("Prefix", "")
        ) or ""
    connector_prefix = (prefix or "").lstrip("/")
    return connector_prefix.startswith(rule_prefix) or rule_prefix.startswith(connector_prefix)


def match_s3_policy(
    *,
    versioning_status: str | None,
    lifecycle_rules: list[Mapping[str, Any]] | None,
    prefix: str | None,
    fallback_max_versions: int,
) -> dict[str, Any]:
    """The retention ``match_s3`` derives from a bucket's configuration.

    ``versioning_status`` is ``GetBucketVersioning``'s ``Status`` (absent when never
    enabled); ``lifecycle_rules`` is ``GetBucketLifecycleConfiguration``'s ``Rules``
    (``None`` when the bucket has none). Several rules covering the prefix: the
    smallest count wins, and the rule id is reported.
    """
    if versioning_status != "Enabled":
        return {
            "max_versions": 1,
            "source": SOURCE_S3_UNVERSIONED,
            "s3": {"versioning": versioning_status or "Disabled"},
        }
    counts: list[tuple[int, str]] = []
    days: list[tuple[int, str]] = []
    for rule in lifecycle_rules or []:
        if not _rule_applies(rule, prefix or ""):
            continue
        expiry = rule.get("NoncurrentVersionExpiration") or {}
        rule_id = str(rule.get("ID") or "")
        if expiry.get("NewerNoncurrentVersions") is not None:
            counts.append((int(expiry["NewerNoncurrentVersions"]) + 1, rule_id))
        elif expiry.get("NoncurrentDays") is not None:
            days.append((int(expiry["NoncurrentDays"]), rule_id))
    if counts:
        keep, rule_id = min(counts)
        s3: dict[str, Any] = {
            "versioning": "Enabled",
            "rule_id": rule_id,
            "newer_noncurrent_versions": keep - 1,
        }
        if days:
            s3["noncurrent_days"] = min(days)[0]
        return {"max_versions": keep, "source": SOURCE_S3_LIFECYCLE, "s3": s3}
    if days:
        noncurrent_days, rule_id = min(days)
        return {
            "max_versions": fallback_max_versions,
            "source": SOURCE_S3_DAYS_FALLBACK,
            "s3": {"versioning": "Enabled", "rule_id": rule_id, "noncurrent_days": noncurrent_days},
        }
    # Versioned, and nothing expires noncurrent versions: S3 keeps them all, so the
    # catalog keeps what the fallback allows.
    return {
        "max_versions": fallback_max_versions,
        "source": SOURCE_S3_DAYS_FALLBACK,
        "s3": {"versioning": "Enabled"},
    }


def read_bucket_config(s3_client: Any, bucket: str) -> tuple[str | None, list[dict] | None]:
    """``(versioning status, lifecycle rules)`` of ``bucket``; raises when unreadable."""
    status = s3_client.get_bucket_versioning(Bucket=bucket).get("Status")
    try:
        rules = s3_client.get_bucket_lifecycle_configuration(Bucket=bucket).get("Rules")
    except Exception as exc:  # noqa: BLE001 — "no lifecycle" is an error code, not an answer
        code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
        if code != "NoSuchLifecycleConfiguration":
            raise
        rules = None
    return status, rules


def effective_policy(
    connector: Mapping[str, Any],
    *,
    defaults: Mapping[str, Any] | None = None,
    s3_client: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The policy in force for ``connector``.

    ``s3_client`` is used only when ``match_s3`` applies; a bucket whose configuration
    cannot be read falls back to the fallback count with
    ``source: s3_unreadable_fallback`` rather than failing the connector.
    """
    defaults = dict(defaults or deploy_defaults())
    own = dict(connector.get("version_retention") or {})
    mode = own.get("mode") or "inherit"
    evaluated_at = (now or datetime.now(UTC)).isoformat()

    if mode == "fixed":
        return {
            "mode": "fixed",
            "max_versions": int(own.get("max_versions", defaults["max_versions"])),
            "source": SOURCE_CONNECTOR,
            "evaluated_at": evaluated_at,
        }
    resolved_mode = mode if mode == "match_s3" else defaults["mode"]
    if resolved_mode != "match_s3":
        return {
            "mode": "fixed",
            "max_versions": int(defaults["max_versions"]),
            "source": SOURCE_DEPLOY_DEFAULT,
            "evaluated_at": evaluated_at,
        }
    fallback = int(own.get("max_versions") or defaults["fallback_max_versions"])
    bucket = str(_setting(connector, "bucketName", "bucket_name") or "")
    try:
        status, rules = read_bucket_config(s3_client, bucket)
    except Exception as exc:  # noqa: BLE001 — degrade, never fail the connector
        return {
            "mode": "match_s3",
            "max_versions": fallback,
            "source": SOURCE_S3_UNREADABLE,
            "error": str(exc)[:200],
            "inherited": mode == "inherit",
            "evaluated_at": evaluated_at,
        }
    derived = match_s3_policy(
        versioning_status=status,
        lifecycle_rules=rules,
        prefix=_setting(connector, "prefix", "prefix"),
        fallback_max_versions=fallback,
    )
    return {
        "mode": "match_s3",
        **derived,
        "inherited": mode == "inherit",
        "evaluated_at": evaluated_at,
    }


def policy_changed(old: Mapping[str, Any] | None, new: Mapping[str, Any]) -> bool:
    """Whether two policies differ in anything but when they were evaluated."""
    strip = lambda p: {k: v for k, v in (p or {}).items() if k != "evaluated_at"}  # noqa: E731
    return strip(old) != strip(new)


#: Published when the retention in force changes, by whichever path noticed it (a
#: connector change, a sync, the daily probe). The audit log indexes every
#: ``media-lake.*`` event, so this is the audit record the plan asks for: a
#: bucket lifecycle edit changes what the catalog keeps without anyone touching
#: Media Lake.
RETENTION_CHANGED = "ConnectorVersionRetentionChanged"


def retention_changed_detail(
    connector: Mapping[str, Any],
    old: Mapping[str, Any] | None,
    new: Mapping[str, Any],
    *,
    trigger: str,
) -> dict[str, Any]:
    """The event detail for a retention change: what it was, what it is, and why now.

    ``trigger`` is ``connector_change``, ``sync`` or ``scheduled``.
    """
    return {
        "connector_id": connector.get("connector_id"),
        "connectorId": connector.get("connector_id"),
        "tenant_id": connector.get("tenant_id"),
        "previous": dict(old) if old else None,
        "current": dict(new),
        "trigger": trigger,
    }
