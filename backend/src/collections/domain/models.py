"""Collections domain models — pure Python, no AWS imports.

Storage shape is pure snake_case (``InternalModel``); the API boundary
(``json_response()``) converts keys to camelCase at the wire level, so
domain/infra code never sees camelCase.

Key contract (authoritative — matches the shipped custom authorizer,
``backend/src/auth/custom_authorizer/resource_attributes.py``):

* Core row  ``PK=TENANT#{t}#COLLECTION#{id}``  ``SK=META#CORE``
* Ownership ``owner_id`` **XOR** ``owner_team_id``
* Sharing   additive ``shared_with_users`` / ``shared_with_teams`` maps on the
  core row — these are the authz source of truth that arm the authorizer's
  ``OwnerFullAccess`` / ``OwnerTeamFullAccess`` / ``SharedResourceAccess``.
* Items     ``SK=ITEM#{ref_key}`` (the ``/collections/{id}/items``
  sub-resource, ``collections.items:*``)
* Members   people access = the ``CollectionMember`` auth sub-resource
  (``/collections/{id}/members``), persisted in the sharing maps above.

"""

from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import Field

from shared_utilities.models import InternalModel

# --- Limits ---

MAX_NAME_LENGTH = 255
MAX_DESCRIPTION_LENGTH = 2000
MAX_NESTING_DEPTH = 10
MAX_RULES_PER_COLLECTION = 20
MAX_SHARES_PER_COLLECTION = 100
MAX_BATCH_ASSETS = 100
MAX_EXCLUSIONS_PER_COLLECTION = 1000
SOFT_DELETE_RETENTION_DAYS = 30


def get_current_timestamp() -> str:
    """Current UTC timestamp in ISO-8601 with a ``Z`` suffix."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class MembershipType(str, Enum):
    """How a collection acquires its asset members."""

    MANUAL = "manual"
    DYNAMIC = "dynamic"
    HYBRID = "hybrid"


class CollectionStatus(str, Enum):
    """Lifecycle state of a collection."""

    ACTIVE = "active"
    DELETED = "deleted"


class SharePermission(str, Enum):
    """Permission level granted to a shared principal (a user or a team).

    Ordering is significant — see :func:`permission_at_least`.
    """

    VIEWER = "viewer"
    CONTRIBUTOR = "contributor"
    EDITOR = "editor"
    ADMIN = "admin"


#: Ascending capability order. A principal holding a permission implicitly holds
#: every permission to its left.
_PERMISSION_ORDER: tuple[str, ...] = (
    SharePermission.VIEWER.value,
    SharePermission.CONTRIBUTOR.value,
    SharePermission.EDITOR.value,
    SharePermission.ADMIN.value,
)


def permission_at_least(held: str, required: str) -> bool:
    """Return True when ``held`` confers at least ``required``.

    Unknown permissions are treated as conferring nothing (fail closed).
    """
    if held not in _PERMISSION_ORDER or required not in _PERMISSION_ORDER:
        return False
    return _PERMISSION_ORDER.index(held) >= _PERMISSION_ORDER.index(required)


class PrincipalType(str, Enum):
    """Kind of principal a collection is shared with."""

    USER = "user"
    TEAM = "team"


class AddedVia(str, Enum):
    """Provenance for how an asset became a member of a collection."""

    MANUAL = "manual"
    RULE = "rule"
    PIPELINE = "pipeline"
    PORTAL_AUTO_ASSIGN = "portal_auto_assign"


class CreationSource(str, Enum):
    """Provenance for how a collection came to exist (``creationContext``)."""

    MANUAL = "manual"
    PIPELINE = "pipeline"
    AGENT = "agent"
    TEMPLATE = "template"


class RuleType(str, Enum):
    """Dynamic-rule flavours. ``SEMANTIC`` is deferred."""

    METADATA = "metadata"
    TAG = "tag"
    TYPE = "type"
    DATE = "date"
    COMPOSITE = "composite"
    SEMANTIC = "semantic"


class RuleOperator(str, Enum):
    """Comparison operators available to a rule condition."""

    EQUALS = "equals"
    NOT_EQUALS = "not_equals"
    CONTAINS = "contains"
    IN = "in"
    NOT_IN = "not_in"
    GREATER_THAN = "gt"
    GREATER_THAN_OR_EQUAL = "gte"
    LESS_THAN = "lt"
    LESS_THAN_OR_EQUAL = "lte"
    EXISTS = "exists"


class LogicalOperator(str, Enum):
    """How multiple conditions in one rule combine."""

    AND = "AND"
    OR = "OR"


class ShareGrant(InternalModel):
    """A single entry in ``shared_with_users`` / ``shared_with_teams``.

    Stored as the map *value*; the map key is the principal id.
    """

    permission: str = SharePermission.VIEWER.value
    shared_by: str = ""
    shared_at: str = ""
    expires_at: str | None = None


class CreationContext(InternalModel):
    """Immutable provenance recorded at collection creation.

    Ignored on update — see ``CollectionsService.update_collection``.
    """

    source: str = CreationSource.MANUAL.value
    created_by: str | None = None
    pipeline_id: str | None = None
    pipeline_name: str | None = None
    execution_id: str | None = None
    node_id: str | None = None
    node_name: str | None = None


class Collection(InternalModel):
    """A collection core row (``SK=META#CORE``).

    Ownership is ``owner_id`` XOR ``owner_team_id``; sharing lives in the two
    maps, which the custom authorizer reads directly.
    """

    tenant_id: str
    collection_id: str
    name: str
    description: str = ""
    collection_type_id: str = "default"
    # Ownership — exactly one of these is set (validated in domain.validation).
    owner_id: str | None = None
    owner_team_id: str | None = None
    # Sharing (people access) — authz source of truth for the authorizer.
    shared_with_users: dict[str, ShareGrant] = Field(default_factory=dict)
    shared_with_teams: dict[str, ShareGrant] = Field(default_factory=dict)
    # Hierarchy
    parent_collection_id: str | None = None
    ancestor_ids: list[str] = Field(default_factory=list)
    # Presentation — curated cover art, stored in the managed Display bucket and
    # served at ``/media/display/*``. NOT a catalog asset: the object is never
    # registered as an Asset/Representation, so it can never appear in asset
    # search or count toward ``asset_count``.
    #
    # Embedded on the core row rather than kept in a sibling row (which is how the
    # entities domain stores the same thing) for one reason: the collection LIST
    # reads core rows and every card needs the image path, so a sibling row would
    # cost one extra query per card. The record is small and the core row has no
    # hot-write contention, which is what makes embedding safe here and not there.
    #
    # Shape is ``{slot: {mediaPath, contentType, width, height, origin,
    # contentHash, objectKey, createdAt, createdBy, crop?, attribution?}}`` —
    # keyed by slot so a poster and a banner coexist. See
    # ``shared_utilities.display_art``.
    cover_art: dict[str, Any] = Field(default_factory=dict)
    color: str | None = None
    # Membership
    membership_type: str = MembershipType.MANUAL.value
    asset_count: int = 0
    sub_collection_count: int = 0
    # Typed metadata (validated against the collection-type schema)
    schema_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    creation_context: CreationContext | None = None
    status: str = CollectionStatus.ACTIVE.value
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str = ""
    version: int = 1
    deleted_at: str | None = None
    deleted_by: str | None = None
    scheduled_purge_at: str | None = None

    def to_api_response(self) -> dict[str, Any]:
        """Serialize for an API response envelope (snake_case dict)."""
        return self.model_dump(mode="json", exclude_none=True)

    @property
    def depth(self) -> int:
        """Nesting depth — 0 for a root collection."""
        return len(self.ancestor_ids)


class CollectionItem(InternalModel):
    """An item of a collection (``SK=ITEM#{ref_key}``) —

    ``ref`` is the platform reference the item stands for: a whole asset
    (``{"kind": "asset", "assetId"}``) or an asset segment (``asset_segment`` with an
    ``extent``). ``ref_key`` is its canonical key and the row's identity; ``provenance``
    says which lane rows a segment was lifted from and is never identity.

    ``GSI4`` (``GSI4PK=TENANT#{t}#ASSET#{a}``, ``GSI4SK=COLLECTION#{c}#ITEM#{ref_key}``)
    provides the owning-asset → items reverse lookup the purge-cleanup worker needs:
    one asset can own many rows per collection once segments are items. It is
    eventually consistent (DynamoDB GSIs cannot be read with ``ConsistentRead``), but
    it lives in the system-of-record store rather than the derived search projection,
    so it does not depend on the Streams→index pipeline being healthy.

    ``position`` orders the collection deterministically (added at ``max + 1024``,
    reordered by midpoint, renumbered when a gap closes; ties break on ``ref_key``),
    which is what lets a collection be played or exported in sequence.
    """

    tenant_id: str
    collection_id: str
    ref: dict[str, Any]
    ref_key: str
    provenance: list[dict[str, Any]] = Field(default_factory=list)
    added_at: str = ""
    added_by: str = ""
    added_via: str = AddedVia.MANUAL.value
    rule_id: str | None = None
    position: int = 0

    @property
    def asset_id(self) -> str | None:
        """The owning asset id (``None`` for an entity ref, which collections refuse)."""
        value = self.ref.get("assetId")
        return str(value) if value else None

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


#: Gap between consecutive positions on append, leaving room for midpoint inserts.
POSITION_STEP = 1024


class CollectionMember(InternalModel):
    """A principal (user or team) a collection is shared with.

    This is the ``CollectionMember`` auth sub-resource surfaced at
    ``/collections/{id}/members``. It is a *view* over the core row's sharing
    maps, not a separate stored item.
    """

    tenant_id: str
    collection_id: str
    principal_id: str
    principal_type: str = PrincipalType.USER.value
    permission: str = SharePermission.VIEWER.value
    shared_by: str = ""
    shared_at: str = ""
    expires_at: str | None = None

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class RuleCondition(InternalModel):
    """One field/operator/value predicate inside a rule."""

    field: str
    operator: str
    value: Any = None


class CollectionRule(InternalModel):
    """A dynamic-membership rule (``SK=RULE#{ruleId}``)."""

    tenant_id: str
    collection_id: str
    rule_id: str
    name: str = ""
    rule_type: str = RuleType.COMPOSITE.value
    is_active: bool = True
    conditions: list[RuleCondition] = Field(default_factory=list)
    logical_operator: str = LogicalOperator.AND.value
    semantic_query: str | None = None
    semantic_threshold: float | None = None
    last_evaluated_at: str | None = None
    match_count: int = 0
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class RuleExclusion(InternalModel):
    """A "removed and don't re-add" tombstone (``SK=EXCLUSION#{ref_key}``).

    Written when a user manually removes a rule-added item so the evaluator
    never re-adds it. This is what makes hybrid collections usable. Rules add
    whole assets only, so in practice the key is ``ASSET#{assetId}``; the row is
    keyed by ref key so the two membership namespaces never collide.
    """

    tenant_id: str
    collection_id: str
    ref_key: str
    excluded_at: str = ""
    excluded_by: str = ""

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class CollectionFavorite(InternalModel):
    """A per-user favorite (``PK=TENANT#{t}#USER#{u}``,
    ``SK=FAVORITE#COLLECTION#{id}``)."""

    tenant_id: str
    user_id: str
    collection_id: str
    favorited_at: str = ""

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class CollectionType(InternalModel):
    """A collection type (``PK=TENANT#{t}#COLLECTION_TYPE#{id}``,
    ``SK=META#CORE``).

    Binds a metadata schema (Schema Service) plus presentation defaults. The
    ``default`` type is seeded and is a system type.
    """

    tenant_id: str
    type_id: str
    name: str
    description: str = ""
    icon: str | None = None
    color: str | None = None
    schema_id: str | None = None
    allowed_asset_types: list[str] = Field(default_factory=list)
    default_metadata: dict[str, Any] = Field(default_factory=dict)
    is_system: bool = False
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


#: The single seeded system type (types CRUD exists, but only this one is seeded).
DEFAULT_COLLECTION_TYPE_ID = "default"
