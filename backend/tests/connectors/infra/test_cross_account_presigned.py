"""Tests for cross-account pre-signed URL generation."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from connectors.infra.cross_account_presigned import (
    generate_cross_account_presigned_url,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

BUCKET_ACCOUNT = "222222222222"
BUCKET_REGION = "eu-west-1"
BUCKET_NAME = "partner-media-eu"
OBJECT_KEY = "uploads/video.mp4"
EXECUTION_ROLE_ARN = f"arn:aws:iam::{BUCKET_ACCOUNT}:role/ml-dev-MediaLakeExecutionRole"
EXTERNAL_ID = "ml-ext-tenant123-abc123"
EXPECTED_URL = (
    f"https://{BUCKET_NAME}.s3.{BUCKET_REGION}.amazonaws.com/{OBJECT_KEY}?X-Amz-Signature=abc123"
)

MOCK_CREDENTIALS = {
    "aws_access_key_id": "AKIAIOSFODNN7EXAMPLE",
    "aws_secret_access_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "aws_session_token": "FwoGZXIvYXdzEBYaDH...",
}


# ---------------------------------------------------------------------------
# Tests: generate_cross_account_presigned_url
# ---------------------------------------------------------------------------


class TestGenerateCrossAccountPresignedUrl:
    """Test pre-signed URL generation with cross-account AssumeRole."""

    @patch(
        "connectors.infra.cross_account_presigned._assume_role",
        return_value=MOCK_CREDENTIALS,
    )
    @patch("connectors.infra.cross_account_presigned.boto3")
    def test_returns_presigned_url(self, mock_boto3, mock_assume):
        """Generates and returns a pre-signed URL string."""
        s3_client = MagicMock()
        s3_client.generate_presigned_url.return_value = EXPECTED_URL
        mock_boto3.client.return_value = s3_client

        url = generate_cross_account_presigned_url(
            bucket_name=BUCKET_NAME,
            object_key=OBJECT_KEY,
            bucket_account_id=BUCKET_ACCOUNT,
            bucket_region=BUCKET_REGION,
            execution_role_arn=EXECUTION_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        assert url == EXPECTED_URL

    @patch(
        "connectors.infra.cross_account_presigned._assume_role",
        return_value=MOCK_CREDENTIALS,
    )
    @patch("connectors.infra.cross_account_presigned.boto3")
    def test_assumes_execution_role_with_external_id(self, mock_boto3, mock_assume):
        """AssumeRole is called with the execution role and external ID."""
        s3_client = MagicMock()
        s3_client.generate_presigned_url.return_value = EXPECTED_URL
        mock_boto3.client.return_value = s3_client

        generate_cross_account_presigned_url(
            bucket_name=BUCKET_NAME,
            object_key=OBJECT_KEY,
            bucket_account_id=BUCKET_ACCOUNT,
            bucket_region=BUCKET_REGION,
            execution_role_arn=EXECUTION_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        mock_assume.assert_called_once_with(
            role_arn=EXECUTION_ROLE_ARN,
            external_id=EXTERNAL_ID,
            session_name="ml-presigned-url",
            region=BUCKET_REGION,
        )

    @patch(
        "connectors.infra.cross_account_presigned._assume_role",
        return_value=MOCK_CREDENTIALS,
    )
    @patch("connectors.infra.cross_account_presigned.boto3")
    def test_uses_regional_s3_endpoint(self, mock_boto3, mock_assume):
        """S3 client is created with the bucket region."""
        s3_client = MagicMock()
        s3_client.generate_presigned_url.return_value = EXPECTED_URL
        mock_boto3.client.return_value = s3_client

        generate_cross_account_presigned_url(
            bucket_name=BUCKET_NAME,
            object_key=OBJECT_KEY,
            bucket_account_id=BUCKET_ACCOUNT,
            bucket_region=BUCKET_REGION,
            execution_role_arn=EXECUTION_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        # Verify boto3.client was called with the correct region
        call_kwargs = mock_boto3.client.call_args
        assert call_kwargs.kwargs["region_name"] == BUCKET_REGION

    @patch(
        "connectors.infra.cross_account_presigned._assume_role",
        return_value=MOCK_CREDENTIALS,
    )
    @patch("connectors.infra.cross_account_presigned.boto3")
    def test_passes_assumed_credentials_to_s3_client(self, mock_boto3, mock_assume):
        """S3 client receives the assumed-role credentials."""
        s3_client = MagicMock()
        s3_client.generate_presigned_url.return_value = EXPECTED_URL
        mock_boto3.client.return_value = s3_client

        generate_cross_account_presigned_url(
            bucket_name=BUCKET_NAME,
            object_key=OBJECT_KEY,
            bucket_account_id=BUCKET_ACCOUNT,
            bucket_region=BUCKET_REGION,
            execution_role_arn=EXECUTION_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        call_kwargs = mock_boto3.client.call_args.kwargs
        assert call_kwargs["aws_access_key_id"] == MOCK_CREDENTIALS["aws_access_key_id"]
        assert call_kwargs["aws_secret_access_key"] == MOCK_CREDENTIALS["aws_secret_access_key"]
        assert call_kwargs["aws_session_token"] == MOCK_CREDENTIALS["aws_session_token"]

    @patch(
        "connectors.infra.cross_account_presigned._assume_role",
        return_value=MOCK_CREDENTIALS,
    )
    @patch("connectors.infra.cross_account_presigned.boto3")
    def test_presigned_url_uses_get_object(self, mock_boto3, mock_assume):
        """Pre-signed URL is generated for get_object with correct params."""
        s3_client = MagicMock()
        s3_client.generate_presigned_url.return_value = EXPECTED_URL
        mock_boto3.client.return_value = s3_client

        generate_cross_account_presigned_url(
            bucket_name=BUCKET_NAME,
            object_key=OBJECT_KEY,
            bucket_account_id=BUCKET_ACCOUNT,
            bucket_region=BUCKET_REGION,
            execution_role_arn=EXECUTION_ROLE_ARN,
            external_id=EXTERNAL_ID,
        )

        s3_client.generate_presigned_url.assert_called_once_with(
            ClientMethod="get_object",
            Params={"Bucket": BUCKET_NAME, "Key": OBJECT_KEY},
            ExpiresIn=3600,
        )

    @patch(
        "connectors.infra.cross_account_presigned._assume_role",
        return_value=MOCK_CREDENTIALS,
    )
    @patch("connectors.infra.cross_account_presigned.boto3")
    def test_custom_expiry_seconds(self, mock_boto3, mock_assume):
        """Custom expiry is passed through to generate_presigned_url."""
        s3_client = MagicMock()
        s3_client.generate_presigned_url.return_value = EXPECTED_URL
        mock_boto3.client.return_value = s3_client

        generate_cross_account_presigned_url(
            bucket_name=BUCKET_NAME,
            object_key=OBJECT_KEY,
            bucket_account_id=BUCKET_ACCOUNT,
            bucket_region=BUCKET_REGION,
            execution_role_arn=EXECUTION_ROLE_ARN,
            external_id=EXTERNAL_ID,
            expiry_seconds=900,
        )

        call_args = s3_client.generate_presigned_url.call_args
        assert call_args.kwargs["ExpiresIn"] == 900
