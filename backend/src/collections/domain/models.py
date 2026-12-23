"""Collections domain models — pure Python, no AWS imports.

Storage shape is snake_case (``InternalModel``); the API boundary converts to camelCase.
The table layout and the rows are in ``openwiki/records/specs/collections-redesign/design.md``
(Data model, Items, Access). Key construction lives in :mod:`domain.keys`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, model_validator

from shared_utilities.models import InternalModel

# --- Limits ---

MAX_NAME_LENGTH = 255
MAX_DESCRIPTION_LENGTH = 2000
#: Largest serialized ``metadata`` of a collection (64 KiB).
MAX_METADATA_BYTES = 64 * 1024
#: Safety depth of the hierarchy. ``len(path)`` may not reach it.
MAX_PATH_DEPTH = 100
MAX_RULES_PER_COLLECTION = 20
MAX_GRANTS_PER_COLLECTION = 100
MAX_BULK_ITEMS = 250
SOFT_DELETE_RETENTION_DAYS = 30
#: Type limits (design: Types).
MAX_TYPE_ID_LENGTH = 128
MAX_ACTIONS_PER_SLOT = 10
MAX_ALLOWED_MEDIA_TYPES = 20


def get_current_timestamp() -> str:
    """Current UTC timestamp in ISO-8601 with a ``Z`` suffix."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


# --- Enums ---


class CollectionStatus(StrEnum):
    ACTIVE = "active"
    DELETED = "deleted"


class OwnerKind(StrEnum):
    USER = "user"
    TEAM = "team"
    TENANT = "tenant"


class GranteeKind(StrEnum):
    USER = "user"
    TEAM = "team"
    TENANT = "tenant"


class GrantLevel(StrEnum):
    """Ascending capability order: a holder of one level holds every level before it."""

    VIEWER = "viewer"
    CONTRIBUTOR = "contributor"
    EDITOR = "editor"
    ADMIN = "admin"


_LEVEL_ORDER = tuple(level.value for level in GrantLevel)


def level_at_least(held: str, required: str) -> bool:
    """True when ``held`` confers ``required``. An unknown level confers nothing."""
    if held not in _LEVEL_ORDER or required not in _LEVEL_ORDER:
        return False
    return _LEVEL_ORDER.index(held) >= _LEVEL_ORDER.index(required)


class ItemKind(StrEnum):
    ASSET = "asset"
    ASSET_SEGMENT = "asset_segment"
    ENTITY = "entity"


class RuleState(StrEnum):
    PENDING = "pending"
    BACKFILLING = "backfilling"
    READY = "ready"
    FAILED = "failed"
    #: The rule is being deleted: its saved match is gone and a checkpointed job is releasing
    #: its items. No hit or backfill completion is applied to it any more.
    DELETING = "deleting"


class Transition(StrEnum):
    """What a write did to an item's presence. Only these leave the service as events."""

    ADDED = "added"
    REMOVED = "removed"
    NONE = "none"


# --- Core row ---


class Owner(InternalModel):
    """Exactly one of a user, a team or the tenant (an orphaned collection)."""

    kind: OwnerKind
    id: str


class Grant(InternalModel):
    """One grant, stored under ``grants.<users|teams|tenant>.<granteeId>``."""

    grantee_kind: GranteeKind
    grantee_id: str
    level: GrantLevel
    expires_at: str | None = None
    granted_by: str
    granted_at: str = Field(default_factory=get_current_timestamp)


class Grants(InternalModel):
    """The three grant maps. An empty map is a valid value; each is written one key at a time."""

    users: dict[str, Grant] = Field(default_factory=dict)
    teams: dict[str, Grant] = Field(default_factory=dict)
    tenant: dict[str, Grant] = Field(default_factory=dict)

    @property
    def count(self) -> int:
        return len(self.users) + len(self.teams) + len(self.tenant)


#: ``Grants`` attribute that holds each grantee kind.
GRANT_MAP_BY_KIND: dict[GranteeKind, str] = {
    GranteeKind.USER: "users",
    GranteeKind.TEAM: "teams",
    GranteeKind.TENANT: "tenant",
}


class Collection(InternalModel):
    """The core row (``SK=META#CORE``)."""

    tenant_id: str
    collection_id: str
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    description: str = Field(default="", max_length=MAX_DESCRIPTION_LENGTH)
    owner: Owner
    parent_id: str | None = None
    #: Ancestor ids, root first. A derived copy of ``parent_id``; never the source of truth.
    path: list[str] = Field(default_factory=list)
    path_version: int = 0
    type_id: str = "default"
    metadata: dict[str, Any] = Field(default_factory=dict)
    #: The full ``MAJOR.MINOR.PATCH`` of the block artifact ``metadata`` was last checked
    #: against. Absent on a collection with no block or written before the stamp existed.
    block_version: str | None = None
    #: One entry per slot (``poster``, ``banner``, ``square``); see :mod:`domain.cover`.
    cover: dict[str, Any] = Field(default_factory=dict)
    #: Ref keys of the first four present items by order key (the automatic cover). Derived;
    #: written without bumping ``version`` by :mod:`domain.auto_cover`.
    auto_cover: list[str] = Field(default_factory=list)
    grants: Grants = Field(default_factory=Grants)
    inherit: bool = True
    status: CollectionStatus = CollectionStatus.ACTIVE
    deleted_at: str | None = None
    #: Set by the path rewrite worker when a move would put this collection at or past the
    #: safety depth. The row keeps its OLD ``path`` and access to it (and to everything below it)
    #: is not found until a later rewrite clears the flag. Absent unless blocked.
    path_rewrite_blocked: bool | None = None
    deleted_by: str | None = None
    #: Set by the purge worker when it starts on a deleted root; the root cannot be recovered after.
    purge_started_at: str | None = None
    #: Rule rows under this collection. Kept by the rule repository in the same transaction
    #: as the rule row, so the per-collection limit holds under concurrent creates. Never bumps
    #: ``version``.
    rule_count: int = Field(default=0, ge=0)
    #: Optimistic-lock counter. Every write to the row bumps it.
    version: int = 1
    created_at: str = Field(default_factory=get_current_timestamp)
    created_by: str
    updated_at: str = Field(default_factory=get_current_timestamp)
    updated_by: str

    @property
    def depth(self) -> int:
        return len(self.path)


# --- Items ---


class ItemRef(InternalModel):
    """The platform reference an item stands for.

    ``ref`` is the wire form parsed by ``shared_utilities.refs.parse_ref`` and ``ref_key`` the
    canonical key from ``shared_utilities.refs.ref_key`` (``ASSET#a``, ``ASEG#a#T#..`` or
    ``ENTITY#e``). The repository only checks that ``kind`` and ``ref_key`` agree.
    """

    kind: ItemKind
    ref_key: str
    ref: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _kind_matches_key(self) -> ItemRef:
        expected = _KIND_BY_REF_PREFIX.get(self.ref_key.partition("#")[0])
        if expected is None or not self.ref_key.partition("#")[2] or expected != self.kind:
            raise ValueError(f"ref_key {self.ref_key!r} does not match kind {self.kind.value!r}")
        return self


_KIND_BY_REF_PREFIX = {
    "ASSET": ItemKind.ASSET,
    "ASEG": ItemKind.ASSET_SEGMENT,
    "ENTITY": ItemKind.ENTITY,
}


#: Inclusion id of a hand-made inclusion.
MANUAL_INCLUSION = "manual"
RULE_INCLUSION_PREFIX = "rule:"


def rule_inclusion_id(rule_id: str) -> str:
    return f"{RULE_INCLUSION_PREFIX}{rule_id}"


class Inclusion(InternalModel):
    """Why an item is in a collection. ``manual`` carries nothing; ``rule:{id}`` carries both."""

    rule_version: int | None = None
    seq: int | None = None
    added_at: str = Field(default_factory=get_current_timestamp)
    added_by: str | None = None


class Item(InternalModel):
    """An item row (``SK=ITEM#{refKey}``)."""

    tenant_id: str
    collection_id: str
    kind: ItemKind
    ref_key: str
    ref: dict[str, Any] = Field(default_factory=dict)
    inclusions: dict[str, Inclusion] = Field(default_factory=dict)
    excluded: bool = False
    order_key: str
    #: Bumped on every state change of the row.
    item_version: int = 1
    #: Reserved for a later ticket; stored and returned verbatim.
    annotations: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=get_current_timestamp)
    created_by: str
    updated_at: str = Field(default_factory=get_current_timestamp)
    updated_by: str

    @property
    def present(self) -> bool:
        """In the collection: at least one inclusion and not excluded."""
        return bool(self.inclusions) and not self.excluded


class ItemWriteResult(InternalModel):
    """Outcome of one item write.

    ``item`` is the row after the write, or ``None`` when the write deleted it. ``item_version``
    is the version of the state the write produced (the deleted row's last version plus one on a
    delete), or the current version when the write changed nothing.
    """

    collection_id: str
    ref_key: str
    transition: Transition
    item_version: int
    item: Item | None = None
    changed: bool = False


class ItemLocation(InternalModel):
    """A by-ref hit: which collection holds an item for a reference."""

    collection_id: str
    ref_key: str


# --- Rules ---


class Rule(InternalModel):
    """A rule row (``SK=RULE#{ruleId}``). The document is Search's and is stored verbatim."""

    tenant_id: str
    collection_id: str
    rule_id: str
    name: str = ""
    document: dict[str, Any]
    rule_version: int = 1
    state: RuleState = RuleState.PENDING
    saved_match_id: str | None = None
    backfill_id: str | None = None
    #: ``{backfill_id, hit_count, completed_at, inclusion_count, drift}`` of the last completion.
    last_backfill: dict[str, Any] | None = None
    error: str | None = None
    #: Why Search failed the rule (``FIELD_REMOVED``: a field it tests left the rule field
    #: catalog; ``RULE_INVALID``), and the removed field ids. Set with the ``failed`` state and
    #: cleared when the rule is edited or retried.
    failure_reason: str | None = None
    failed_fields: list[str] | None = None
    #: ``keep`` or ``remove``: what a delete does to the items the rule included.
    delete_items: str | None = None
    #: Progress of the job that runs on the row (``sweep`` after a backfill, ``delete``):
    #: ``{kind, version, token, processed, removed, kept}``. ``token`` resumes the item page.
    checkpoint: dict[str, Any] | None = None
    created_at: str = Field(default_factory=get_current_timestamp)
    created_by: str
    updated_at: str = Field(default_factory=get_current_timestamp)
    updated_by: str


# --- Favorites and types ---


class Favorite(InternalModel):
    """A user's favorite (``PK=...#USER#{userId}``, ``SK=FAVORITE#COLLECTION#{id}``)."""

    tenant_id: str
    user_id: str
    collection_id: str
    created_at: str = Field(default_factory=get_current_timestamp)


class TypeBlockRef(InternalModel):
    """The Schema block that describes a type's collection metadata, by namespace.

    A type binds a namespace, never a major: every write is checked against the block's newest
    live major (the highest ``active`` major, else the highest ``deprecated`` one).
    """

    namespace: str = Field(min_length=1, max_length=128)


class ActionTarget(InternalModel):
    """What an action does: start a pipeline, or open an internal route."""

    kind: Literal["pipeline", "link"]
    pipeline_id: str | None = None
    route: str | None = None
    #: What a pipeline run receives: the whole collection or the selected items.
    input: Literal["collection", "items"] | None = None


class TypeAction(InternalModel):
    """One button in an action slot. The run endpoint is the actions ticket's (T3.13)."""

    id: str
    label_key: str | None = None
    label: str | None = None
    icon: str | None = None
    #: The permission the caller must hold, for example ``collections:read``.
    requires: str
    target: ActionTarget


class TypeActions(InternalModel):
    """Actions per slot. The validation is :mod:`domain.type_actions`."""

    toolbar: list[TypeAction] = Field(default_factory=list)
    item_menu: list[TypeAction] = Field(default_factory=list)
    bulk_bar: list[TypeAction] = Field(default_factory=list)


class CollectionType(InternalModel):
    """A thin type record (design: Types). The block's fields live in Schema."""

    tenant_id: str
    type_id: str = Field(min_length=1, max_length=MAX_TYPE_ID_LENGTH)
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    description: str = ""
    icon: str | None = None
    color: str | None = None
    allowed_item_kinds: list[ItemKind] = Field(default_factory=list)
    allowed_media_types: list[str] = Field(default_factory=list)
    no_duplicate_assets: bool = False
    versioned: bool = False
    block: TypeBlockRef | None = None
    actions: TypeActions = Field(default_factory=TypeActions)
    is_system: bool = False
    version: int = 1
    created_at: str = Field(default_factory=get_current_timestamp)
    created_by: str
    updated_at: str = Field(default_factory=get_current_timestamp)
    updated_by: str


# --- Pages ---


@dataclass(frozen=True)
class Page[T]:
    """One page of a query. ``next_token`` resumes it; ``None`` means the query is exhausted."""

    items: list[T]
    next_token: str | None = None
