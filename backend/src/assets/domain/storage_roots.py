"""Storage roots: where an asset's bytes live, owned by the assets domain.

A storage root is the assets domain's copy of a connector's storage identity, plus the
platform buckets no connector watches. Locations will name a root and a key instead of a
URI, so the bucket, Region, account and prefix behind a Location come
from the root and cannot be re-pointed by a later connector change.

Connector roots are a **projection** of the connectors domain's lifecycle events
(``ConnectorCreated``/``Updated``/``Enabled``/``Disabled``/``Deleted``, schemas under
``contracts/events/connector-*.schema.json``). Each event carries the connector's whole
state and its ``config_rev``; a root takes an event only when its revision is newer than
the one it holds, so redelivery and reordering cannot move it backwards. A deleted
connector leaves its root behind as a tombstone (``ingest_state=deleted``) that stays
readable: the delete modes keep existing Locations readable.

Two roots are reserved for platform buckets without a connector. They are not stored;
they are built from the deployment's bucket names and scope each tenant to its own keys.

A connector that copies files out of another system (its event carries
``source_storage``) has a second root, the **source root** ``source:{connectorId}``. It
names the bucket or container the files come from, so an asset's Original location (a
record of where its bytes came from, ``origin: external``) can name a root like every
other location. A source root is a record only: it never accepts intake and no location
in it resolves for bytes (:func:`resolve_location`, ``infra.storage.provider_for``).

Pure: no I/O. ``infra/storage_root_repository.py`` stores roots and
``workers/project_storage_roots`` applies the events.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

#: The managed proxy/thumbnail bucket. Keys are ``tenant/{tenant}/…`` (``derived_bucket.py``).
MANAGED_DERIVED = "managed:derived"
#: The platform intake bucket, for records no connector registered (onboarding sample data,
#: manual records). Keys are ``{root}/{tenant}/…`` (``shared/…``, ``user/…``). An object that
#: lands in the bucket is registered once, by the connector that watches it, under that
#: connector's own root; never name this root for a real upload.
MANAGED_UPLOADS = "managed:uploads"
#: The pipeline working bucket. Keys are ``{area}/{tenant}/…`` (``executions/{t}/…``,
#: ``test/{t}/…``), where transcodes land before they are copied to Derived.
MANAGED_PIPELINE_DATA = "managed:pipeline-data"
MANAGED_ROOT_IDS = (MANAGED_DERIVED, MANAGED_UPLOADS, MANAGED_PIPELINE_DATA)

#: The id prefix of a connector's source root: ``source:{connectorId}``.
SOURCE_ROOT_PREFIX = "source:"

#: Environment variables naming the managed buckets (set by the assets stack).
MANAGED_BUCKET_ENV = {
    MANAGED_DERIVED: "MANAGED_DERIVED_BUCKET",
    MANAGED_UPLOADS: "MANAGED_UPLOADS_BUCKET",
    MANAGED_PIPELINE_DATA: "MANAGED_PIPELINE_DATA_BUCKET",
}

#: Connector lifecycle detail types this projection applies.
CONNECTOR_EVENTS = (
    "ConnectorCreated",
    "ConnectorUpdated",
    "ConnectorEnabled",
    "ConnectorDisabled",
    "ConnectorDeleted",
)


class IngestState(StrEnum):
    """Whether a root accepts new objects. Never affects reading existing ones."""

    ENABLED = "enabled"
    PAUSED = "paused"
    DELETED = "deleted"


class ReadState(StrEnum):
    """Whether a root's existing Locations may be read."""

    READABLE = "readable"
    REVOKED = "revoked"


class RootEventRejected(ValueError):
    """A connector event that cannot describe a root (malformed, or no storage)."""


@dataclass(frozen=True)
class Locator:
    """Where a root's objects are. Immutable once the root exists."""

    provider: str
    bucket: str
    region: str
    prefix: str = ""
    #: The bucket's account when it is not this deployment's; empty means this one.
    account_id: str = ""
    #: ``customer`` (a connector on someone's bucket) or ``managed`` (a platform bucket).
    ownership: str = "customer"

    def as_item(self) -> dict[str, str]:
        return {
            "provider": self.provider,
            "bucket": self.bucket,
            "region": self.region,
            "prefix": self.prefix,
            "account_id": self.account_id,
            "ownership": self.ownership,
        }

    @classmethod
    def from_item(cls, item: Mapping[str, Any]) -> Locator:
        return cls(
            provider=str(item.get("provider") or "s3"),
            bucket=str(item.get("bucket") or ""),
            region=str(item.get("region") or ""),
            prefix=str(item.get("prefix") or ""),
            account_id=str(item.get("account_id") or ""),
            ownership=str(item.get("ownership") or "customer"),
        )

    def identity(self) -> tuple[str, str, str, str, str]:
        """The fields that may never change for a root."""
        return (self.provider, self.bucket, self.region, self.prefix, self.account_id)


@dataclass(frozen=True)
class StorageRoot:
    """One root: a connector's storage, or a reserved managed bucket."""

    root_id: str
    tenant_id: str
    locator: Locator
    config_rev: int
    ingest_state: IngestState = IngestState.ENABLED
    read_state: ReadState = ReadState.READABLE
    name: str = ""
    #: Intake filters. They decide which new objects are taken, never what stays readable.
    filters: dict[str, Any] = field(default_factory=dict)
    deletion_mode: str | None = None
    upload_permission: str = "read_only"
    #: The connector's storage-tiering settings:
    #: ``{"enabled": bool, "classes": {"online": …, "nearline": …, "offline": …}}``.
    #: Empty means the platform defaults with tiering colder disabled.
    tiering: dict[str, Any] = field(default_factory=dict)
    #: The lifecycle event that last changed the root, for tracing.
    source_event_id: str = ""
    updated_at: str = ""

    @property
    def managed(self) -> bool:
        return self.root_id in MANAGED_ROOT_IDS

    @property
    def is_source(self) -> bool:
        """A source root: a record of where copied files came from, never read for bytes."""
        return is_source_root_id(self.root_id)

    @property
    def accepts_intake(self) -> bool:
        return self.ingest_state is IngestState.ENABLED and not self.is_source

    @property
    def readable(self) -> bool:
        return self.read_state is ReadState.READABLE

    def key_in_scope(self, key: str) -> bool:
        """Whether ``key`` lies under the root's immutable prefix.

        Keys are compared as stored, byte for byte: S3 allows ``..``, ``//`` and
        backslashes in a key, and a connector-observed key keeps its exact identity.
        An empty prefix is the whole bucket.
        """
        return bool(key) and key.startswith(self.locator.prefix)

    def tenant_owns_key(self, key: str) -> bool:
        """Whether this root's tenant may address ``key``.

        A connector root belongs to one tenant, so its whole scope is that tenant's. A
        managed root is shared by every tenant, so a key must sit under the tenant's own
        part of the bucket, matching the layout its writers use.
        """
        if not self.key_in_scope(key):
            return False
        if self.root_id == MANAGED_DERIVED:
            return key.startswith(f"tenant/{self.tenant_id}/")
        if self.root_id in (MANAGED_UPLOADS, MANAGED_PIPELINE_DATA):
            parts = key.split("/")
            return len(parts) >= 3 and parts[1] == self.tenant_id and all(parts[:2])
        return True

    def as_item(self) -> dict[str, Any]:
        """The stored attributes (keys are added by the repository)."""
        item: dict[str, Any] = {
            "entity_type": "storage_root",
            "root_id": self.root_id,
            "tenant_id": self.tenant_id,
            "config_rev": self.config_rev,
            "locator": self.locator.as_item(),
            "ingest_state": self.ingest_state.value,
            "read_state": self.read_state.value,
            "name": self.name,
            "filters": dict(self.filters),
            "upload_permission": self.upload_permission,
            "source_event_id": self.source_event_id,
            "updated_at": self.updated_at,
        }
        if self.deletion_mode:
            item["deletion_mode"] = self.deletion_mode
        if self.tiering:
            item["tiering"] = dict(self.tiering)
        return item

    @classmethod
    def from_item(cls, item: Mapping[str, Any]) -> StorageRoot:
        return cls(
            root_id=str(item["root_id"]),
            tenant_id=str(item["tenant_id"]),
            locator=Locator.from_item(item.get("locator") or {}),
            config_rev=int(item.get("config_rev") or 0),
            ingest_state=_ingest_state(item.get("ingest_state")),
            read_state=ReadState(str(item.get("read_state") or ReadState.READABLE.value)),
            name=str(item.get("name") or ""),
            filters=dict(item.get("filters") or {}),
            deletion_mode=item.get("deletion_mode") or None,
            upload_permission=str(item.get("upload_permission") or "read_only"),
            tiering=dict(item.get("tiering") or {}),
            source_event_id=str(item.get("source_event_id") or ""),
            updated_at=str(item.get("updated_at") or ""),
        )


def _ingest_state(value: Any) -> IngestState:
    """An unknown state fails closed to ``paused``: no intake, reads unaffected."""
    try:
        return IngestState(str(value))
    except ValueError:
        return IngestState.PAUSED


def is_source_root_id(root_id: str | None) -> bool:
    """Whether ``root_id`` names a connector's source root."""
    return bool(root_id) and str(root_id).startswith(SOURCE_ROOT_PREFIX)


def source_root_id(connector_id: str) -> str:
    """The id of ``connector_id``'s source root."""
    return f"{SOURCE_ROOT_PREFIX}{connector_id}"


def _checked_identity(detail_type: str, detail: Mapping[str, Any]) -> tuple[str, str, int]:
    """``(connector_id, tenant_id, config_rev)`` of a lifecycle event.

    Raises:
        RootEventRejected: not a lifecycle event, one missing the fields every lifecycle
            event carries, or a connector id that is a reserved root id or prefix.
    """
    if detail_type not in CONNECTOR_EVENTS:
        raise RootEventRejected(f"{detail_type!r} is not a connector lifecycle event")
    connector_id = str(detail.get("connector_id") or "")
    tenant_id = str(detail.get("tenant_id") or "")
    try:
        config_rev = int(detail.get("config_rev") or 0)
    except (TypeError, ValueError):
        config_rev = 0
    if not connector_id or not tenant_id or config_rev < 1:
        raise RootEventRejected("connector_id, tenant_id and config_rev >= 1 are required")
    if connector_id in MANAGED_ROOT_IDS or is_source_root_id(connector_id):
        raise RootEventRejected(f"{connector_id!r} is a reserved root id")
    return connector_id, tenant_id, config_rev


def roots_from_connector_event(
    detail_type: str, detail: Mapping[str, Any], *, now_iso: str
) -> tuple[StorageRoot, ...]:
    """Every root a connector lifecycle event describes: none, one or two.

    The connector's own root from ``storage`` (:func:`root_from_connector_event`) and its
    source root from ``source_storage`` (:func:`source_root_from_connector_event`), in
    that order. Either may be absent.

    Raises:
        RootEventRejected: see :func:`root_from_connector_event`.
    """
    roots = (
        root_from_connector_event(detail_type, detail, now_iso=now_iso),
        source_root_from_connector_event(detail_type, detail, now_iso=now_iso),
    )
    return tuple(root for root in roots if root is not None)


def source_root_from_connector_event(
    detail_type: str, detail: Mapping[str, Any], *, now_iso: str
) -> StorageRoot | None:
    """The source root a lifecycle event's ``source_storage`` describes, or ``None``.

    ``source_storage`` is ``{provider, bucket?, account?}``: the system and the bucket or
    container the connector copies files from. The root follows the connector's tenant,
    name and deleted state. It never accepts intake: its ingest state is ``paused``, or
    ``deleted`` once the connector is deleted.

    Raises:
        RootEventRejected: see :func:`root_from_connector_event`, or a
            ``source_storage`` without a provider.
    """
    connector_id, tenant_id, config_rev = _checked_identity(detail_type, detail)
    source = detail.get("source_storage")
    if not source:
        return None
    if not isinstance(source, Mapping):
        raise RootEventRejected("source_storage must be an object")
    provider = str(source.get("provider") or "")
    if not provider:
        raise RootEventRejected("source_storage.provider is required")
    deleted = detail_type == "ConnectorDeleted"
    return StorageRoot(
        root_id=source_root_id(connector_id),
        tenant_id=tenant_id,
        locator=Locator(
            provider=provider,
            bucket=str(source.get("bucket") or ""),
            region="",
            account_id=str(source.get("account") or ""),
        ),
        config_rev=config_rev,
        ingest_state=IngestState.DELETED if deleted else IngestState.PAUSED,
        name=str(detail.get("name") or ""),
        deletion_mode=(detail.get("deletion_mode") or detail.get("mode") or "keep_assets")
        if deleted
        else None,
        source_event_id=str(detail.get("event_id") or ""),
        updated_at=now_iso,
    )


def root_from_connector_event(
    detail_type: str, detail: Mapping[str, Any], *, now_iso: str
) -> StorageRoot | None:
    """The connector's own root a lifecycle event describes, or ``None`` when it has none.

    ``None`` for a connector without stored bytes (TAMS publishes ``storage: null``).

    Raises:
        RootEventRejected: not a lifecycle event, or one missing the fields every
            lifecycle event carries, or a connector id that is reserved
            (``managed:…``) or starts with :data:`SOURCE_ROOT_PREFIX`.
    """
    connector_id, tenant_id, config_rev = _checked_identity(detail_type, detail)
    storage = detail.get("storage")
    if not storage:
        return None
    bucket = str(storage.get("bucket") or "")
    if not bucket:
        raise RootEventRejected("storage.bucket is required")
    deleted = detail_type == "ConnectorDeleted"
    return StorageRoot(
        root_id=connector_id,
        tenant_id=tenant_id,
        locator=Locator(
            provider=str(storage.get("provider") or "s3"),
            bucket=bucket,
            region=str(storage.get("region") or ""),
            prefix=str(storage.get("prefix") or ""),
            account_id=str(storage.get("account_id") or ""),
            ownership=str(storage.get("ownership") or "customer"),
        ),
        config_rev=config_rev,
        ingest_state=IngestState.DELETED if deleted else _ingest_state(detail.get("ingest_state")),
        name=str(detail.get("name") or ""),
        filters=dict(detail.get("prefix_filter") or {}),
        deletion_mode=(detail.get("deletion_mode") or detail.get("mode") or "keep_assets")
        if deleted
        else None,
        upload_permission=str(detail.get("upload_permission") or "read_only"),
        tiering=dict(detail.get("tiering") or {}),
        source_event_id=str(detail.get("event_id") or ""),
        updated_at=now_iso,
    )


@dataclass(frozen=True)
class Projection:
    """What applying an event to the held root does."""

    #: The root to store, or ``None`` when nothing changes.
    root: StorageRoot | None
    #: ``created``, ``updated``, ``stale`` or ``no_storage``.
    outcome: str
    #: The event tried to change the immutable locator; it was kept as held.
    locator_kept: bool = False


def project(current: StorageRoot | None, incoming: StorageRoot | None) -> Projection:
    """Apply an event's root to the held one.

    An event at or below the held ``config_rev`` changes nothing (redelivery or an
    out-of-order older event). A newer one replaces every field except the locator,
    which is immutable: a root keeps the locator it was created with even if an event
    says otherwise, because existing Locations were registered against it. A deleted
    root is never revived, since a deleted connector's id is never reused.
    """
    if incoming is None:
        return Projection(root=None, outcome="no_storage")
    if current is None:
        return Projection(root=incoming, outcome="created")
    if incoming.config_rev <= current.config_rev:
        return Projection(root=None, outcome="stale")
    root = incoming
    kept = incoming.locator.identity() != current.locator.identity()
    if kept:
        root = replace(root, locator=current.locator)
    if current.ingest_state is IngestState.DELETED:
        root = replace(root, ingest_state=IngestState.DELETED, deletion_mode=current.deletion_mode)
    # Reads are revoked only by an explicit revoke, never by a connector event.
    root = replace(root, read_state=current.read_state)
    return Projection(root=root, outcome="updated", locator_kept=kept)


def managed_root(root_id: str, tenant_id: str, *, bucket: str, region: str) -> StorageRoot:
    """A reserved platform root for one tenant. Always enabled and readable."""
    if root_id not in MANAGED_ROOT_IDS:
        raise ValueError(f"{root_id!r} is not a managed root")
    return StorageRoot(
        root_id=root_id,
        tenant_id=tenant_id,
        locator=Locator(provider="s3", bucket=bucket, region=region, ownership="managed"),
        config_rev=1,
        name=root_id,
        upload_permission="read_write",
    )


# ---------------------------------------------------------------------------
# Intake through a connector root ("Paused intake waits").
# ---------------------------------------------------------------------------

#: Retryable: the root is paused, mid-transition or not projected yet. The connector
#: worker keeps the message and tries again later; it is never a processing failure.
ROOT_NOT_ACCEPTING = "ROOT_NOT_ACCEPTING"
#: Permanent: the connector was deleted. The worker drops the message.
ROOT_DELETED = "ROOT_DELETED"
#: Permanent: the object is not in the connector's bucket and prefix.
LOCATION_OUTSIDE_ROOT = "LOCATION_OUTSIDE_ROOT"


@dataclass(frozen=True)
class IntakeRefusal:
    code: str
    status: int
    message: str
    retryable: bool


def intake_refusal(
    root: StorageRoot | None,
    *,
    connector_id: str,
    root_id: str,
    key: str,
    new_location: bool,
) -> IntakeRefusal | None:
    """Why a registration through ``connector_id`` must be refused, or ``None``.

    Applies to a registration that names a connector. Its object must be in that
    connector's own root (``rootId`` equal to the connector id) and inside the root's
    prefix, in any state: a worker can never register another root's objects under its
    connector. A *new* Location also needs the root to accept intake; re-registering an
    existing Location (the checksum worker attaching a hash) is not intake and is
    allowed while the root is paused. Nothing registers through a source root.
    """
    if root_id != connector_id or is_source_root_id(root_id) or (root and root.is_source):
        return IntakeRefusal(
            LOCATION_OUTSIDE_ROOT,
            422,
            f"connector {connector_id} may only register objects in its own root",
            retryable=False,
        )
    if root is None:
        # The connector's ConnectorCreated has not been projected yet, or the id is not
        # this tenant's. Both clear up or stay refused; neither registers anything.
        return IntakeRefusal(
            ROOT_NOT_ACCEPTING,
            409,
            f"connector {connector_id} has no storage root yet",
            retryable=True,
        )
    if not root.key_in_scope(key):
        return IntakeRefusal(
            LOCATION_OUTSIDE_ROOT,
            422,
            f"the object is outside connector {connector_id}'s prefix",
            retryable=False,
        )
    if not new_location:
        return None
    if root.ingest_state is IngestState.DELETED:
        return IntakeRefusal(
            ROOT_DELETED, 410, f"connector {connector_id} was deleted", retryable=False
        )
    if not root.accepts_intake:
        return IntakeRefusal(
            ROOT_NOT_ACCEPTING,
            409,
            f"connector {connector_id} is not accepting new objects",
            retryable=True,
        )
    return None


# ---------------------------------------------------------------------------
# Locations named by root and key.
# ---------------------------------------------------------------------------

#: The root a request names does not exist for the tenant.
ROOT_NOT_FOUND = "ROOT_NOT_FOUND"
#: The root's reads were revoked.
ROOT_NOT_READABLE = "ROOT_NOT_READABLE"


@dataclass(frozen=True)
class ResolvedLocation:
    """A Location request's root and key, with what the server derives from the root.

    ``uri`` is the provider's canonical address (``s3://bucket/key``). It is never sent
    by a caller: it is derived from the tenant's own root, so it cannot name a bucket
    outside it. It still keys the location pointer and appears in responses and events.
    """

    root_id: str
    key: str
    object_version_id: str | None
    provider: str
    bucket: str
    uri: str
    #: ``managed`` for the CloudFront-served Derived bucket, else ``connector`` (presigned).
    origin: str


class LocationRefused(ValueError):
    def __init__(self, code: str, status: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message


def resolve_location(
    root: StorageRoot | None, *, root_id: str, key: str, object_version_id: str | None = None
) -> ResolvedLocation:
    """Resolve a requested ``{rootId, key}`` against the tenant's root.

    Raises:
        LocationRefused: ``ROOT_NOT_FOUND`` (422) when the tenant has no such root,
            ``ROOT_NOT_READABLE`` (422) when its reads were revoked, and
            ``LOCATION_OUTSIDE_ROOT`` (422) when the key is outside the root's prefix or
            its tenant's part of a shared root. A source root is refused with
            ``ROOT_NOT_READABLE``: it is a record of where files came from and holds no
            bytes Media Lake reads, so no request may name it.
    """
    if root is None or root.root_id != root_id:
        raise LocationRefused(ROOT_NOT_FOUND, 422, f"no storage root {root_id!r}")
    if root.is_source:
        raise LocationRefused(
            ROOT_NOT_READABLE, 422, f"storage root {root_id!r} is a source record, not storage"
        )
    if not root.readable:
        raise LocationRefused(ROOT_NOT_READABLE, 422, f"storage root {root_id!r} is revoked")
    if not root.tenant_owns_key(key):
        raise LocationRefused(
            LOCATION_OUTSIDE_ROOT, 422, f"the key is outside storage root {root_id!r}"
        )
    provider = root.locator.provider
    if provider != "s3":
        raise LocationRefused(
            ROOT_NOT_FOUND, 422, f"storage root {root_id!r} has no supported provider"
        )
    bucket = root.locator.bucket
    return ResolvedLocation(
        root_id=root_id,
        key=key,
        object_version_id=object_version_id or None,
        provider=provider,
        bucket=bucket,
        uri=f"s3://{bucket}/{key}",
        origin="managed" if root_id == MANAGED_DERIVED else "connector",
    )
