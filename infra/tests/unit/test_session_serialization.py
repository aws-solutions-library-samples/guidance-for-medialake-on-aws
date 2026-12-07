"""Property tests for upload session serialization round-trip.

**Upload Session Round-Trip Serialization**

For any valid UploadSession object, serializing to a DynamoDB item and then
deserializing back SHALL produce an equivalent UploadSession object with all
fields matching.
"""

import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

# uploads.config reads required env vars at import time; set test defaults first.
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

from uploads.config import UPLOAD_SESSION_TTL  # noqa: E402


@dataclass
class UploadSession:
    """Upload session data model for testing."""

    upload_id: str
    user_id: str
    file_name: str
    file_size: int
    file_type: str
    s3_key: str
    is_multipart: bool
    status: str
    created_at: str
    expires_at: str
    ttl: int
    s3_upload_id: str | None = None


def serialize_session(session: UploadSession) -> dict[str, Any]:
    """Serialize UploadSession to DynamoDB item."""
    item: dict[str, Any] = {
        "uploadId": session.upload_id,
        "userId": session.user_id,
        "fileName": session.file_name,
        "fileSize": session.file_size,
        "fileType": session.file_type,
        "s3Key": session.s3_key,
        "isMultipart": session.is_multipart,
        "status": session.status,
        "createdAt": session.created_at,
        "expiresAt": session.expires_at,
        "ttl": session.ttl,
    }
    if session.s3_upload_id:
        item["s3UploadId"] = session.s3_upload_id
    return item


def deserialize_session(item: dict[str, Any]) -> UploadSession:
    """Deserialize DynamoDB item to UploadSession."""
    return UploadSession(
        upload_id=item["uploadId"],
        user_id=item["userId"],
        file_name=item["fileName"],
        file_size=int(item["fileSize"]),
        file_type=item["fileType"],
        s3_key=item["s3Key"],
        is_multipart=bool(item["isMultipart"]),
        status=item["status"],
        created_at=item["createdAt"],
        expires_at=item["expiresAt"],
        ttl=int(item["ttl"]),
        s3_upload_id=item.get("s3UploadId"),
    )


# Strategy for generating valid upload sessions
def upload_session_strategy():
    """Generate valid UploadSession objects."""
    now = datetime.now(UTC)
    expires = now + timedelta(seconds=UPLOAD_SESSION_TTL)

    return st.builds(
        UploadSession,
        upload_id=st.uuids().map(str),
        user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
        file_name=st.text(min_size=1, max_size=100),
        file_size=st.integers(min_value=1, max_value=5 * 1024 * 1024 * 1024),
        file_type=st.sampled_from(["image/jpeg", "audio/mp3", "video/mp4"]),
        s3_key=st.text(min_size=10, max_size=200),
        is_multipart=st.booleans(),
        status=st.sampled_from(["pending", "completed", "aborted"]),
        created_at=st.just(now.isoformat()),
        expires_at=st.just(expires.isoformat()),
        ttl=st.just(int(expires.timestamp())),
        s3_upload_id=st.one_of(st.none(), st.uuids().map(str)),
    )


class TestSessionSerializationProperty:
    """Upload Session Round-Trip Serialization"""

    @settings(max_examples=100)
    @given(session=upload_session_strategy())
    def test_round_trip_preserves_all_fields(self, session: UploadSession) -> None:
        """Serializing then deserializing should produce equivalent session."""
        # Serialize to DynamoDB item
        item = serialize_session(session)

        # Deserialize back to session
        restored = deserialize_session(item)

        # All fields should match
        assert restored.upload_id == session.upload_id
        assert restored.user_id == session.user_id
        assert restored.file_name == session.file_name
        assert restored.file_size == session.file_size
        assert restored.file_type == session.file_type
        assert restored.s3_key == session.s3_key
        assert restored.is_multipart == session.is_multipart
        assert restored.status == session.status
        assert restored.created_at == session.created_at
        assert restored.expires_at == session.expires_at
        assert restored.ttl == session.ttl
        assert restored.s3_upload_id == session.s3_upload_id

    @settings(max_examples=100)
    @given(session=upload_session_strategy())
    def test_serialized_item_has_required_fields(self, session: UploadSession) -> None:
        """Serialized item should have all required fields."""
        item = serialize_session(session)

        required_fields = [
            "uploadId",
            "userId",
            "fileName",
            "fileSize",
            "fileType",
            "s3Key",
            "isMultipart",
            "status",
            "createdAt",
            "expiresAt",
            "ttl",
        ]

        for field in required_fields:
            assert field in item, f"Missing required field: {field}"

    @settings(max_examples=100)
    @given(session=upload_session_strategy())
    def test_optional_s3_upload_id_handling(self, session: UploadSession) -> None:
        """s3UploadId should only be present when not None."""
        item = serialize_session(session)

        if session.s3_upload_id is None:
            assert "s3UploadId" not in item
        else:
            assert item["s3UploadId"] == session.s3_upload_id

    @settings(max_examples=100)
    @given(session=upload_session_strategy())
    def test_numeric_fields_preserve_type(self, session: UploadSession) -> None:
        """Numeric fields should preserve their type through round-trip."""
        item = serialize_session(session)
        restored = deserialize_session(item)

        assert isinstance(restored.file_size, int)
        assert isinstance(restored.ttl, int)
        assert isinstance(restored.is_multipart, bool)

    def test_multipart_session_with_upload_id(self) -> None:
        """Multipart session should preserve s3UploadId."""
        session = UploadSession(
            upload_id="test-upload-id",
            user_id="user123",
            file_name="large-video.mp4",
            file_size=500 * 1024 * 1024,
            file_type="video/mp4",
            s3_key="assets/user123/abc12345/large-video.mp4",
            is_multipart=True,
            status="pending",
            created_at="2024-01-01T00:00:00+00:00",
            expires_at="2024-01-02T00:00:00+00:00",
            ttl=1704153600,
            s3_upload_id="s3-multipart-upload-id",
        )

        item = serialize_session(session)
        restored = deserialize_session(item)

        assert restored.is_multipart is True
        assert restored.s3_upload_id == "s3-multipart-upload-id"

    def test_single_part_session_without_upload_id(self) -> None:
        """Single-part session should not have s3UploadId."""
        session = UploadSession(
            upload_id="test-upload-id",
            user_id="user123",
            file_name="small-image.jpg",
            file_size=1024,
            file_type="image/jpeg",
            s3_key="assets/user123/abc12345/small-image.jpg",
            is_multipart=False,
            status="pending",
            created_at="2024-01-01T00:00:00+00:00",
            expires_at="2024-01-02T00:00:00+00:00",
            ttl=1704153600,
            s3_upload_id=None,
        )

        item = serialize_session(session)
        restored = deserialize_session(item)

        assert restored.is_multipart is False
        assert restored.s3_upload_id is None
        assert "s3UploadId" not in item
