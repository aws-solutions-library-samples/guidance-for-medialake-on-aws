"""The settings each shipped connector version declares.

The connectors service validates every create, update and upgrade against these, so
their shape is pinned here for each published version on the declared model. Every
shipped template must also parse strictly, so a malformed declaration fails here, at
authoring, rather than reading as "undeclared" in a deployment.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from connectors.domain.declaration import ConfigInvalid, declaration_of

_CONNECTORS = Path(__file__).resolve().parents[4] / "extensions" / "connectors"


def _templates() -> list[Path]:
    return sorted(_CONNECTORS.glob("*/*/template.yaml"))


def _declaration(connector_type: str, version: str):
    path = _CONNECTORS / connector_type / version / "template.yaml"
    return declaration_of(yaml.safe_load(path.read_text(encoding="utf-8")), strict=True)


@pytest.mark.parametrize(
    "path", _templates(), ids=lambda p: f"{p.parent.parent.name}/{p.parent.name}"
)
def test_every_shipped_template_parses_strictly(path: Path) -> None:
    declaration_of(yaml.safe_load(path.read_text(encoding="utf-8")), strict=True)


@pytest.fixture(scope="module", params=["1.0.0"])
def s3(request):
    return _declaration("s3", request.param)


class TestS3:
    def test_it_is_on_the_declared_model(self, s3) -> None:
        assert s3.declared is True

    def test_a_bucket_alone_runs_on_the_defaults(self, s3) -> None:
        assert s3.validate_config({"bucketName": "media-bucket"}) == {
            "bucketName": "media-bucket",
            "uploadPermission": "read_only",
            "prefixFilter": {"include": [], "exclude": []},
            "dedupStrategy": "link_and_review",
        }

    def test_the_managed_intake_settings_validate(self, s3) -> None:
        """What the managed-intake seeder writes."""
        config = s3.validate_config(
            {
                "bucketName": "medialake-dev-uploads-123456789012",
                "bucketRegion": "us-east-1",
                "uploadPermission": "read_write",
                "prefixFilter": {"include": [], "exclude": ["scratch/"]},
            }
        )
        assert config["uploadPermission"] == "read_write"
        assert config["prefixFilter"]["exclude"] == ["scratch/"]

    def test_the_key_filter_is_two_lists(self, s3) -> None:
        config = s3.validate_config(
            {"bucketName": "media-bucket", "prefixFilter": {"exclude": ["*.tmp"]}}
        )
        assert config["prefixFilter"] == {"include": [], "exclude": ["*.tmp"]}
        with pytest.raises(ConfigInvalid) as caught:
            s3.validate_config(
                {"bucketName": "media-bucket", "prefixFilter": {"mode": "whitelist"}}
            )
        assert caught.value.errors[0]["path"] == "prefixFilter"

    @pytest.mark.parametrize(
        ("change", "path"),
        [
            ({"bucketName": "Not_A_Bucket"}, "bucketName"),
            ({"bucketAccountId": "12345"}, "bucketAccountId"),
            ({"iamRoleArn": "arn:aws:iam::123:user/x"}, "iamRoleArn"),
            ({"maxConcurrency": 1}, "maxConcurrency"),
            ({"dedupStrategy": "keep_both"}, "dedupStrategy"),
            ({"fullSyncSchedule": "rate(1 day)"}, "fullSyncSchedule"),
            ({"calculateChecksum": True}, ""),
        ],
    )
    def test_it_refuses(self, s3, change, path) -> None:
        with pytest.raises(ConfigInvalid) as caught:
            s3.validate_config({"bucketName": "media-bucket", **change})
        assert [e["path"] for e in caught.value.errors] == [path]

    def test_a_bucket_is_required(self, s3) -> None:
        with pytest.raises(ConfigInvalid) as caught:
            s3.validate_config({})
        assert caught.value.errors[0]["path"] == ""

    def test_a_full_sync_schedule_is_six_cron_fields(self, s3) -> None:
        config = s3.validate_config(
            {"bucketName": "media-bucket", "fullSyncSchedule": "0 3 * * ? *"}
        )
        assert config["fullSyncSchedule"] == "0 3 * * ? *"

    def test_what_is_fixed_at_create_and_what_the_worker_answers(self, s3) -> None:
        assert set(s3.immutable_parameters) == {
            "bucketName",
            "bucketRegion",
            "bucketAccountId",
            "prefix",
            "iamRoleArn",
            "uploadPermission",
            "partIngest",
        }
        assert s3.capabilities == ("browse", "sync", "upload")

    def test_the_settings_fit_the_worker_environment(self, s3) -> None:
        """Every declared setting at its longest still fits the 4 KB Lambda environment."""
        import json

        longest = s3.validate_config(
            {
                "bucketName": "b" * 63,
                "bucketRegion": "ap-southeast-1",
                "bucketAccountId": "123456789012",
                "prefix": "p" * 1024,
                "iamRoleArn": "arn:aws:iam::123456789012:role/" + "r" * 64,
                "prefixFilter": {"include": ["i" * 20] * 10, "exclude": ["e" * 20] * 10},
                "maxConcurrency": 100,
                "fullSyncSchedule": "0 3 * * ? *",
            }
        )
        assert len(json.dumps(longest, separators=(",", ":"))) < 3000


@pytest.fixture(scope="module", params=["1.0.0", "1.1.0"])
def tams(request):
    return _declaration("tams", request.param)


class TestTams:
    def test_it_is_on_the_declared_model(self, tams) -> None:
        assert tams.declared is True

    def test_it_is_a_scheduled_worker_serving_sources_and_reads(self, tams) -> None:
        assert tams.capabilities == (
            "poll",
            "sources",
            "read_range",
            "notify",
            "publish_events",
            "source_preview",
        )
        assert tams.supports("poll") and tams.supports("sources") and tams.supports("read_range")
        assert not tams.supports("sync")

    def test_the_store_is_fixed_at_create(self, tams) -> None:
        assert tams.immutable_parameters == ("integrationId",)

    def test_an_integration_alone_runs_on_the_defaults(self, tams) -> None:
        assert tams.validate_config({"integrationId": "int-1"}) == {
            "integrationId": "int-1",
            "completeAfterSeconds": 3600,
            "pollIntervalMinutes": 1,
            "createDerivedAssetSources": False,
            "ingestMode": "poll",
            "reconcileIntervalMinutes": 5,
        }

    def test_the_poll_interval_is_bounded_whole_minutes(self, tams) -> None:
        assert (
            tams.validate_config({"integrationId": "i", "pollIntervalMinutes": 30})[
                "pollIntervalMinutes"
            ]
            == 30
        )
        for bad in (0, 1441, 2.5):
            with pytest.raises(ConfigInvalid):
                tams.validate_config({"integrationId": "i", "pollIntervalMinutes": bad})

    def test_the_integration_is_what_the_provisioner_reads(self, tams) -> None:
        config = tams.validate_config({"integrationId": "int-1"})
        assert tams.integration_references(config) == ["int-1"]

    @pytest.mark.parametrize(
        ("change", "path"),
        [
            ({"completeAfterSeconds": 30}, "completeAfterSeconds"),
            ({"completeAfterSeconds": 604801}, "completeAfterSeconds"),
            ({"sources": ["a"]}, ""),
        ],
    )
    def test_it_refuses(self, tams, change, path) -> None:
        with pytest.raises(ConfigInvalid) as caught:
            tams.validate_config({"integrationId": "int-1", **change})
        assert [e["path"] for e in caught.value.errors] == [path]

    def test_an_integration_is_required(self, tams) -> None:
        with pytest.raises(ConfigInvalid):
            tams.validate_config({})


class TestTams220:
    """Creating TAMS sources for derived assets is a setting, off by default."""

    @pytest.fixture(scope="class", params=["1.0.0", "1.1.0"])
    def tams(self, request):
        return _declaration("tams", request.param)

    def test_the_switch_and_the_write_integration_stay_editable(self, tams) -> None:
        # Only the store is fixed; the role is refreshed when the integration changes.
        assert tams.immutable_parameters == ("integrationId",)

    def test_the_option_is_off_by_default(self, tams) -> None:
        assert tams.validate_config({"integrationId": "int-1"}) == {
            "integrationId": "int-1",
            "completeAfterSeconds": 3600,
            "pollIntervalMinutes": 1,
            "createDerivedAssetSources": False,
            "ingestMode": "poll",
            "reconcileIntervalMinutes": 5,
        }

    def test_the_write_integration_gets_its_own_secret_grant(self, tams) -> None:
        config = tams.validate_config(
            {
                "integrationId": "int-1",
                "createDerivedAssetSources": True,
                "writeIntegrationId": "int-write",
            }
        )
        assert tams.integration_references(config) == ["int-1", "int-write"]


class TestTams230:
    """Webhook-triggered ingest (ingestMode, poll by default) through notify."""

    @pytest.fixture(scope="class", params=["1.0.0", "1.1.0"])
    def tams(self, request):
        return _declaration("tams", request.param)

    def test_it_declares_notify(self, tams) -> None:
        assert tams.supports("notify")
        assert tams.immutable_parameters == ("integrationId",)

    def test_poll_is_the_default_mode(self, tams) -> None:
        assert tams.validate_config({"integrationId": "int-1"}) == {
            "integrationId": "int-1",
            "completeAfterSeconds": 3600,
            "ingestMode": "poll",
            "reconcileIntervalMinutes": 5,
            "pollIntervalMinutes": 1,
            "createDerivedAssetSources": False,
        }

    @pytest.mark.parametrize(
        ("change", "path"),
        [
            ({"ingestMode": "push"}, "ingestMode"),
            ({"reconcileIntervalMinutes": 0}, "reconcileIntervalMinutes"),
            ({"reconcileIntervalMinutes": 61}, "reconcileIntervalMinutes"),
            ({"reconcileIntervalMinutes": 2.5}, "reconcileIntervalMinutes"),
        ],
    )
    def test_it_refuses(self, tams, change, path) -> None:
        with pytest.raises(ConfigInvalid) as caught:
            tams.validate_config({"integrationId": "int-1", **change})
        assert [e["path"] for e in caught.value.errors] == [path]

    def test_each_interval_is_shown_in_its_own_mode(self, tams) -> None:
        wire = {p["name"]: p for p in tams.as_wire()["parameters"]}
        assert wire["pollIntervalMinutes"]["visible_when"] == {
            "field": "ingestMode",
            "equals": "poll",
        }
        assert wire["reconcileIntervalMinutes"]["visible_when"] == {
            "field": "ingestMode",
            "equals": "webhook",
        }
        # Both features use the write integration, so it is always shown.
        assert "visible_when" not in wire["writeIntegrationId"]
        assert wire["writeIntegrationId"]["required"] is False

    def test_the_write_integration_is_checked_once_per_purpose(self, tams) -> None:
        write, webhook = tams.integration_checks
        assert (write.purpose, write.required_when) == (
            "write",
            ("createDerivedAssetSources", True),
        )
        assert (webhook.purpose, webhook.required_when) == ("webhook", ("ingestMode", "webhook"))
        for check in (write, webhook):
            assert check.parameter == "writeIntegrationId"
            assert check.error_code == "WRITE_INTEGRATION_INVALID"
            assert check.distinct_from == "integrationId"
            assert check.same_endpoint_as == "integrationId"
