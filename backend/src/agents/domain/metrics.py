"""The Agent Fabric metric catalogue and dimension allowlist.

This module is the **single source of truth** for the metrics the Fabric emits
and the dimensions they may carry. The architecture test
``backend/tests/architecture/test_agents_metric_dimensions.py`` asserts the
catalogue is exactly the 43 names below, that every dimension is in the
allowlist, that only ``RunCost``, ``ToolCallsAllowed`` and ``ToolCallsDenied``
carry ``TenantId``, and that ``actorId`` (and other high-cardinality names) are
in no dimension.

A new metric is added to the catalogue **before** it is emitted.

Pure Python, zero AWS imports (AGENTS.md domain rule).
"""

from __future__ import annotations

from typing import Final

#: The metric namespace every Fabric metric is published under
#: (``AgentsServiceConstants.METRIC_NAMESPACE`` in infra). Named
#: here so the domain layer can reference it without reaching into infra.
METRIC_NAMESPACE: Final = "MediaLake/Agents"

#: The metric the per-run redactor increments on a refused run-store write
#: Named so audit/redactor code does not hardcode the string.
RUN_CONTENT_WRITE_REFUSED: Final = "RunContentWriteRefused"

#: The only three metrics that may carry a ``TenantId`` dimension: the
#: metric count is therefore bounded by tenants x 3 plus a constant.
TENANT_SCOPED_METRICS: Final[frozenset[str]] = frozenset(
    {"RunCost", "ToolCallsAllowed", "ToolCallsDenied"}
)

#: Every dimension name a Fabric metric may carry. ``TenantId`` is
#: confined to ``TENANT_SCOPED_METRICS`` above; every other name is a bounded
#: enum. ``actorId`` is deliberately ABSENT — it is a log-line identifier only
#: never a metric dimension.
DIMENSION_ALLOWLIST: Final[frozenset[str]] = frozenset(
    {
        "TenantId",
        "Component",  # api, worker, interceptor, authorizer, runtime
        "Kind",  # RunKind / InterruptKind
        "Status",  # RunStatus terminal values
        "Reason",  # terminalReason values
        "Code",  # FabricErrorCode and MCP codes
        "ModelProfileId",  # the registry's ids
        "Target",  # deployment, server, run, action
        "Gateway",  # internal, external
        "Outcome",  # allowed, refused, answered, expired, abandoned
        "Currency",  # ISO currency of a priced fact
        "To",  # Health value a HealthChanges metric moved to
    }
)

#: The 43-name catalogue: each metric name mapped to the dimension
#: names it carries (and no others), grouped by the component that emits it.
METRIC_CATALOGUE: Final[dict[str, tuple[str, ...]]] = {
    # Policy and tool-call decisions (interceptor).
    "PolicyDecisionLatency": ("Component", "Gateway"),
    "ToolCallsAllowed": ("TenantId", "Gateway"),
    "ToolCallsDenied": ("TenantId", "Gateway", "Code"),
    # Gateway / authorizer.
    "GatewayDelegatedCalls": ("Component",),
    "GatewayAuthRefusals": ("Component", "Code"),
    "FailClosedRefusals": ("Component",),
    "RunIndexMisses": ("Component",),
    # Run lifecycle (RunService).
    "RunStarts": ("Kind",),
    "RunStartFailures": ("Kind", "Reason"),
    "RuntimeNotStarted": ("Kind",),
    "RuntimeNotResumed": ("Kind",),
    "RunsEnded": ("Kind", "Status", "Reason"),
    # Interrupts.
    "InterruptsOpened": ("Kind",),
    "InterruptsResolved": ("Kind", "Outcome"),
    "InterruptsOpen": (),
    "InterruptOldestAgeSeconds": (),
    # OAuth.
    "OAuthAttemptsStarted": (),
    "OAuthAttemptsCompleted": (),
    "OAuthAttemptsAbandoned": (),
    # Targets and health.
    "TargetSyncs": (),
    "TargetSyncFailures": (),
    "HealthChanges": ("Target", "To"),
    "UnhealthyDeployments": (),
    "UnhealthyServers": (),
    # Notifications, teams, pricing, reconciliation.
    "NotificationTruncations": (),
    "TeamLookupFailures": (),
    "PriceUnavailableFacts": (),
    "OutcomeUnknownActions": (),
    "MissingTerminalRecords": ("Target",),
    # Cost.
    "RunCost": ("TenantId", "Currency"),
    # Performance timings.
    "FirstTokenOverheadMs": (),
    "ModelFirstTokenMs": ("ModelProfileId",),
    "RunStartMs": (),
    "ContextFetchAndStartMs": (),
    "ToolCallRoundTripMs": ("Gateway",),
    "ToolCallOverheadMs": ("Gateway",),
    # Scalability counters.
    "GatewayTargets": ("Gateway",),
    "RuntimeSessionsStarted": (),
    "SemanticSearches": ("Gateway",),
    "AdminListGroupsForUserPages": (),
    # Security.
    "ExternalTokenOnConsoleRoute": ("Component",),
    "RunContentWriteRefused": ("Component",),
    "RunContentReads": ("Outcome",),
}
