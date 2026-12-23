"""The two events the content-index reconciler publishes. Pure, no AWS imports.

Contracts: ``contracts/events/content-index-reconciled.schema.json`` and
``tenant-data-erased.schema.json`` (design section 10). Both go out on
``media-lake.indexes`` through ``shared_utilities.events.publish_event``.

``ContentIndexReconciled`` is emitted at the end of every run that reaches step 9, even when
nothing changed, so a consumer that missed one is healed by the next sweep. It is measured
against the EventBridge entry limit before it is published: an oversize detail fails the run,
so the FIFO message is retried and dead-lettered instead of the event being lost.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar

__all__ = [
    "ERASURE_DOMAIN",
    "EVENT_SOURCE",
    "ContentIndexReconciled",
    "TenantDataErased",
    "detail_bytes",
]

EVENT_SOURCE = "media-lake.indexes"

#: The erasure domain the indexes service acknowledges with (design 7.7).
ERASURE_DOMAIN = "indexes"


@dataclass(frozen=True)
class ContentIndexReconciled:
    """One run of one (family, tenant) finished.

    Attributes:
        tenant_id: The tenant.
        family: ``assets``, ``entities`` or ``vectors``.
        state: The row's state after the run: ``active``, ``pending-schemas`` or
            ``refused-capacity``.
        revision: The row's write counter after the run.
        mapped_fields: The index's total-fields count after the run (0 when not measured).
        paths_added: Paths that are mapped and still backfilling.
        paths_ready: Paths that became ready during this run. A mapped path absent from
            ``paths_added`` is ready.
        flagged_paths: ``{namespace.path: {kind, type, searchable, filterable, sortable}}``
            for every flagged block path, so search derives bindings without a schema call.
        trigger: Why the run happened: ``publish`` (a tenant's own block publish),
            ``platform-publish`` (the fan-out of a block published under the reserved
            platform tenant), ``lifecycle``, ``sweep`` or ``deploy``. A consumer that must
            act only after a platform publish reads it, because the event is also emitted by
            every periodic sweep.
    """

    tenant_id: str
    family: str
    state: str
    revision: int
    mapped_fields: int = 0
    paths_added: list[str] = field(default_factory=list)
    paths_ready: list[str] = field(default_factory=list)
    flagged_paths: dict[str, Any] = field(default_factory=dict)
    trigger: str = ""
    source: str = field(default=EVENT_SOURCE, init=False)
    detail_type: str = field(default="ContentIndexReconciled", init=False)
    activity: ClassVar[None] = (
        None  # per-run reconciler fact for projections, emitted every sweep even when nothing changed; not user activity
    )
    #: Ordered per tenant: the activation step set and the binding deriver both read a
    #: tenant's runs in order, and ``revision`` orders runs within a family.
    event_group_by: ClassVar[str | None] = "tenant_id"


@dataclass(frozen=True)
class TenantDataErased:
    """The indexes erasure acknowledgement for one family of a deleted tenant.

    Published directly rather than through an outbox: the indexes it reports on are gone
    and there is no row left to carry an intent.
    """

    tenant_id: str
    family: str
    erased: list[str] = field(default_factory=list)
    erased_at: str = ""
    domain: str = ERASURE_DOMAIN
    source: str = field(default=EVENT_SOURCE, init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    #: Grouped with the tenant's other cascade acknowledgements.
    event_group_by: ClassVar[str | None] = "tenant_id"
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }


def detail_bytes(event: ContentIndexReconciled) -> int:
    """The serialised size of the event's detail, with the publisher's compact separators."""
    detail = {k: v for k, v in asdict(event).items() if k not in ("source", "detail_type")}
    return len(json.dumps(detail, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
