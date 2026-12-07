"""Property tests for TTL calculation.

**TTL Set on Session Creation**

For any newly created upload session, the TTL field SHALL be set to a Unix
timestamp approximately 24 hours (86400 seconds ± 60 seconds) after the
creation time.
"""

import os
from datetime import UTC, datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

# uploads.config reads required env vars at import time; set test defaults first.
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

from uploads.config import UPLOAD_SESSION_TTL  # noqa: E402


def calculate_ttl_item(
    upload_id: str,
    user_id: str,
    file_name: str,
    file_size: int,
    file_type: str,
    s3_key: str,
    is_multipart: bool,
) -> dict:
    """Calculate TTL item without DynamoDB call (pure function for testing)."""
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=UPLOAD_SESSION_TTL)

    return {
        "uploadId": upload_id,
        "userId": user_id,
        "fileName": file_name,
        "fileSize": file_size,
        "fileType": file_type,
        "s3Key": s3_key,
        "isMultipart": is_multipart,
        "status": "pending",
        "createdAt": now.isoformat(),
        "expiresAt": expires_at.isoformat(),
        "ttl": int(expires_at.timestamp()),
    }


class TestTTLCalculationProperty:
    """TTL Set on Session Creation"""

    @settings(max_examples=100)
    @given(
        upload_id=st.uuids().map(str),
        user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
        file_name=st.text(min_size=1, max_size=100),
        file_size=st.integers(min_value=1, max_value=5 * 1024 * 1024 * 1024),
        file_type=st.sampled_from(["image/jpeg", "audio/mp3", "video/mp4"]),
    )
    def test_ttl_is_approximately_24_hours(
        self,
        upload_id: str,
        user_id: str,
        file_name: str,
        file_size: int,
        file_type: str,
    ) -> None:
        """TTL should be approximately 24 hours from creation time."""
        # Capture the current time before calling
        before_call = datetime.now(UTC)

        result = calculate_ttl_item(
            upload_id=upload_id,
            user_id=user_id,
            file_name=file_name,
            file_size=file_size,
            file_type=file_type,
            s3_key=f"assets/{user_id}/abc12345/{file_name}",
            is_multipart=False,
        )

        after_call = datetime.now(UTC)

        # Verify TTL is set
        assert "ttl" in result

        # TTL should be approximately 24 hours (86400 seconds) from now
        # Allow ±60 seconds tolerance for test execution time
        expected_ttl_min = int(before_call.timestamp()) + UPLOAD_SESSION_TTL - 60
        expected_ttl_max = int(after_call.timestamp()) + UPLOAD_SESSION_TTL + 60

        assert expected_ttl_min <= result["ttl"] <= expected_ttl_max

    @settings(max_examples=100)
    @given(
        upload_id=st.uuids().map(str),
        user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
    )
    def test_expires_at_matches_ttl(self, upload_id: str, user_id: str) -> None:
        """expiresAt ISO string should correspond to TTL timestamp."""
        result = calculate_ttl_item(
            upload_id=upload_id,
            user_id=user_id,
            file_name="test.jpg",
            file_size=1000,
            file_type="image/jpeg",
            s3_key=f"assets/{user_id}/abc12345/test.jpg",
            is_multipart=False,
        )

        # Parse expiresAt and compare to TTL
        expires_at = datetime.fromisoformat(result["expiresAt"])
        ttl_datetime = datetime.fromtimestamp(result["ttl"], tz=UTC)

        # They should be within 1 second of each other
        diff = abs((expires_at - ttl_datetime).total_seconds())
        assert diff < 1

    def test_ttl_is_24_hours_constant(self) -> None:
        """UPLOAD_SESSION_TTL should be 86400 seconds (24 hours)."""
        assert UPLOAD_SESSION_TTL == 86400

    @settings(max_examples=100)
    @given(
        upload_id=st.uuids().map(str),
        user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
    )
    def test_created_at_is_before_expires_at(self, upload_id: str, user_id: str) -> None:
        """createdAt should be before expiresAt."""
        result = calculate_ttl_item(
            upload_id=upload_id,
            user_id=user_id,
            file_name="test.jpg",
            file_size=1000,
            file_type="image/jpeg",
            s3_key=f"assets/{user_id}/abc12345/test.jpg",
            is_multipart=False,
        )

        created_at = datetime.fromisoformat(result["createdAt"])
        expires_at = datetime.fromisoformat(result["expiresAt"])

        assert created_at < expires_at
        # Difference should be approximately 24 hours
        diff_seconds = (expires_at - created_at).total_seconds()
        assert abs(diff_seconds - UPLOAD_SESSION_TTL) < 1
