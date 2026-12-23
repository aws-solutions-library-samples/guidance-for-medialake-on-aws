"""Audit domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class FgacDenial:
    """Event emitted when OpenSearch returns a 403 FGAC denial."""

    #: EventsV2 group: none — a denial is telemetry, and grouping by tenant would let
    #: one bad record hold back every later denial for that tenant.
    event_group_by: ClassVar[str | None] = None

    tenant_id: str
    domain: str
    action: str
    resource_scope: str
    source: str = field(default="media-lake.audit", init=False)
    detail_type: str = field(default="FgacDenial", init=False)
    activity: ClassVar[dict] = {
        "action": "denied",
        "resource_type": "index",
        "resource_id": "resource_scope",
        # A scoping or role-mapping defect in the audit service's own role, never a
        # user error: an anomaly to investigate.
        "severity": "error",
    }
    outcome: str = field(default="DENY", init=False)
    reason: str = field(default="FGAC_DENY", init=False)


@dataclass
class TenantDataErased:
    """Erasure-completion ack for the tenant-deletion cascade.

    Published by the audit deprovision worker after it applies the compliance
    retention policy to a deleted tenant's audit records (DynamoDB rows + the
    FGAC OpenSearch indices). ``action`` records whether records were ``erased``
    or ``retained`` per policy so the cross-domain erasure verification has an auditable outcome.
    """

    #: EventsV2 group: the tenant — erasure acks and their verification are ordered
    #: per tenant, and there is one per domain per deleted tenant.
    event_group_by: ClassVar[str | None] = "tenant_id"

    tenant_id: str = ""
    domain: str = "audit"
    action: str = "erased"  # "erased" | "retained" (per compliance policy)
    records_deleted: int = 0
    erasure_contract_version: str = "1"
    source: str = field(default="media-lake.audit", init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }


@dataclass
class TenantErasureVerified:
    """Cross-domain erasure verification result.

    Emitted after the audit domain observes the domain erasure acks
    (``TenantDataErased`` from every domain in ``EXPECTED_ERASURE_DOMAINS``) for
    a deleted tenant. ``verified`` is True when every expected domain acked and no
    remnants were found; ``missing_domains`` lists domains that never acked (an
    incomplete cascade to investigate).
    """

    #: EventsV2 group: the tenant — erasure acks and their verification are ordered
    #: per tenant, and there is one per domain per deleted tenant.
    event_group_by: ClassVar[str | None] = "tenant_id"

    tenant_id: str = ""
    verified: bool = False
    acked_domains: tuple[str, ...] = ()
    missing_domains: tuple[str, ...] = ()
    erasure_contract_version: str = "1"
    source: str = field(default="media-lake.audit", init=False)
    detail_type: str = field(default="TenantErasureVerified", init=False)
    activity: ClassVar[dict] = {
        "action": "verified",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
    }
