"""S3ExplorerGateway — S3 access for the Explorer."""

from __future__ import annotations

from unittest.mock import MagicMock

from connectors.api.explorer_gateway import S3ExplorerGateway

_CONNECTOR = {
    "connector_id": "c1",
    "config": {"bucketName": "my-bucket", "bucketRegion": "us-east-1"},
}


class TestListObjects:
    def test_lists_with_delimiter_prefix_and_token(self):
        s3 = MagicMock()
        s3.list_objects_v2.return_value = {"Contents": [], "CommonPrefixes": []}
        gw = S3ExplorerGateway(s3_client=s3)

        gw.list_objects(_CONNECTOR, prefix="media/", token="tok", max_keys=50)

        kwargs = s3.list_objects_v2.call_args.kwargs
        assert kwargs["Bucket"] == "my-bucket"
        assert kwargs["Prefix"] == "media/"
        assert kwargs["Delimiter"] == "/"
        assert kwargs["ContinuationToken"] == "tok"
        assert kwargs["MaxKeys"] == 50

    def test_folders_only_strips_objects(self):
        s3 = MagicMock()
        s3.list_objects_v2.return_value = {
            "Contents": [{"Key": "media/a.mp4"}],
            "CommonPrefixes": [{"Prefix": "media/x/"}],
        }
        gw = S3ExplorerGateway(s3_client=s3)
        resp = gw.list_objects(_CONNECTOR, prefix="media/", folders_only=True)
        assert resp["Contents"] == []
        assert resp["CommonPrefixes"] == [{"Prefix": "media/x/"}]

    def test_max_keys_clamped(self):
        s3 = MagicMock()
        s3.list_objects_v2.return_value = {}
        gw = S3ExplorerGateway(s3_client=s3)
        gw.list_objects(_CONNECTOR, max_keys=99999)
        assert s3.list_objects_v2.call_args.kwargs["MaxKeys"] == 1000


class TestCreateFolder:
    def test_puts_zero_byte_object_with_trailing_slash(self):
        s3 = MagicMock()
        gw = S3ExplorerGateway(s3_client=s3)
        gw.create_folder(_CONNECTOR, "media/new")
        kwargs = s3.put_object.call_args.kwargs
        assert kwargs["Key"] == "media/new/"
        assert kwargs["Body"] == b""

    def test_does_not_double_slash(self):
        s3 = MagicMock()
        gw = S3ExplorerGateway(s3_client=s3)
        gw.create_folder(_CONNECTOR, "media/new/")
        assert s3.put_object.call_args.kwargs["Key"] == "media/new/"


class TestClientFor:
    def test_injected_client_wins(self):
        s3 = MagicMock()
        gw = S3ExplorerGateway(s3_client=s3)
        assert gw.client_for(_CONNECTOR) is s3

    def test_cross_account_assumes_role_with_external_id(self):
        sts = MagicMock()
        sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "AK",
                "SecretAccessKey": "SK",
                "SessionToken": "TK",
            }
        }
        # No injected s3 → will build one; patch boto3.client via the sts path only.
        gw = S3ExplorerGateway(sts_client=sts)
        connector = {
            **_CONNECTOR,
            "config": {**_CONNECTOR["config"], "iamRoleArn": "arn:aws:iam::123:role/r"},
            "external_id": "ext-1",
        }
        # client_for builds a real boto3 s3 client after assume_role; assert the assume_role call.
        try:
            gw.client_for(connector)
        except Exception:
            pass
        kwargs = sts.assume_role.call_args.kwargs
        assert kwargs["RoleArn"] == "arn:aws:iam::123:role/r"
        assert kwargs["ExternalId"] == "ext-1"
