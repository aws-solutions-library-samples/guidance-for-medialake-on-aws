"""Entity index document model — pure Python, no AWS imports.

The OpenSearch document for the tenant's ``entities_{t}`` index, kind ``entity``. ``external_ids``
keeps the dict for display/mapping; ``external_id_values`` is a flat list of
``"source:value"`` strings so the identity-resolution / attribute-search
``multi_match`` can match external ids by value.
"""

from dataclasses import dataclass, field


@dataclass
class EntityIndexDocument:
    """A single entity document for the shared OpenSearch entities index."""

    entity_id: str
    tenant_id: str
    entity_type_id: str
    name: str
    aliases: list[str] = field(default_factory=list)
    #: Collections holding this entity, from the entity's local copy of the Collections
    #: item events (``shared_utilities.collection_membership``).
    collection_ids: list[str] = field(default_factory=list)
    external_ids: dict = field(default_factory=dict)
    external_id_values: list[str] = field(default_factory=list)
    status: str = "active"
    origin: str | None = None
    confidence: float | None = None
    #: Identity model. Indexed so browse and search can
    #: filter and facet on them — and so ``lifecycleState`` can EXCLUDE ``draft``
    #: and ``merged`` before pagination, which is the only place that filter can be
    #: applied without returning short pages.
    #:
    #: ``None`` on every non-person entity, and the query side treats a missing
    #: value as visible: a lifecycle filter that dropped every location would be a
    #: worse bug than the one it fixes.
    identity_kind: str | None = None
    lifecycle_state: str | None = None
    verification_state: str | None = None
    merged_into: str | None = None
    #: ``live`` or ``final`` for an interview analysed from a live source, ``None`` for every other entity.
    #: First-class because entity ``metadata`` is not indexed wholesale, so the
    #: search facet and the entity badge need it as its own keyword.
    analysis_status: str | None = None
    asset_count: int = 0
    relationship_count: int = 0
    #: The linked asset representing the entity visually (entity cards). Carried
    #: so search-mode (``?q=``) list responses can resolve a thumbnail the same
    #: way browse mode does. Refreshed on the entity's next reindex (the
    #: explicit PUT emits EntityUpdated; the link-time auto-assign is picked up
    #: by any later entity event), so it may briefly lag DynamoDB.
    primary_asset_id: str | None = None
    #: The resolved EXPLICIT key art — the type's Presentation ``thumbnail_field``
    #: binding, already walked against the entity's metadata.
    #:
    #: Carried because the resolution helper needs ``metadata`` to walk that binding
    #: and this document does not have it, so in search mode arm 1 could never hit:
    #: the same entity showed a curator's chosen key art while browsing and the
    #: primary asset's thumbnail while searching. Indexing the RESOLVED string rather
    #: than the whole ``metadata`` map keeps the mapping bounded — tenant metadata
    #: keys are author-defined, so indexing them wholesale invites a dynamic-mapping
    #: explosion.
    #:
    #: Safe to denormalize precisely because it is a CURATED value: it changes only
    #: when a human edits the entity, which already emits ``EntityUpdated``. That is
    #: the opposite of the asset thumbnail, which pipelines produce asynchronously and
    #: which is therefore resolved at read time.
    key_art_thumbnail: str | None = None
    #: ``name`` lowercased, the name sort key (``domain.metadata_fields.sort_key``).
    name_sort: str = ""
    #: The entity type's own metadata fields as nested ``{k, s|n|b}`` rows, for
    #: server-side filter, sort and facets (``domain/metadata_fields.py``). The trash
    #: document leaves them out.
    metadata_fields: list[dict] = field(default_factory=list)
    #: The type's value split into named keys (typed paths ``metadata.{ns}.{name}``, mapped only
    #: for a flagged field) and, for an open type with its loose-blob switch on, the loose keys
    #: in ``metadata.{ns}._loose``. Empty for a type that indexes neither.
    metadata: dict = field(default_factory=dict)
    #: Actor that created the entity (CORE ``created_by``). Mapped keyword.
    created_by: str | None = None
    #: Trash fields: present only while the entity is in Trash. ``purge_at``
    #: is fixed when the entity is trashed.
    deleted_at: str | None = None
    purge_at: str | None = None
    created_at: str = ""
    updated_at: str = ""
    indexed_at: str = ""
