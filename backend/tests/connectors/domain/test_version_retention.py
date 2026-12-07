"""Effective version retention."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

_ROOT = Path(__file__).resolve().parents[3] / "src" / "connectors"
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from domain.version_retention import (  # noqa: E402
    SOURCE_CONNECTOR,
    SOURCE_DEPLOY_DEFAULT,
    SOURCE_S3_DAYS_FALLBACK,
    SOURCE_S3_LIFECYCLE,
    SOURCE_S3_UNREADABLE,
    SOURCE_S3_UNVERSIONED,
    deploy_defaults,
    effective_policy,
    match_s3_policy,
    policy_changed,
)

NOW = datetime(2026, 11, 16, tzinfo=UTC)
DEFAULTS = {"mode": "fixed", "max_versions": 10, "fallback_max_versions": 10}


def _s3(status="Enabled", rules=None, lifecycle_error=None):
    client = MagicMock()
    client.get_bucket_versioning.return_value = {"Status": status} if status else {}
    if lifecycle_error:
        err = Exception(lifecycle_error)
        err.response = {"Error": {"Code": lifecycle_error}}
        client.get_bucket_lifecycle_configuration.side_effect = err
    else:
        client.get_bucket_lifecycle_configuration.return_value = {"Rules": rules or []}
    return client


def _rule(rule_id="r", prefix="", newer=None, days=None, status="Enabled"):
    expiry = {}
    if newer is not None:
        expiry["NewerNoncurrentVersions"] = newer
    if days is not None:
        expiry["NoncurrentDays"] = days
    return {
        "ID": rule_id,
        "Status": status,
        "Filter": {"Prefix": prefix},
        "NoncurrentVersionExpiration": expiry,
    }


def test_the_deploy_default_keeps_ten():
    assert deploy_defaults({}) == DEFAULTS


def test_inherit_uses_the_deploy_default():
    p = effective_policy({"config": {"bucketName": "b"}}, defaults=DEFAULTS, now=NOW)
    assert (p["max_versions"], p["source"]) == (10, SOURCE_DEPLOY_DEFAULT)


def test_a_connector_fixed_count_wins():
    p = effective_policy(
        {"version_retention": {"mode": "fixed", "max_versions": 3}}, defaults=DEFAULTS, now=NOW
    )
    assert (p["max_versions"], p["source"]) == (3, SOURCE_CONNECTOR)


def test_match_s3_on_an_unversioned_bucket_keeps_one():
    p = effective_policy(
        {"config": {"bucketName": "b"}, "version_retention": {"mode": "match_s3"}},
        defaults=DEFAULTS,
        s3_client=_s3(status=None),
        now=NOW,
    )
    assert (p["max_versions"], p["source"]) == (1, SOURCE_S3_UNVERSIONED)


def test_match_s3_follows_newer_noncurrent_versions():
    p = effective_policy(
        {
            "config": {"bucketName": "b", "prefix": "media/"},
            "version_retention": {"mode": "match_s3"},
        },
        defaults=DEFAULTS,
        s3_client=_s3(rules=[_rule("keep-4", "media/", newer=4), _rule("other", "logs/", newer=1)]),
        now=NOW,
    )
    assert (p["max_versions"], p["source"]) == (5, SOURCE_S3_LIFECYCLE)
    assert p["s3"]["rule_id"] == "keep-4"


def test_match_s3_takes_the_smallest_count_of_overlapping_rules():
    out = match_s3_policy(
        versioning_status="Enabled",
        lifecycle_rules=[_rule("a", "", newer=9), _rule("b", "media/", newer=2)],
        prefix="media/clips/",
        fallback_max_versions=10,
    )
    assert (out["max_versions"], out["s3"]["rule_id"]) == (3, "b")


def test_a_disabled_rule_is_ignored():
    out = match_s3_policy(
        versioning_status="Enabled",
        lifecycle_rules=[_rule("a", newer=1, status="Disabled")],
        prefix="",
        fallback_max_versions=7,
    )
    assert (out["max_versions"], out["source"]) == (7, SOURCE_S3_DAYS_FALLBACK)


def test_a_days_only_rule_uses_the_fallback_and_says_so():
    p = effective_policy(
        {
            "config": {"bucketName": "b"},
            "version_retention": {"mode": "match_s3", "max_versions": 6},
        },
        defaults=DEFAULTS,
        s3_client=_s3(rules=[_rule("thirty", days=30)]),
        now=NOW,
    )
    assert (p["max_versions"], p["source"]) == (6, SOURCE_S3_DAYS_FALLBACK)
    assert p["s3"]["noncurrent_days"] == 30


def test_no_lifecycle_at_all_is_not_an_error():
    p = effective_policy(
        {"config": {"bucketName": "b"}, "version_retention": {"mode": "match_s3"}},
        defaults=DEFAULTS,
        s3_client=_s3(lifecycle_error="NoSuchLifecycleConfiguration"),
        now=NOW,
    )
    assert p["source"] == SOURCE_S3_DAYS_FALLBACK


def test_an_unreadable_bucket_degrades_to_the_fallback():
    p = effective_policy(
        {"config": {"bucketName": "b"}, "version_retention": {"mode": "match_s3"}},
        defaults=DEFAULTS,
        s3_client=_s3(lifecycle_error="AccessDenied"),
        now=NOW,
    )
    assert (p["max_versions"], p["source"]) == (10, SOURCE_S3_UNREADABLE)


def test_inherit_follows_a_match_s3_deploy_default():
    p = effective_policy(
        {"config": {"bucketName": "b"}},
        defaults={**DEFAULTS, "mode": "match_s3"},
        s3_client=_s3(rules=[_rule(newer=2)]),
        now=NOW,
    )
    assert (p["max_versions"], p["inherited"]) == (3, True)


def test_only_the_evaluation_time_is_not_a_change():
    a = {"max_versions": 3, "source": "s3_lifecycle", "evaluated_at": "x"}
    assert not policy_changed(a, {**a, "evaluated_at": "y"})
    assert policy_changed(a, {**a, "max_versions": 4})
