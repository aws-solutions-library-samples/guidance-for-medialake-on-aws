"""Connector tiering settings and lifecycle-rule merging."""

from __future__ import annotations

import pytest

from connectors.domain.tiering import (
    COLDER_CLASSES,
    TieringSettingsError,
    is_ours,
    merge_rules,
    remove_rules,
    rule_id,
    tier_rules,
    tiering_settings,
    validate_tiering,
)


def test_defaults_and_overrides():
    s = tiering_settings(None)
    assert not s.enabled and s.classes["offline"] == "DEEP_ARCHIVE"
    s = tiering_settings({"tiering": {"enabled": True, "classes": {"nearline": "standard_ia"}}})
    assert (
        s.enabled and s.classes["nearline"] == "STANDARD_IA" and s.classes["online"] == "STANDARD"
    )


def test_validate_rejects_nonsense():
    assert (
        validate_tiering({"enabled": True, "classes": {"offline": "glacier"}})["classes"]["offline"]
        == "GLACIER"
    )
    with pytest.raises(TieringSettingsError):
        validate_tiering({"classes": {"cold": "GLACIER"}})
    with pytest.raises(TieringSettingsError):
        validate_tiering({"classes": {"offline": "REDUCED_REDUNDANCY"}})


def test_one_rule_per_colder_class_filtered_on_the_tag_and_prefix():
    rules = tier_rules(resource_prefix="ml", environment="dev", prefix="masters/")
    assert [r["ID"] for r in rules] == [rule_id("ml", "dev", c) for c in COLDER_CLASSES]
    glacier = next(r for r in rules if r["ID"].endswith("GLACIER"))
    assert glacier["Filter"] == {
        "And": {"Prefix": "masters/", "Tags": [{"Key": "medialake-tier", "Value": "GLACIER"}]}
    }
    assert glacier["Transitions"] == [{"Days": 0, "StorageClass": "GLACIER"}]
    whole_bucket = tier_rules(resource_prefix="ml", environment="dev", prefix="")[0]
    assert "Tag" in whole_bucket["Filter"] and "And" not in whole_bucket["Filter"]


def test_merge_keeps_foreign_rules_byte_for_byte_and_upserts_ours():
    customer = {
        "ID": "expire-logs",
        "Status": "Enabled",
        "Filter": {"Prefix": "logs/"},
        "Expiration": {"Days": 30},
    }
    stale_ours = {"ID": rule_id("ml", "dev", "GLACIER"), "Status": "Disabled", "Filter": {}}
    ours = tier_rules(resource_prefix="ml", environment="dev", prefix="")
    merged = merge_rules([customer, stale_ours], ours, resource_prefix="ml", environment="dev")
    assert merged[0] == customer and merged[0] is not customer
    assert [r["ID"] for r in merged[1:]] == [r["ID"] for r in ours]
    assert next(r for r in merged if r["ID"] == stale_ours["ID"])["Status"] == "Enabled"
    # Another environment's rules are foreign.
    other_env = {"ID": rule_id("ml", "prod", "GLACIER")}
    assert not is_ours(other_env, resource_prefix="ml", environment="dev")
    assert remove_rules(
        [customer, stale_ours, other_env], resource_prefix="ml", environment="dev"
    ) == [customer, other_env]
