"""The shipped type definition against the platform's own reader, and the settings rules."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import config as cfg
import pytest
import yaml
from shared_utilities.copy_worker.settings import ConfigError

VERSION_ROOT = Path(__file__).resolve().parents[1]
BACKEND_SRC = VERSION_ROOT.parents[3] / "backend" / "src"


@pytest.fixture(scope="module")
def declaration():
    sys.path.insert(0, str(BACKEND_SRC))
    from connectors.domain.declaration import declaration_of

    template = yaml.safe_load((VERSION_ROOT / "template.yaml").read_text(encoding="utf-8"))
    return declaration_of(template, strict=True)


def test_the_template_parses_with_the_strict_reader(declaration):
    assert [f.name for f in declaration.functions] == ["copy", "report"]
    assert declaration.supports("setup") and declaration.supports("notify")


def test_the_capabilities_are_the_designs_six(declaration):
    template = yaml.safe_load((VERSION_ROOT / "template.yaml").read_text(encoding="utf-8"))
    assert template["capabilities"] == ["poll", "notify", "sync", "cleanup", "stats", "setup"]


def test_the_landing_bucket_ingests_with_the_published_s3_package(declaration):
    assert declaration.landing_bucket.ingest_connector == "s3"
    assert declaration.landing_bucket.ingest_version == "1.1.0"
    assert (VERSION_ROOT.parent.parent / "s3" / "1.1.0" / "template.yaml").is_file()


def test_the_source_storage_names_the_bucket_and_the_project(declaration):
    storage = declaration.source_storage
    assert (storage.provider, storage.bucket, storage.account) == (
        "gcs",
        "sourceBucket",
        "projectId",
    )
    resolved = storage.resolve({"sourceBucket": "media", "projectId": "proj"})
    assert resolved["provider"] == "gcs" and resolved["bucket"] == "media"


def test_the_setup_hands_the_customer_six_values_in_one_packed_value(declaration):
    setup = declaration.setup
    assert (setup.kind, setup.path, setup.pack) == ("git", "customer/", "medialake_setup")
    assert [(v.name, v.source) for v in setup.values] == [
        ("aws_account_id", "aws_account_id"),
        ("aws_role_name", "role_name"),
        ("endpoint_url", "endpoint_url"),
        ("bucket_name", "setting:sourceBucket"),
        ("connector_short_id", "connector_short_id"),
        ("project_id", "setting:projectId"),
    ]
    assert not setup.secrets and not setup.outputs  # sign-in is keyless: nothing is secret


def test_the_webhook_profile_and_its_context(declaration):
    webhook = declaration.webhook
    assert webhook.profile == "gcs_pubsub"
    assert dict(webhook.context) == {
        "audience": "{endpoint_url}",
        "sender": "medialake-push-{connector_short_id}@{setting:projectId}.iam.gserviceaccount.com",
    }


def test_the_settings_that_cannot_change_after_create(declaration):
    template = yaml.safe_load((VERSION_ROOT / "template.yaml").read_text(encoding="utf-8"))
    assert template["immutable_parameters"] == ["projectId", "projectNumber", "sourceBucket"]


def test_the_platform_accepts_the_default_settings_and_refuses_a_bad_bucket(declaration):
    good = {
        "projectId": "my-media-project",
        "projectNumber": "123456789012",
        "sourceBucket": "media",
    }
    checked = declaration.validate_config(good)
    assert checked["fullSyncSchedule"] == "daily" and checked["maxCopyRuns"] == 8
    assert checked["onSourceDelete"] == "keep" and checked["dedupStrategy"] == "link_and_review"
    for bad in (
        {**good, "projectId": "Bad_ID"},
        {**good, "projectNumber": "12ab"},
        {**good, "sourceBucket": "ab"},
        {**good, "onSourceDelete": "purge"},
        {**good, "maxCopyRuns": 1},
        {k: v for k, v in good.items() if k != "projectId"},
    ):
        with pytest.raises(Exception):  # noqa: B017,PT011 - the platform's own ConfigInvalid
            declaration.validate_config(bad)


def test_the_release_record_and_the_build_files_ship(declaration):
    release = yaml.safe_load((VERSION_ROOT / "release.yaml").read_text(encoding="utf-8"))
    assert release["api_version"] == "medialake.release/v1" and release["breaking"] is False
    for name in ("build.sh", "conftest.py", "src/handler.py", "src/copy_handler.py"):
        assert (VERSION_ROOT / name).is_file()


# ---------------------------------------------------------------- the worker's own settings


GOOD = {"projectId": "my-media-project", "projectNumber": "123456789012", "sourceBucket": "media-1"}


def test_the_worker_reads_what_the_platform_validated():
    config = cfg.load(json.dumps({**GOOD, "include": ["raw/"], "maxCopyRuns": 4}))
    assert config.project_id == "my-media-project" and config.project_number == "123456789012"
    assert config.settings.source == "media-1" and config.settings.include == ("raw/",)
    assert config.settings.max_copy_runs == 4 and config.settings.full_sync_schedule == "daily"


@pytest.mark.parametrize(
    "bad",
    [
        {**GOOD, "projectId": "X"},
        {**GOOD, "projectNumber": "abc"},
        {**GOOD, "sourceBucket": "Bad Bucket"},
        {**GOOD, "fullSyncSchedule": "hourly"},
        {k: v for k, v in GOOD.items() if k != "sourceBucket"},
    ],
)
def test_a_setting_the_template_would_refuse_stops_the_worker(bad):
    with pytest.raises(ConfigError):
        cfg.load(json.dumps(bad))


def test_the_short_id_is_the_first_eight_characters_of_the_connector_id():
    assert cfg.short_id("0a1b2c3d-1111-2222-3333-444455556666") == "0a1b2c3d"
