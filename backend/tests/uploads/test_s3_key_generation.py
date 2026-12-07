"""Property tests for S3 key generation.

**S3 Key Generation Format**

For any user ID and file name, the generated S3 key SHALL contain the 'assets'
prefix, the user ID, a unique identifier, and a sanitized version of the file
name (with / and \\ replaced).
"""

import os
import re

from hypothesis import given, settings
from hypothesis import strategies as st

# uploads.utils creates boto3 clients at import time and uploads.config reads
# required env vars; set safe test defaults first. CI may export AWS_REGION /
# AWS_DEFAULT_REGION as empty strings, so coerce (not setdefault) to a real region.
os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

from uploads.utils.s3 import generate_s3_key  # noqa: E402


class TestS3KeyGenerationProperty:
    """S3 Key Generation Format"""

    @settings(max_examples=100)
    @given(
        prefix=st.sampled_from(["assets", "uploads", "media"]),
        user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
        file_name=st.text(min_size=1, max_size=100),
    )
    def test_key_contains_prefix(self, prefix: str, user_id: str, file_name: str) -> None:
        """Generated key should start with the prefix."""
        key = generate_s3_key(prefix, user_id, file_name)
        assert key.startswith(f"{prefix}/")

    @settings(max_examples=100)
    @given(
        prefix=st.sampled_from(["assets", "uploads", "media"]),
        user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
        file_name=st.text(min_size=1, max_size=100),
    )
    def test_key_contains_user_id(self, prefix: str, user_id: str, file_name: str) -> None:
        """Generated key should contain the user ID."""
        key = generate_s3_key(prefix, user_id, file_name)
        parts = key.split("/")
        assert len(parts) >= 2
        assert parts[1] == user_id

    @settings(max_examples=100)
    @given(
        prefix=st.sampled_from(["assets", "uploads", "media"]),
        user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
        file_name=st.text(min_size=1, max_size=100),
    )
    def test_key_contains_unique_id(self, prefix: str, user_id: str, file_name: str) -> None:
        """Generated key should contain an 8-character unique ID."""
        key = generate_s3_key(prefix, user_id, file_name)
        parts = key.split("/")
        assert len(parts) >= 3
        unique_id = parts[2]
        # Should be 8 hex characters
        assert len(unique_id) == 8
        assert re.match(r"^[0-9a-f]{8}$", unique_id)

    @settings(max_examples=100)
    @given(
        prefix=st.just("assets"),
        user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
        file_name=st.text(min_size=1, max_size=100),
    )
    def test_key_sanitizes_file_name(self, prefix: str, user_id: str, file_name: str) -> None:
        """Generated key should sanitize file name (replace / and \\)."""
        key = generate_s3_key(prefix, user_id, file_name)
        parts = key.split("/")
        # The last part should be the sanitized file name
        sanitized_name = parts[-1]
        # Should not contain path separators
        assert "/" not in sanitized_name
        assert "\\" not in sanitized_name

    @settings(max_examples=100)
    @given(
        user_id=st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
            min_size=1,
            max_size=50,
        ),
    )
    def test_key_format_structure(self, user_id: str) -> None:
        """Generated key should have format: prefix/user_id/unique_id/file_name."""
        key = generate_s3_key("assets", user_id, "test.jpg")
        parts = key.split("/")
        assert len(parts) == 4
        assert parts[0] == "assets"
        assert parts[1] == user_id
        assert len(parts[2]) == 8  # unique ID
        assert parts[3] == "test.jpg"

    def test_unique_ids_are_different(self) -> None:
        """Each call should generate a different unique ID."""
        keys = [generate_s3_key("assets", "user123", "test.jpg") for _ in range(10)]
        unique_ids = [key.split("/")[2] for key in keys]
        # All unique IDs should be different
        assert len(set(unique_ids)) == 10

    def test_sanitizes_forward_slash(self) -> None:
        """Should replace forward slashes in file name."""
        key = generate_s3_key("assets", "user123", "path/to/file.jpg")
        assert key.endswith("path_to_file.jpg")

    def test_sanitizes_backslash(self) -> None:
        """Should replace backslashes in file name."""
        key = generate_s3_key("assets", "user123", "path\\to\\file.jpg")
        assert key.endswith("path_to_file.jpg")
