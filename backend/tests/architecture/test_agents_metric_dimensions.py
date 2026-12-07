"""Architecture test: the Agent Fabric metric catalogue and dimension allowlist.

The Fabric emits **exactly the metrics in the catalogue**, named in PascalCase,
each with the dimensions listed and no others. Only `RunCost`,
`ToolCallsAllowed` and `ToolCallsDenied` carry `TenantId`; every other dimension
is a bounded enum, and `actorId` is in no dimension at all.

The catalogue and the allowlist are a fixture beside the emitter:
``backend/src/agents/domain/metrics.py`` holds ``METRIC_CATALOGUE`` (name ->
allowed dimension names) and ``DIMENSION_ALLOWLIST`` (every dimension name a
metric may carry). This test is the structural guard that keeps the two honest.

"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

_PASCAL_CASE = re.compile(r"^[A-Z][A-Za-z0-9]*$")

# Only these three metrics may carry TenantId (keeps the metric
# count bounded by tenants x 3 plus a constant).
_TENANT_SCOPED_METRICS = {"RunCost", "ToolCallsAllowed", "ToolCallsDenied"}

# A dimension name that must never appear anywhere (actorId is
# a log-line identifier only, never a metric dimension).
_FORBIDDEN_DIMENSIONS = {"actorId", "ActorId", "UserId", "RunId", "SessionId", "ToolName"}

# The 43-name catalogue (the observability requirements). Named
# here so this test fails if metrics.py drops, renames or re-dimensions one.
_EXPECTED_METRICS = {
    "PolicyDecisionLatency",
    "ToolCallsAllowed",
    "ToolCallsDenied",
    "GatewayDelegatedCalls",
    "GatewayAuthRefusals",
    "FailClosedRefusals",
    "RunIndexMisses",
    "RunStarts",
    "RunStartFailures",
    "RuntimeNotStarted",
    "RuntimeNotResumed",
    "RunsEnded",
    "InterruptsOpened",
    "InterruptsResolved",
    "InterruptsOpen",
    "InterruptOldestAgeSeconds",
    "OAuthAttemptsStarted",
    "OAuthAttemptsCompleted",
    "OAuthAttemptsAbandoned",
    "TargetSyncs",
    "TargetSyncFailures",
    "HealthChanges",
    "UnhealthyDeployments",
    "UnhealthyServers",
    "NotificationTruncations",
    "TeamLookupFailures",
    "PriceUnavailableFacts",
    "OutcomeUnknownActions",
    "MissingTerminalRecords",
    "RunCost",
    "FirstTokenOverheadMs",
    "ModelFirstTokenMs",
    "RunStartMs",
    "ContextFetchAndStartMs",
    "ToolCallRoundTripMs",
    "ToolCallOverheadMs",
    "GatewayTargets",
    "RuntimeSessionsStarted",
    "SemanticSearches",
    "AdminListGroupsForUserPages",
    "ExternalTokenOnConsoleRoute",
    "RunContentWriteRefused",
    "RunContentReads",
}


def _load_metrics_module():
    """Load domain/metrics.py by path, so the Lambda-flat ``domain`` package of a
    sibling suite never shadows it (same technique as test_enums.py)."""
    path = Path(__file__).resolve().parents[2] / "src" / "agents" / "domain" / "metrics.py"
    spec = importlib.util.spec_from_file_location("archtest_agents_metrics", path)
    assert spec and spec.loader, f"cannot build import spec for {path}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_metric_catalogue_T17():
    """Every catalogued metric is PascalCase, and the set is exactly the catalogue."""
    metrics = _load_metrics_module()
    catalogue = metrics.METRIC_CATALOGUE

    assert isinstance(catalogue, dict) and catalogue, "METRIC_CATALOGUE must be a non-empty dict"

    for name in catalogue:
        assert _PASCAL_CASE.match(name), f"metric {name!r} is not PascalCase"

    names = set(catalogue)
    missing = _EXPECTED_METRICS - names
    extra = names - _EXPECTED_METRICS
    assert not missing, f"catalogue is missing metrics: {sorted(missing)}"
    assert not extra, f"catalogue carries metrics not in the catalogue: {sorted(extra)}"


def test_dimension_allowlist_BR22_10():
    """Every metric's dimensions are in the allowlist; TenantId is confined to the
    three cost/tool metrics; actorId and other high-cardinality names are banned."""
    metrics = _load_metrics_module()
    catalogue = metrics.METRIC_CATALOGUE
    allowlist = set(metrics.DIMENSION_ALLOWLIST)

    assert allowlist, "DIMENSION_ALLOWLIST must be non-empty"
    assert not (allowlist & _FORBIDDEN_DIMENSIONS), (
        f"the allowlist carries a forbidden high-cardinality dimension: "
        f"{sorted(allowlist & _FORBIDDEN_DIMENSIONS)}"
    )

    for name, dimensions in catalogue.items():
        dims = set(dimensions)
        unknown = dims - allowlist
        assert not unknown, (
            f"metric {name!r} uses dimensions not in the allowlist: {sorted(unknown)}"
        )
        assert not (dims & _FORBIDDEN_DIMENSIONS), (
            f"metric {name!r} carries a forbidden dimension: {sorted(dims & _FORBIDDEN_DIMENSIONS)}"
        )
        if "TenantId" in dims:
            assert name in _TENANT_SCOPED_METRICS, (
                f"metric {name!r} carries TenantId but only {sorted(_TENANT_SCOPED_METRICS)} may"
            )

    # Every tenant-scoped metric that exists really does carry TenantId.
    for name in _TENANT_SCOPED_METRICS:
        assert "TenantId" in set(catalogue[name]), f"{name} must carry TenantId"
