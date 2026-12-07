"""Pydantic request models for Upload handlers.

Provides validated request models for all upload endpoints,
replacing manual json.loads() parsing with parse_request_body().
"""

from typing import Literal

from pydantic import Field, field_validator

from shared_utilities.models import BaseRequest


class PresignedUrlRequest(BaseRequest):
    """Request body for generating a presigned upload URL.

    Used to initiate single-part or multipart uploads.
    """

    file_name: str = Field(..., min_length=1, max_length=255, description="Original file name")
    file_type: str = Field(..., min_length=1, description="MIME type of the file")
    file_size: int = Field(..., gt=0, description="File size in bytes")
    is_multipart: bool = Field(default=False, description="Force multipart upload")
    context: str | None = Field(
        default=None,
        description="Upload context (e.g. 'asset', 'scratch'); defaults to 'asset'",
    )
    metadata: dict | None = Field(
        default=None,
        description="Optional context metadata (e.g. portal/collection payload) stored on the session",
    )

    @field_validator("metadata")
    @classmethod
    def _bound_metadata(cls, value: dict | None) -> dict | None:
        """Bound client-supplied metadata: it is persisted verbatim
        on the session row, so unconstrained payloads become a storage/DoS
        vector. 32 KB serialized / 50 keys is ample for portal + collection
        intent."""
        if value is None:
            return value
        if len(value) > 50:
            raise ValueError("metadata exceeds 50 top-level keys")
        import json as _json

        if len(_json.dumps(value, default=str)) > 32 * 1024:
            raise ValueError("metadata exceeds 32KB serialized")
        return value

    destination_prefix: str | None = Field(
        default=None,
        description=(
            "Connector-targeted uploads only: the destination folder chosen by the "
            "caller, validated server-side against the connector's prefix jail"
        ),
    )


class CreateAliasRequest(BaseRequest):
    """Request body for creating an upload alias (a named, connector-hiding target)."""

    connector_id: str = Field(..., min_length=1, description="Underlying connector ID")
    destination_prefix: str = Field(
        ..., description="Destination folder inside the connector's prefix jail"
    )
    display_name: str = Field(..., min_length=1, max_length=120, description="Name end users see")
    allowed_types: list[str] = Field(
        default_factory=list,
        description="Optional MIME allow-list narrowing what the alias accepts",
    )
    max_size: int | None = Field(default=None, gt=0, description="Optional per-file size cap")


class UploadGrantRequest(BaseRequest):
    """Request body for granting/revoking upload access to a target."""

    principal_type: str = Field(..., description="'user' or 'team'")
    principal_id: str = Field(..., min_length=1, description="User id or team name")


class UploadAccessRequest(BaseRequest):
    """Request body for setting a target's upload access mode."""

    mode: Literal["open", "restricted", "closed"] = Field(
        ...,
        description=(
            "open: anyone holding uploads:create; restricted: only granted users and "
            "teams; closed: nobody"
        ),
    )


class CompleteUploadRequest(BaseRequest):
    """Request body for completing an upload.

    Finalizes single-part or multipart uploads and updates session status.
    """

    upload_id: str = Field(..., min_length=1, description="Upload session ID")
    s3_key: str = Field(..., min_length=1, description="S3 object key")
    is_multipart: bool = Field(default=False, description="Whether this is a multipart upload")
    parts: list[dict] = Field(
        default_factory=list,
        description="List of parts with partNumber and eTag (multipart only)",
    )
    e_tag: str | None = Field(default=None, description="ETag from single-part upload")


class SignPartRequest(BaseRequest):
    """Request body for signing a multipart upload part.

    Generates a presigned URL for uploading a single part.
    """

    upload_id: str = Field(..., min_length=1, description="Upload session ID")
    key: str = Field(..., min_length=1, description="S3 object key")
    part_number: int = Field(..., gt=0, description="Part number (1-indexed)")


class AbortUploadRequest(BaseRequest):
    """Request body for aborting an upload.

    Aborts multipart uploads and updates session status to 'aborted'.
    """

    upload_id: str = Field(..., min_length=1, description="Upload session ID")
    s3_key: str | None = Field(default=None, description="S3 object key (optional fallback)")


class FavoriteLocationRequest(BaseRequest):
    """Request body for adding/removing a favorite upload location."""

    target_type: str = Field(..., description="'connector' or 'alias'")
    target_id: str = Field(..., min_length=1, description="Connector or alias id")
    folder: str | None = Field(default=None, description="Destination folder within the target")
    display_name: str | None = Field(default=None, description="Optional label for the favorite")
