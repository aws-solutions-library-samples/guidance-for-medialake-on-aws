"""Storage tiering on connectors: Worker grants, lifecycle-rule merge, settings route."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from connectors.api.provisioner import ConnectorProvisioner

OURS_PREFIX = "ml-dev-tier-"


@pytest.fixture
def mock_iam():
    iam = MagicMock()
    arn = "arn:aws:iam::123456789012:role/ml-dev-connector-abc12345-role"
    iam.create_role.return_value = {"Role": {"Arn": arn}}
    iam.get_role.return_value = {"Role": {"Arn": arn}}
    iam.exceptions.EntityAlreadyExistsException = type(
        "EntityAlreadyExistsException", (Exception,), {}
    )
    return iam


@pytest.fixture
def provisioner(mock_iam, monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    with patch("connectors.api.provisioner.time.sleep"):
        yield ConnectorProvisioner(
            region="us-east-1", account_id="123456789012", iam_client=mock_iam
        )


def _role_statements(mock_iam) -> list[dict]:
    return json.loads(mock_iam.put_role_policy.call_args.kwargs["PolicyDocument"])["Statement"]


def _create_role(provisioner, **kwargs):
    defaults = {
        "connector_id": "abc12345-0000",
        "tenant_id": "t-1",
        "bucket_name": "customer-bucket",
        "queue_arn": "arn:aws:sqs:us-east-1:123:q",
        "dlq_t1_arn": "arn:aws:sqs:us-east-1:123:dlq",
        "event_bus_name": "bus",
    }
    defaults.update(kwargs)
    return provisioner._create_connector_role(**defaults)


class TestWorkerGrants:
    def test_every_connector_may_restore_its_own_prefix(self, provisioner, mock_iam):
        _create_role(provisioner, prefix="media/")
        statements = {s["Sid"]: s for s in _role_statements(mock_iam)}
        assert statements["S3Retrieve"]["Action"] == ["s3:RestoreObject"]
        assert statements["S3Retrieve"]["Resource"] == ["arn:aws:s3:::customer-bucket/media/*"]

    def test_read_only_may_not_tag(self, provisioner, mock_iam):
        _create_role(provisioner)
        actions = {a for s in _role_statements(mock_iam) for a in s["Action"]}
        assert "s3:PutObjectTagging" not in actions and "s3:RestoreObject" in actions


def _s3(rules=None, missing=False):
    s3 = MagicMock()
    if missing:
        s3.get_bucket_lifecycle_configuration.side_effect = ClientError(
            {"Error": {"Code": "NoSuchLifecycleConfiguration"}}, "GetBucketLifecycleConfiguration"
        )
    else:
        s3.get_bucket_lifecycle_configuration.return_value = {"Rules": list(rules or [])}
    return s3


@pytest.fixture
def prov(monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    with patch("connectors.api.provisioner.time.sleep"):
        yield ConnectorProvisioner(region="us-east-1", account_id="123456789012")


class TestLifecycleRules:
    def test_rules_are_merged_with_the_customers_and_scoped_to_the_prefix(self, prov):
        theirs = {
            "ID": "expire-logs",
            "Status": "Enabled",
            "Filter": {"Prefix": "logs/"},
            "Expiration": {"Days": 30},
        }
        s3 = _s3([theirs, {"ID": OURS_PREFIX + "GLACIER", "Status": "Disabled"}])
        prov._s3 = s3

        ids = prov.provision_tier_lifecycle_rules("conn-1", "b", "masters/")

        written = s3.put_bucket_lifecycle_configuration.call_args.kwargs["LifecycleConfiguration"][
            "Rules"
        ]
        assert written[0] == theirs
        assert [r["ID"] for r in written[1:]] == ids
        assert all(r["ID"].startswith(OURS_PREFIX) for r in written[1:])
        glacier = next(r for r in written if r["ID"] == OURS_PREFIX + "GLACIER")
        assert glacier["Status"] == "Enabled"
        assert glacier["Filter"]["And"]["Prefix"] == "masters/"
        assert glacier["Filter"]["And"]["Tags"] == [{"Key": "medialake-tier", "Value": "GLACIER"}]
        assert glacier["Transitions"] == [{"Days": 0, "StorageClass": "GLACIER"}]

    def test_a_bucket_without_lifecycle_gets_only_ours(self, prov):
        s3 = _s3(missing=True)
        prov._s3 = s3
        ids = prov.provision_tier_lifecycle_rules("conn-1", "b", None)
        written = s3.put_bucket_lifecycle_configuration.call_args.kwargs["LifecycleConfiguration"][
            "Rules"
        ]
        assert [r["ID"] for r in written] == ids and "Tag" in written[0]["Filter"]

    def test_a_refused_write_raises_for_the_route_to_name_the_grant(self, prov):
        s3 = _s3([])
        s3.put_bucket_lifecycle_configuration.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied"}}, "PutBucketLifecycleConfiguration"
        )
        prov._s3 = s3
        with pytest.raises(ClientError):
            prov.provision_tier_lifecycle_rules("conn-1", "b", None)

    def test_removal_keeps_foreign_rules_and_deletes_only_when_ours_were_alone(self, prov):
        theirs = {"ID": "expire-logs", "Status": "Enabled"}
        s3 = _s3([theirs, {"ID": OURS_PREFIX + "GLACIER"}, {"ID": "ml-prod-tier-GLACIER"}])
        prov._s3 = s3
        prov.remove_tier_lifecycle_rules("conn-1", "b")
        written = s3.put_bucket_lifecycle_configuration.call_args.kwargs["LifecycleConfiguration"][
            "Rules"
        ]
        assert written == [theirs, {"ID": "ml-prod-tier-GLACIER"}]
        s3.delete_bucket_lifecycle.assert_not_called()

        alone = _s3([{"ID": OURS_PREFIX + "GLACIER"}])
        prov._s3 = alone
        prov.remove_tier_lifecycle_rules("conn-1", "b")
        alone.delete_bucket_lifecycle.assert_called_once_with(Bucket="b")
        alone.put_bucket_lifecycle_configuration.assert_not_called()

    def test_nothing_of_ours_means_no_write(self, prov):
        s3 = _s3([{"ID": "expire-logs"}])
        prov._s3 = s3
        prov.remove_tier_lifecycle_rules("conn-1", "b")
        s3.put_bucket_lifecycle_configuration.assert_not_called()
        s3.delete_bucket_lifecycle.assert_not_called()


class TestAvailability:
    @pytest.mark.parametrize(
        ("record", "available", "needle"),
        [
            ({"config": {"bucketName": "b", "uploadPermission": "read_write"}}, True, None),
            ({"config": {"bucketName": "b", "uploadPermission": "read_only"}}, False, "read_only"),
            (
                {
                    "config": {"bucketName": "b", "uploadPermission": "read_write"},
                    "ownership": "managed",
                },
                False,
                "managed",
            ),
            # Cross-account: the trust role carries the lifecycle grants now; an older
            # satellite is found out by the write, not refused up front.
            (
                {
                    "config": {"bucketName": "b", "uploadPermission": "read_write"},
                    "satellite_mode": True,
                },
                True,
                None,
            ),
            ({"connector_type": "tams"}, False, "S3"),
            # No bucket of any kind: nothing to tier, whatever the type is called.
            ({"config": {"uploadPermission": "read_write"}}, False, "S3 storage"),
            # A landing bucket is Media Lake's own, and refused by its ownership.
            (
                {
                    "landing_bucket_name": "ml2-dev-connector-11111111-xabcdef0",
                    "landing_bucket_region": "us-east-1",
                    "config": {"uploadPermission": "read_write"},
                },
                False,
                "landing bucket",
            ),
            (
                {
                    "landing_bucket_name": "ml2-dev-connector-11111111-xabcdef0",
                    "landing_bucket_region": "us-east-1",
                    "config": {"uploadPermission": "read_only"},
                },
                False,
                "landing bucket",
            ),
        ],
    )
    def test_reasons(self, record, available, needle):
        from connectors.domain.tiering import availability

        ok, reason = availability(record)
        assert ok is available
        if needle:
            assert needle in reason


def test_the_lifecycle_event_carries_the_tiering_block():
    from connectors.domain.lifecycle_events import UPDATED, connector_event_detail

    record = {
        "connector_id": "c1",
        "tenant_id": "t1",
        "config_rev": 2,
        "bucket_name": "b",
        "tiering": {"enabled": True, "classes": {"offline": "GLACIER"}},
    }
    detail = connector_event_detail(UPDATED, record, performed_by="u")
    assert detail["tiering"] == {"enabled": True, "classes": {"offline": "GLACIER"}}
    assert json.dumps(detail)
