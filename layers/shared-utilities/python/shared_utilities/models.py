"""Base Pydantic models for Media Lake Lambda handlers.

Provides foundational request/response models, mixins, error models,
and pagination patterns used across all API domains.

Usage:
    from shared_utilities.models import BaseRequest, BaseResponse, ErrorDetail
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel


class TimestampMixin(BaseModel):
    """Mixin for created/updated timestamps."""

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Creation timestamp",
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Last update timestamp",
    )

    model_config = ConfigDict(
        json_encoders={datetime: lambda v: v.isoformat().replace("+00:00", "Z")},
    )


class AuditMixin(BaseModel):
    """Mixin for audit fields (who created/modified)."""

    created_by: str | None = Field(default=None, description="User ID who created")
    updated_by: str | None = Field(default=None, description="User ID who last updated")


class TenantMixin(BaseModel):
    """Mixin for multi-tenant models."""

    tenant_id: str = Field(..., min_length=1, description="Tenant identifier")

    @field_validator("tenant_id")
    @classmethod
    def validate_tenant_id(cls, v: str) -> str:
        """Ensure tenant_id is not empty or whitespace."""
        if not v or not v.strip():
            raise ValueError("tenant_id cannot be empty")
        return v.strip()


class InternalModel(BaseModel):
    """Base for all storage and domain models.

    Pure snake_case. No alias translation. Used for:
    - domain/models.py entities (Asset, Pipeline, Node, ...)
    - infra layer item hydration via model_validate()
    - EventBridge domain event dataclasses (when modeled as Pydantic)

    Does NOT replace BaseRequest / BaseResponse, which remain the
    API-boundary bases with alias_generator=to_camel.

    Three bases, three boundaries — pick by where the data comes from:

    - ``InternalModel``       storage / domain.  ``extra="ignore"`` so a row
      written by a newer deployment still hydrates on an older one.
    - ``BaseRequest``         API boundary.  ``extra="forbid"`` + camelCase
      aliases so a client typo is a 400, not a silent drop.
    - ``SourceManifestModel`` files in the repo (``manifest.yaml``,
      ``node-manifest.json``, ``release.yaml``).  ``extra="forbid"``, snake_case,
      no aliases — an unknown key in source is a build failure, never a no-op.
    """

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,
        extra="ignore",
    )


class SourceManifestModel(BaseModel):
    """Base for every model parsed from a source-controlled manifest.

    Source manifests are authored by hand and reviewed in diffs, so the failure
    mode that matters is *silent*: a mistyped or not-yet-supported key that the
    parser drops without a word.  ``extra="forbid"`` turns that into a parse
    error naming the key.

    Pure snake_case, no alias generation — these models never cross the API
    boundary directly.  Storage models that mirror a manifest are separate
    ``InternalModel`` classes; the seeder maps one to the other explicitly.

    """

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
    )


class BaseRequest(BaseModel):
    """Base class for all API request models.

    Note: ``alias_generator=to_camel`` converts ``snake_case`` field names to
    ``camelCase`` aliases.  Some existing domain models already define fields in
    camelCase (e.g. ``userId``), which is harmless — ``to_camel("userId")``
    returns ``"userId"`` unchanged, so both conventions work transparently.

    Features:
    - Strict validation (no extra fields allowed)
    - Automatic stripping of string whitespace
    - camelCase alias generation for JSON
    """

    model_config = ConfigDict(
        alias_generator=to_camel,
        extra="forbid",
        str_strip_whitespace=True,
        validate_assignment=True,
        populate_by_name=True,
    )


class BaseResponse(BaseModel):
    """Base class for all API response models.

    Features:
    - camelCase alias generation for JSON
    - ORM-style attribute access
    """

    model_config = ConfigDict(
        alias_generator=to_camel,
        from_attributes=True,
        populate_by_name=True,
        extra="ignore",
        json_encoders={
            datetime: lambda v: v.isoformat().replace("+00:00", "Z"),
            UUID: str,
            # Preserve numeric JSON types for DynamoDB Decimals — integers
            # stay ints, fractional values become floats, so fields like
            # ``min``/``max``/``defaultValue`` round-trip as numbers, not strings.
            Decimal: lambda v: int(v) if v == int(v) else float(v),
        },
    )


class ErrorDetail(BaseModel):
    """Detailed error information."""

    code: str = Field(..., description="Machine-readable error code")
    message: str = Field(..., description="Human-readable error message")
    field: str | None = Field(default=None, description="Field name for validation errors")
    details: dict[str, Any] | None = Field(default=None, description="Additional error context")


class ErrorResponse(BaseResponse):
    """Standard error response wrapper."""

    error: ErrorDetail


class PaginatedRequest(BaseRequest):
    """Base request model for paginated endpoints."""

    page_size: int = Field(
        default=20, ge=1, le=100, description="Number of items to return (1-100)"
    )
    cursor: str | None = Field(default=None, description="Pagination cursor for next page")
    offset: int | None = Field(default=None, ge=0, description="Offset for offset-based pagination")

    @model_validator(mode="after")
    def validate_pagination(self) -> "PaginatedRequest":
        """Ensure only one pagination method is used."""
        if self.cursor is not None and self.offset is not None:
            raise ValueError("Cannot use both cursor and offset pagination")
        return self


class PaginatedResponse[T](BaseResponse):
    """Standard paginated response wrapper."""

    items: list[T] = Field(default_factory=list, description="List of items")
    next_cursor: str | None = Field(default=None, description="Cursor for next page")
    has_more: bool = Field(default=False, description="Whether more items exist")

    @model_validator(mode="after")
    def set_has_more(self) -> "PaginatedResponse":
        """Set has_more based on next_cursor."""
        if self.next_cursor is not None and not self.has_more:
            object.__setattr__(self, "has_more", True)
        return self
