"""Pydantic request models for the Collections Service API.

``BaseRequest`` applies ``to_camel`` aliases with ``populate_by_name``, so the
wire is camelCase while the Python/domain side stays snake_case.
"""

from typing import Any

from pydantic import Field

from shared_utilities.models import BaseRequest

_MEMBERSHIP_PATTERN = "^(manual|dynamic|hybrid)$"
_PERMISSION_PATTERN = "^(viewer|contributor|editor|admin)$"
_PRINCIPAL_PATTERN = "^(user|team)$"


class CreateCollectionRequest(BaseRequest):
    """``POST /collections``."""

    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    collection_type_id: str = Field(default="default", min_length=1, max_length=128)
    parent_collection_id: str | None = Field(default=None, max_length=128)
    membership_type: str = Field(default="manual", pattern=_MEMBERSHIP_PATTERN)
    #: Assign a team as owner; omit for user-owned (the caller owns it).
    owner_team_id: str | None = Field(default=None, max_length=128)
    # Cover art is NOT set here. It is image bytes, not a field: see
    # ``PUT /collections/{id}/cover-art/{slot}``. Accepting an asset id here was
    # the old model and it never rendered — the card needed a resolvable image
    # path and an asset id is not one.
    color: str | None = Field(default=None, max_length=32)
    metadata: dict[str, Any] | None = Field(default=None)
    tags: list[str] | None = Field(default=None)
    #: Immutable provenance; ignored on update.
    creation_context: dict[str, Any] | None = Field(default=None)


class UpdateCollectionRequest(BaseRequest):
    """``PUT /collections/{id}`` — only mutable fields.

    Ownership, type, parent, provenance, and sharing are deliberately absent:
    they have dedicated endpoints or are immutable.
    """

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    membership_type: str | None = Field(default=None, pattern=_MEMBERSHIP_PATTERN)
    # Cover art has its own route (see CreateCollectionRequest).
    color: str | None = Field(default=None, max_length=32)
    metadata: dict[str, Any] | None = Field(default=None)
    tags: list[str] | None = Field(default=None)
    schema_id: str | None = Field(default=None, max_length=256)


class AddItemRequest(BaseRequest):
    """``POST /collections/{id}/items`` — one item: a platform ref plus provenance.

    ``ref`` is ``{"kind": "asset", "assetId"}`` or ``{"kind": "asset_segment",
    "assetId", "extent"}``; the service validates it through the shared ref parser.
    """

    ref: dict[str, Any]
    provenance: list[dict[str, Any]] = Field(default_factory=list)

    def item_dict(self) -> dict[str, Any]:
        return {"ref": self.ref, "provenance": list(self.provenance)}


class BulkItemsRequest(BaseRequest):
    """``POST /collections/{id}/items/bulk`` — up to 100 items."""

    items: list[AddItemRequest] = Field(..., min_length=1, max_length=100)


class BulkItemKeysRequest(BaseRequest):
    """``DELETE /collections/{id}/items/bulk`` — up to 100 item keys."""

    ref_keys: list[str] = Field(..., min_length=1, max_length=100)


class ReorderItemRequest(BaseRequest):
    """``POST /collections/{id}/items/{key}/position`` — neighbours in play order."""

    after: str | None = None
    before: str | None = None


class AddMemberRequest(BaseRequest):
    """``POST /collections/{id}/members`` — share with a user or team."""

    principal_id: str = Field(..., min_length=1, max_length=128)
    principal_type: str = Field(default="user", pattern=_PRINCIPAL_PATTERN)
    permission: str = Field(default="viewer", pattern=_PERMISSION_PATTERN)
    expires_at: str | None = Field(default=None, max_length=64)


class UpdateMemberRequest(BaseRequest):
    """``PUT /collections/{id}/members/{principalId}``.

    The principal comes from the path, so it is deliberately absent here — a
    body field would let the two disagree.
    """

    principal_type: str = Field(default="user", pattern=_PRINCIPAL_PATTERN)
    permission: str = Field(default="viewer", pattern=_PERMISSION_PATTERN)
    expires_at: str | None = Field(default=None, max_length=64)


class MoveCollectionRequest(BaseRequest):
    """``PUT /collections/{id}/parent`` — ``null`` moves to root."""

    parent_collection_id: str | None = Field(default=None, max_length=128)


class TransferOwnershipRequest(BaseRequest):
    """``PUT /collections/{id}/team``."""

    target_team_id: str = Field(..., min_length=1, max_length=128)


class RuleConditionModel(BaseRequest):
    """One predicate in a rule."""

    field: str = Field(..., min_length=1, max_length=256)
    operator: str = Field(..., min_length=1, max_length=32)
    value: Any = Field(default=None)


class CreateRuleRequest(BaseRequest):
    """``POST /collections/{id}/rules``."""

    name: str = Field(..., min_length=1, max_length=255)
    rule_type: str = Field(default="composite", max_length=32)
    conditions: list[RuleConditionModel] = Field(..., min_length=1, max_length=20)
    logical_operator: str = Field(default="AND", pattern="^(AND|OR)$")
    is_active: bool = Field(default=True)


class UpdateRuleRequest(BaseRequest):
    """``PUT /collections/{id}/rules/{ruleId}`` — partial update."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    rule_type: str | None = Field(default=None, max_length=32)
    conditions: list[RuleConditionModel] | None = Field(default=None, max_length=20)
    logical_operator: str | None = Field(default=None, pattern="^(AND|OR)$")
    is_active: bool | None = Field(default=None)


class PreviewRuleRequest(BaseRequest):
    """``POST /collections/{id}/rules/preview`` — never mutates membership."""

    conditions: list[RuleConditionModel] = Field(..., min_length=1, max_length=20)
    logical_operator: str = Field(default="AND", pattern="^(AND|OR)$")
    rule_type: str = Field(default="composite", max_length=32)
    #: Sample size returned alongside the total count (spec: up to 20).
    limit: int = Field(default=20, ge=1, le=100)


class CreateCollectionTypeRequest(BaseRequest):
    """``POST /collection-types``."""

    type_id: str = Field(..., min_length=1, max_length=128)
    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    icon: str | None = Field(default=None, max_length=64)
    color: str | None = Field(default=None, max_length=32)
    schema_id: str | None = Field(default=None, max_length=256)
    allowed_asset_types: list[str] | None = Field(default=None)
    default_metadata: dict[str, Any] | None = Field(default=None)


class UpdateCollectionTypeRequest(BaseRequest):
    """``PUT /collection-types/{typeId}``."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    icon: str | None = Field(default=None, max_length=64)
    color: str | None = Field(default=None, max_length=32)
    schema_id: str | None = Field(default=None, max_length=256)
    allowed_asset_types: list[str] | None = Field(default=None)
    default_metadata: dict[str, Any] | None = Field(default=None)
