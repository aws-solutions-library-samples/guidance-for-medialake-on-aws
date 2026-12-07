"""An S3 record written before declared settings, as the settings 4.0.0 declares."""

from __future__ import annotations

import pytest

from connectors.domain.declaration import declaration_of
from connectors.domain.settings_migration import (
    LEGACY_ATTRIBUTES,
    SettingsNotDerivable,
    ownership_from_record,
    settings_from_record,
)
from tests._support.connector_templates import template

PRIMARY = "111111111111"


def _legacy(**fields):
    """A record as main's ``create_connector`` wrote it (snake_case at every depth)."""
    return {
        "connector_id": "c-1",
        "tenant_id": "t-1",
        "connector_type": "s3",
        "bucket_name": "media-bucket",
        "bucket_region": "us-west-2",
        "upload_permission": "read_only",
        "bucket_ownership": "customer",
        "processing_config": {"lambda_concurrency": 10, "batch_size": 10},
        "sync_config": {"mode": "event_driven"},
        **fields,
    }


def test_only_what_the_record_set_is_carried_over():
    config = settings_from_record(_legacy(), primary_account_id=PRIMARY)
    # The create-time processing default never reached the Worker: not a setting.
    assert config == {
        "bucketName": "media-bucket",
        "bucketRegion": "us-west-2",
        "uploadPermission": "read_only",
    }


def test_every_setting_the_record_carried():
    config = settings_from_record(
        _legacy(
            prefix="media/",
            iam_role_arn="arn:aws:iam::222222222222:role/reader",
            deployment_account_id="222222222222",
            upload_permission="read_write",
            prefix_filter={
                "mode": "whitelist",
                "patterns": ["a/", "b/*.mov"],
                "exclude_patterns": ["a/tmp/"],
            },
            deduplication_config={"enabled": True, "strategy": "prevent"},
            sync_config={"mode": "event_driven", "full_sync_schedule": "0 3 * * ? *"},
        ),
        primary_account_id=PRIMARY,
        max_concurrency=7,
    )
    assert config == {
        "bucketName": "media-bucket",
        "bucketRegion": "us-west-2",
        "bucketAccountId": "222222222222",
        "prefix": "media/",
        "iamRoleArn": "arn:aws:iam::222222222222:role/reader",
        "uploadPermission": "read_write",
        "prefixFilter": {"include": ["a/", "b/*.mov"], "exclude": ["a/tmp/"]},
        "dedupStrategy": "prevent",
        "maxConcurrency": 7,
        "fullSyncSchedule": "0 3 * * ? *",
    }
    # And 4.0.0's declaration accepts what was derived.
    declaration_of(template("s3", "1.0.0")).validate_config(config)


def test_a_blacklist_becomes_excludes():
    config = settings_from_record(
        _legacy(
            prefix_filter={
                "mode": "blacklist",
                "patterns": ["tmp/"],
                "exclude_patterns": ["cache/", "tmp/"],
            }
        )
    )
    assert config["prefixFilter"] == {"include": [], "exclude": ["tmp/", "cache/"]}


def test_an_empty_filter_and_unknown_values_are_left_to_the_defaults():
    config = settings_from_record(
        _legacy(
            prefix_filter={"mode": "whitelist", "patterns": [], "exclude_patterns": []},
            deduplication_config={"strategy": "something-old"},
            upload_permission="sideways",
            deployment_account_id=PRIMARY,
        ),
        primary_account_id=PRIMARY,
    )
    assert "prefixFilter" not in config
    assert "dedupStrategy" not in config
    assert "uploadPermission" not in config
    # This deployment's own account is the default, not a setting.
    assert "bucketAccountId" not in config


def test_a_record_without_a_bucket_cannot_be_migrated():
    with pytest.raises(SettingsNotDerivable):
        settings_from_record(_legacy(bucket_name=""))


@pytest.mark.parametrize(
    ("record", "ownership"),
    [
        ({"ownership": "managed", "bucket_ownership": "customer"}, "managed"),
        ({"bucket_ownership": "managed"}, "managed"),
        ({"bucket_ownership": "customer"}, "customer"),
        ({}, "customer"),
    ],
)
def test_ownership(record, ownership):
    assert ownership_from_record(record) == ownership


def test_the_settings_attributes_are_the_ones_removed():
    # Where the Worker runs is not a setting, and stays on the record.
    assert "deployment_account_id" not in LEGACY_ATTRIBUTES
    assert "deployment_region" not in LEGACY_ATTRIBUTES
    assert {"bucket_name", "prefix_filter", "sync_config", "tams_config"} <= set(LEGACY_ATTRIBUTES)
