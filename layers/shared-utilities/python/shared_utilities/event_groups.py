"""EventsV2 ``EventGroupId`` and ``DeduplicationId`` for platform events.

**Group.** A FIFO subscriber delivers in publish order *within an event group*, and
one undeliverable event holds back only its own group. So the group is the smallest
unit whose order matters — the aggregate the event is about — never the tenant (one
poison event would stall the tenant, and a group is capped at 1,500 events+KB/s).
The key is ``{tenant}:{aggregate}:{id}``, e.g. ``t-1:asset:a-9``.

Resolution, first match wins:

1. an explicit ``event_group_by`` on the event dataclass — the name of the field to
   group by, or ``None`` for "no order needed" (a group of one);
2. the source's aggregate fields in :data:`AGGREGATE_FIELDS_BY_SOURCE`, in order;
3. otherwise a group of one (the event id). Unknown sources never share a group by
   accident: a wrong shared group costs head-of-line blocking, a missing one costs
   nothing because nothing consumes it in order yet.

The group id is **not** encrypted with a customer-managed bus key, so it carries ids
only, never names or payload. It is at most 128 characters and only uses characters
an SQS FIFO ``MessageGroupId`` accepts; anything else is hashed.

**Deduplication.** EventsV2 suppresses a duplicate publish for five minutes, per
account and group, **regardless of detail type**. ``publish_detail`` keeps a
caller's ``event_id`` (workers forward upstream facts), so the bare event id would
make a forwarded event with a new detail type come back ``DEDUPLICATED`` and vanish.
The key therefore binds all three: ``sha256(source|detail_type|event_id)``.

Pure Python, no AWS imports.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

#: EventsV2 / SQS FIFO limit on the group id.
MAX_GROUP_ID_LENGTH = 128

#: Characters an SQS FIFO ``MessageGroupId`` accepts: alphanumerics and ASCII
#: punctuation. A subscriber copies the event group into the queue's group id, so the
#: stricter of the two rules applies.
_SAFE = re.compile(r"^[A-Za-z0-9!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~]+$")

#: Sentinel ``event_group_by`` value meaning "order does not matter for this event".
UNGROUPED = None

#: "The event class declares no ``event_group_by``" — distinct from ``None``.
NOT_DECLARED: Any = object()

#: Per source, the fields naming the aggregate an event is about, most specific
#: first. Field names drop ``_id`` to form the key's middle segment. ``tenant_id``
#: last means "the tenant is the aggregate" for that source's tenant-lifecycle and
#: erasure events — low-volume, and their order relative to each other matters.
#: Sources with no entry (audit, auth, platform, drift, fanout, …) are
#: telemetry-shaped: every event is its own group.
AGGREGATE_FIELDS_BY_SOURCE: Mapping[str, tuple[str, ...]] = {
    "media-lake.assets": (
        "asset_id",
        "source_asset_id",
        "canonical_asset_id",
        "representation_id",
        # Download jobs: one group per job, so restore → ready/failed stay ordered.
        "job_id",
    ),
    "media-lake.media": ("asset_id",),
    "media-lake.storage": ("asset_id", "location_id"),
    "media-lake.uploads": ("upload_session_id", "asset_id"),
    "media-lake.comments": ("asset_id", "annotation_id"),
    "media-lake.collections": ("collection_id", "type_id"),
    "media-lake.entities": (
        "entity_id",
        "canonical_entity_id",
        "view_id",
        "relationship_id",
        "type_id",
        "collection_id",
        "tenant_id",
    ),
    "media-lake.pipelines": (
        "execution_id",
        "pipeline_run_id",
        "run_group_id",
        "batch_id",
        "pipeline_id",
    ),
    "media-lake.nodes": ("pipeline_run_id", "execution_id", "node_id", "block_id", "job_id"),
    "media-lake.schema": ("schema_id", "block_id", "namespace", "profile_id"),
    "media-lake.connectors": ("connector_id",),
    "media-lake.users": ("user_id", "tenant_id"),
    "media-lake.me": ("user_id", "tenant_id"),
    "media-lake.teams": ("team_id", "tenant_id"),
    "media-lake.permissions": ("permission_set_id", "principal_id"),
    "media-lake.tenants": ("tenant_id",),
    "media-lake.reviews": ("review_id", "type_id", "queue_id", "filter_id"),
    "media-lake.search": ("index_id", "provider_id", "profile_id"),
    "media-lake.indexes": ("index_id",),
    "media-lake.models": ("model_id", "job_id", "invocation_id"),
    "media-lake.prompts": ("prompt_id",),
    "media-lake.agents": ("agent_id", "skill_id", "session_id"),
    "media-lake.integrations": ("integration_id",),
    "media-lake.dashboard": ("dashboard_id", "tenant_id"),
    "media-lake.notifications": ("recipient_user_id", "user_id"),
    "media-lake.templates": (
        "template_id",
        "package_id",
        "standalone_resource_id",
        "tenant_id",
    ),
    "media-lake.webhooks": ("endpoint_id",),
    "media-lake.config": ("satellite_id", "profile_id", "user_id", "tenant_id"),
}


def _stem(field_name: str) -> str:
    return field_name[: -len("_id")] if field_name.endswith("_id") else field_name


def _bounded(key: str, *, tenant: str, stem: str) -> str:
    if len(key) <= MAX_GROUP_ID_LENGTH and _SAFE.match(key):
        return key
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:40]
    safe_tenant = tenant if _SAFE.match(tenant) and len(tenant) <= 64 else "h"
    return f"{safe_tenant}:{stem}:h:{digest}"[:MAX_GROUP_ID_LENGTH]


def group_key(tenant_id: str | None, aggregate: str, value: Any) -> str:
    """Build a bounded ``{tenant}:{aggregate}:{value}`` group id."""
    tenant = str(tenant_id or "_")
    stem = _stem(aggregate)
    return _bounded(f"{tenant}:{stem}:{value}", tenant=tenant, stem=stem)


def resolve_event_group(
    source: str,
    detail: Mapping[str, Any],
    *,
    event_id: str,
    group_by: str | None = NOT_DECLARED,
) -> str:
    """The EventsV2 ``EventGroupId`` for one event (see the module docstring).

    ``group_by``: the event class's ``event_group_by`` — a field name, ``None`` for
    a group of one, or :data:`NOT_DECLARED` (the default) when it declares nothing.
    """
    tenant = detail.get("tenant_id")
    if group_by is None:
        return group_key(tenant, "event", event_id)
    if group_by is not NOT_DECLARED:
        value = detail.get(group_by)
        if value not in (None, ""):
            return group_key(tenant, group_by, value)
        return group_key(tenant, "event", event_id)
    for field_name in AGGREGATE_FIELDS_BY_SOURCE.get(source, ()):
        value = detail.get(field_name)
        if value not in (None, "") and not isinstance(value, (dict, list)):
            return group_key(tenant, field_name, value)
    return group_key(tenant, "event", event_id)


def deduplication_id(source: str, detail_type: str, event_id: str) -> str:
    """The EventsV2 ``DeduplicationId``: ``sha256(source|detail_type|event_id)``."""
    return hashlib.sha256(f"{source}|{detail_type}|{event_id}".encode()).hexdigest()
