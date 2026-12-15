"""The S3 event record as the worker models it."""

from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


class S3Bucket(BaseModel):
    name: str = Field(..., min_length=1)
    arn: str | None = Field(default=None)


class S3Object(BaseModel):
    """``detail.object`` of an S3 EventBridge event.

    EventBridge spells the fields ``etag`` and ``version-id``
    (https://docs.aws.amazon.com/AmazonS3/latest/userguide/ev-events.html). 3.5.0 and
    earlier declared ``eTag`` / ``versionId`` only, so both were silently dropped and
    no object version ever reached the catalog.
    The internal names are still accepted.
    """

    model_config = ConfigDict(populate_by_name=True)

    key: str = Field(..., min_length=1)
    size: int | None = Field(default=None, ge=0)
    eTag: str | None = Field(default=None, validation_alias=AliasChoices("eTag", "etag"))
    versionId: str | None = Field(
        default=None, validation_alias=AliasChoices("versionId", "version-id")
    )
    sequencer: str | None = Field(default=None)
    # Multipart-upload identity. S3 sends it in the detail's
    # ``multipart-upload-event-data`` block (part events, the abort, and the
    # CompleteMultipartUpload ``Object Created``); ``record_handler`` copies it into
    # the object block in EventBridge's kebab-case, so both spellings are accepted.
    uploadId: str | None = Field(
        default=None, validation_alias=AliasChoices("uploadId", "upload-id")
    )
    partNumber: int | None = Field(
        default=None, ge=1, le=10000, validation_alias=AliasChoices("partNumber", "part-number")
    )
    partSize: int | None = Field(
        default=None, ge=0, validation_alias=AliasChoices("partSize", "part-size")
    )
    partETag: str | None = Field(
        default=None, validation_alias=AliasChoices("partETag", "part-etag")
    )

    # No key decoding: the only producer is an EventBridge S3 event, whose
    # ``detail.object.key`` is NOT URL-encoded. Decoding it would turn ``a+b.png`` into
    # ``a b.png`` and ``100%25.png`` into ``100%.png``.

    @field_validator("versionId", mode="before")
    @classmethod
    def unversioned_is_none(cls, v: str | None) -> str | None:
        """An unversioned bucket reports ``"null"`` (or nothing): no object version."""
        return None if v in (None, "", "null") else v

    @field_validator("eTag", mode="before")
    @classmethod
    def strip_quotes(cls, v: str | None) -> str | None:
        return v.strip('"') if isinstance(v, str) else v


class S3EventRecord(BaseModel):
    eventVersion: str = Field(default="2.1")
    eventSource: str = Field(default="aws:s3")
    awsRegion: str
    eventTime: str
    eventName: str
    s3: dict[str, Any]
    #: ``detail.deletion-type``: ``Delete Marker Created`` or ``Permanently Deleted``.
    deletionType: str | None = Field(default=None)
    #: ``detail.object-annotation`` on annotation events. The S3 docs show one
    #: ``{name, size?, etag?}`` object; live events (us-east-1, 2026-11) carry a LIST of
    #: them. Both are accepted; :func:`_annotation_names` reads either.
    objectAnnotation: dict[str, Any] | list[dict[str, Any]] | None = Field(default=None)
    #: ``detail.reason``: the S3 API (PutObject, CopyObject, Lifecycle Expiration, ...).
    reason: str | None = Field(default=None)
    #: ``detail.destination-access-tier`` on ``Object Access Tier Changed`` events.
    destinationAccessTier: str | None = Field(default=None)

    @property
    def bucket(self) -> S3Bucket:
        return S3Bucket(**self.s3.get("bucket", {}))

    @property
    def object(self) -> S3Object:
        return S3Object(**self.s3.get("object", {}))
