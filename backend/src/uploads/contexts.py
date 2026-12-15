"""Upload context registry.

An *upload context* declares — server-side — how bytes are validated, where they
land, whether they become a library asset, who registers them, and how long they
live. The client names a context (``asset``, ``scratch``, …) but never a raw
bucket/prefix: the destination is derived from the authenticated identity so a
caller cannot write outside their own tenant/user prefix (the server-authoritative
destination property, generalizing the existing server-authoritative-``s3Key``
guard).

Contexts are config-driven: per-context knobs (key prefix, TTL, allowed types)
resolve from ``config`` so a deployment can override defaults without code change.

Contexts: ``asset``, ``scratch`` (ephemeral, no registrant), ``shared_media``
and ``user_media`` (generated media), and the target-addressed ``connector`` and
``alias``. A ``portal`` context is not defined yet; the registry is the extension
point.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from config import (
    ASSET_ALLOWED_TYPE_PREFIXES,
    MAX_ASSET_SIZE,
    SCRATCH_KEY_PREFIX,
    SCRATCH_TTL,
    SHARED_MEDIA_KEY_PREFIX,
    UPLOAD_SESSION_TTL,
    USER_MEDIA_KEY_PREFIX,
)


class Registrant(str, Enum):
    """Who turns a landed object into a library asset (if anyone).

    - ``CONNECTOR``: the object lands in a bucket a connector watches (the
      managed uploads bucket or a connector-owned one) and the connector worker
      registers it from the S3 event, which is also what raises ``ObjectIngested``
      for the default pipelines. Uploads never calls the registration core, so an
      object is registered once.
    - ``NONE``: no registration at all — scratch/ephemeral uploads.
    """

    CONNECTOR = "connector"
    NONE = "none"


class KeyScope(str, Enum):
    """Who a landed object belongs to, which decides its key layout.

    Ownership, not merely partitioning. ``SHARED`` exists because a key carrying
    ``{userId}`` asserts personal ownership in the storage layout, and content
    saved into a shared library is not one person's.
    """

    #: ``{prefix}/{tenantId}/{userId}/…`` — a person's own upload.
    USER = "user"
    #: ``{prefix}/{tenantId}/…`` — the tenant owns it; uploader is attribution.
    SHARED = "shared"
    #: ``{prefix}/{userId}/…`` — no tenant segment. No context that builds its
    #: key from ``key_prefix`` uses it (connector/alias take their key from the
    #: target resolution instead).
    LEGACY_USER = "legacy_user"


class UploadContext(str, Enum):
    """The intake contexts Uploads understands."""

    ASSET = "asset"
    SCRATCH = "scratch"
    # Media produced by a generative workflow and kept. Two contexts, one per
    # owner: SHARED_MEDIA is tenant-owned, USER_MEDIA belongs to the saver.
    SHARED_MEDIA = "shared_media"
    USER_MEDIA = "user_media"
    # Target-addressed contexts: minted ONLY by the connector/alias presign
    # routes (edge-ABAC'd on the Connector/UploadAlias instance). They are not
    # directly selectable on the generic presign route — see ``direct_selectable``.
    CONNECTOR = "connector"
    ALIAS = "alias"
    # PORTAL is introduced when the portals service defines its destinations.


@dataclass(frozen=True)
class ContextSpec:
    """Immutable policy for one upload context.

    Attributes:
        context: the context this spec describes.
        key_prefix: top-level S3 key prefix (``user``, ``scratch``, …).
        allowed_type_prefixes: MIME prefixes the context accepts. An EMPTY tuple
            means "accept any type" (scratch is deliberately permissive — it is
            ephemeral agent input, not a catalogued asset).
        max_size: maximum object size in bytes.
        mints_asset: whether a completed upload becomes a library asset.
        registrant: who performs the asset registration (see ``Registrant``).
        retention_ttl: session/object retention in seconds. Drives the DynamoDB
            session TTL (and, for scratch, the S3 lifecycle expiry).
        tenant_scoped_key: whether the S3 key embeds the tenant id
            (``{prefix}/{tenantId}/{userId}/…``) vs. the user-only layout
            (``{prefix}/{userId}/…``). Superseded by ``key_scope`` for contexts
            that set it.
        key_scope: who the object belongs to, which decides the key layout:

            * ``USER`` — ``{prefix}/{tenantId}/{userId}/…``. A person's own upload.
            * ``SHARED`` — ``{prefix}/{tenantId}/…``, no user segment. The tenant
              owns it; the uploader is recorded as attribution only.
            * ``LEGACY_USER`` — ``{prefix}/{userId}/…``, no tenant segment. Kept
              for completeness; no context that builds its key from
              ``key_prefix`` uses it.

            A boolean could not express this once a tenant-owned destination
            existed: "tenant-scoped" and "has a user segment" are independent
            questions, and conflating them is how shared content ends up filed
            under whoever happened to click save.
    """

    context: UploadContext
    key_prefix: str
    allowed_type_prefixes: tuple[str, ...]
    max_size: int
    mints_asset: bool
    registrant: Registrant
    retention_ttl: int
    tenant_scoped_key: bool
    #: Explicit key layout. Defaults to ``None``, in which case it is derived from
    #: ``tenant_scoped_key``.
    key_scope: KeyScope | None = None

    @property
    def resolved_key_scope(self) -> KeyScope:
        """The layout to use, deriving the legacy pair when unset."""
        if self.key_scope is not None:
            return self.key_scope
        return KeyScope.USER if self.tenant_scoped_key else KeyScope.LEGACY_USER

    # Whether the generic ``POST /uploads/presigned-url`` route may mint this
    # context directly. Target-addressed contexts (connector/alias) are False:
    # their destination + per-target Cedar 'upload' grant are resolved by the
    # dedicated declared routes, so accepting them here would bypass the edge
    # ABAC and the prefix-jail resolution.
    direct_selectable: bool = True


_SPECS: dict[UploadContext, ContextSpec] = {
    UploadContext.ASSET: ContextSpec(
        context=UploadContext.ASSET,
        key_prefix=USER_MEDIA_KEY_PREFIX,
        allowed_type_prefixes=tuple(ASSET_ALLOWED_TYPE_PREFIXES),
        max_size=MAX_ASSET_SIZE,
        mints_asset=True,
        registrant=Registrant.CONNECTOR,
        retention_ttl=UPLOAD_SESSION_TTL,
        # user/{tenantId}/{userId}/{uuid8}/{safeName}: a person's own upload in the
        # uploads bucket, under the root the managed intake connector watches.
        tenant_scoped_key=True,
        key_scope=KeyScope.USER,
    ),
    UploadContext.SCRATCH: ContextSpec(
        context=UploadContext.SCRATCH,
        key_prefix=SCRATCH_KEY_PREFIX,
        # Any type: scratch is ephemeral agent/analysis input, not a catalogued
        # asset, so it is not constrained to the media allow-list.
        allowed_type_prefixes=(),
        max_size=MAX_ASSET_SIZE,
        mints_asset=False,
        registrant=Registrant.NONE,
        retention_ttl=SCRATCH_TTL,
        # scratch/{tenantId}/{userId}/… — tenant-scoped so the lifecycle rule and
        # tenant isolation both hold at the key level.
        tenant_scoped_key=True,
    ),
    # Media kept out of a generative workflow. Two contexts differing ONLY in who
    # owns the result, because that is a save-time choice and not a property of how
    # the media was produced.
    #
    # Both land under a root the managed intake connector watches, so a saved clip
    # is registered, indexed and pipeline-processed exactly like an upload — the
    # point of saving is that it stops being a working artifact.
    UploadContext.SHARED_MEDIA: ContextSpec(
        context=UploadContext.SHARED_MEDIA,
        key_prefix=SHARED_MEDIA_KEY_PREFIX,
        allowed_type_prefixes=tuple(ASSET_ALLOWED_TYPE_PREFIXES),
        max_size=MAX_ASSET_SIZE,
        mints_asset=True,
        registrant=Registrant.CONNECTOR,
        retention_ttl=UPLOAD_SESSION_TTL,
        # Unused once key_scope is explicit; kept consistent with the layout.
        tenant_scoped_key=True,
        # shared/{tenantId}/… — no user segment. The tenant owns it and the saver
        # is recorded as attribution, so the key cannot assert that shared library
        # content belongs to whoever happened to click save.
        key_scope=KeyScope.SHARED,
        # Not directly selectable: saving is reached through the models save route,
        # which resolves the destination itself. Leaving it open on the generic
        # presign route would let a caller mint tenant-owned content directly.
        direct_selectable=False,
    ),
    UploadContext.USER_MEDIA: ContextSpec(
        context=UploadContext.USER_MEDIA,
        key_prefix=USER_MEDIA_KEY_PREFIX,
        allowed_type_prefixes=tuple(ASSET_ALLOWED_TYPE_PREFIXES),
        max_size=MAX_ASSET_SIZE,
        mints_asset=True,
        registrant=Registrant.CONNECTOR,
        retention_ttl=UPLOAD_SESSION_TTL,
        tenant_scoped_key=True,
        # user/{tenantId}/{userId}/… — tenant-first, like every other context
        # that builds its key from key_prefix.
        key_scope=KeyScope.USER,
        direct_selectable=False,
    ),
    # Target-addressed contexts. Destination (bucket + prefix-jailed key) comes
    # from the connector/alias resolution in the dedicated routes, so key_prefix
    # is unused; the CONNECTOR WORKER is the registrant (S3-event ingest) — the
    # completion handler must never call the registration core for these (one
    # registrant per object).
    UploadContext.CONNECTOR: ContextSpec(
        context=UploadContext.CONNECTOR,
        key_prefix="",
        allowed_type_prefixes=tuple(ASSET_ALLOWED_TYPE_PREFIXES),
        max_size=MAX_ASSET_SIZE,
        mints_asset=True,
        registrant=Registrant.CONNECTOR,
        retention_ttl=UPLOAD_SESSION_TTL,
        tenant_scoped_key=False,
        direct_selectable=False,
    ),
    UploadContext.ALIAS: ContextSpec(
        context=UploadContext.ALIAS,
        key_prefix="",
        allowed_type_prefixes=tuple(ASSET_ALLOWED_TYPE_PREFIXES),
        max_size=MAX_ASSET_SIZE,
        mints_asset=True,
        registrant=Registrant.CONNECTOR,
        retention_ttl=UPLOAD_SESSION_TTL,
        tenant_scoped_key=False,
        direct_selectable=False,
    ),
}


def get_context_spec(context: str | None) -> ContextSpec:
    """Resolve a context name to its spec.

    A missing/empty context defaults to ``asset`` so existing callers that send no
    ``context`` field behave exactly as before.

    Raises:
        ValueError: if ``context`` is a non-empty unknown value.
    """
    if not context:
        return _SPECS[UploadContext.ASSET]
    try:
        key = UploadContext(context)
    except ValueError as exc:
        raise ValueError(f"Unknown upload context: {context!r}") from exc
    return _SPECS[key]
