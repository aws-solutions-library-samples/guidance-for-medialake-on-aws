"""Deployments, capabilities and routing (tests first).

Covers capability resolution, operator deployment changes,
Router tiers with weighted, regional and tenant routing, framework
portability, the health thresholds, the run-start
observation RunService records, the runtime-profile list and
the 5-minute health worker's per-deployment decision.

"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

_UNIT = Path(__file__).resolve().parent
if str(_UNIT) not in sys.path:
    sys.path.insert(0, str(_UNIT))

from domain import agents_registry as ar  # noqa: E402
from domain import errors as e  # noqa: E402
from domain import health as h  # noqa: E402
from domain import models as m  # noqa: E402
from domain import router as rtr  # noqa: E402
from runs_fakes import build_service, chat_start_request, ingest_batch  # noqa: E402
from test_agents_registry import (  # noqa: E402
    FakeAgentRepo,
    _repo_with_refs,
    _version_input,
)
from test_router import FakeDeploymentRepo, _dep  # noqa: E402
from workers.deployment_health import logic as dh  # noqa: E402

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
OPERATOR = {"platform.agents:manage", "agents:manage", "agents:read"}
TENANT_ADMIN = {"agents:manage", "agents:read"}


def _iso(dt: datetime) -> str:
    return dt.isoformat()


# =============================================================================
# Router: weighted, regional and tenant routing, portability
# =============================================================================


def _chat(dep_id: str, **kw) -> m.AgentDeployment:
    return _dep(dep_id, inbound=m.DeploymentInbound.JWT, protocol=m.DeploymentProtocol.AGUI, **kw)


def test_weighted_pick_splits_traffic_by_weight_BR15_3() -> None:
    repo = FakeDeploymentRepo()
    repo.add(_chat("dep-a", weight=90))
    repo.add(_chat("dep-b", weight=10))
    # The draw is in [0, 1); cumulative weights in id order: a = [0, 0.9), b = [0.9, 1).
    picks = {
        draw: rtr.Router(repo, served_regions=["us-east-1"], rng=lambda d=draw: d)
        .pick("agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="t-1")
        .deployment_id
        for draw in (0.0, 0.5, 0.899, 0.9, 0.999)
    }
    assert picks == {0.0: "dep-a", 0.5: "dep-a", 0.899: "dep-a", 0.9: "dep-b", 0.999: "dep-b"}


def test_weight_zero_and_lower_tier_get_no_runs_BR15_3() -> None:
    repo = FakeDeploymentRepo()
    repo.add(_chat("dep-canary", weight=0))
    repo.add(_chat("dep-degraded", health=m.Health.DEGRADED, weight=100))
    repo.add(_chat("dep-main", weight=5))
    for draw in (0.0, 0.99):
        router = rtr.Router(repo, served_regions=["us-east-1"], rng=lambda d=draw: d)
        assert router.pick(
            "agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="t"
        ).deployment_id == ("dep-main")


def test_regional_and_tenant_routing_BR15_3() -> None:
    repo = FakeDeploymentRepo()
    repo.add(_chat("dep-eu", region="eu-west-1"))
    repo.add(_chat("dep-acme", tenant_routing=["acme"]))
    repo.add(_chat("dep-all", weight=1, health=m.Health.UNKNOWN))
    router = rtr.Router(repo, served_regions=["us-east-1"], rng=lambda: 0.0)
    # acme gets its routed deployment (healthy tier); others fall to the
    # unknown-tier shared one; the unserved region is never a candidate.
    assert router.pick("agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="acme").deployment_id == (
        "dep-acme"
    )
    assert router.pick(
        "agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="other"
    ).deployment_id == ("dep-all")
    eu = rtr.Router(repo, served_regions=["eu-west-1"], rng=lambda: 0.0)
    assert eu.pick("agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="x").deployment_id == "dep-eu"


def test_framework_is_not_a_routing_input_BR15_6() -> None:
    repo = FakeDeploymentRepo()
    other = _chat("dep-langgraph").model_copy(
        update={"framework": "langgraph", "runtime_profile_id": "rp-lg"}
    )
    repo.add(other)
    router = rtr.Router(repo, served_regions=["us-east-1"], rng=lambda: 0.0)
    # The caller still names agent and version only; the framework comes back
    # inside the deployment, never as an input.
    picked = router.pick("agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="t")
    assert (picked.deployment_id, picked.framework) == ("dep-langgraph", "langgraph")


def test_auto_deployments_record_the_deployment_region() -> None:
    # A deployment outside us-east-1 must record its own Region, or the Router
    # (which serves only its Region) never selects the agent.
    repo = _repo_with_refs()
    repo.put_agent(
        m.FabricAgent(
            agent_id="agent-1",
            owner_scope=m.AgentOwnerScope.TENANT,
            owner_tenant_id="t-1",
            display_name="Helper",
        )
    )
    svc = ar.AgentRegistryService(repo, clock=lambda: _iso(NOW), deployment_region="eu-west-1")
    svc.publish_version("agent-1", _version_input(), published_by="u", permissions=TENANT_ADMIN)
    deps = repo.list_deployments("agent-1")
    assert deps and {d.region for d in deps} == {"eu-west-1"}

    routed = FakeDeploymentRepo()
    for dep in deps:
        routed.add(dep.model_copy(update={"health": m.Health.HEALTHY}))
    picked = rtr.Router(routed, served_regions=["eu-west-1"], rng=lambda: 0.0).pick(
        "agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="t-1"
    )
    assert picked.region == "eu-west-1"


# =============================================================================
# Capability resolution
# =============================================================================


class CapabilityRepo(FakeAgentRepo):
    def list_agents(self) -> list[m.FabricAgent]:
        return list(self.agents.values())


def _agent(
    repo: CapabilityRepo,
    agent_id: str,
    *,
    owner: str,
    caps: list[str],
    published_at: str | None,
    status: m.FabricAgentStatus = m.FabricAgentStatus.ACTIVE,
) -> None:
    repo.put_agent(
        m.FabricAgent(
            agent_id=agent_id,
            owner_scope=m.AgentOwnerScope(owner),
            owner_tenant_id="platform" if owner == "platform" else "t-1",
            display_name=agent_id,
            capabilities=caps,
            status=status,
            default_version="1" if published_at else None,
        )
    )
    if published_at:
        version = m.AgentVersion(
            agent_id=agent_id,
            version="1",
            digest="d",
            instructions="x",
            supported_models={"rule": "all-active-chat-profiles"},
            default_model_profile_id="mp-claude",
            limits=m.AgentLimits(
                max_invocations=1, max_duration_seconds=60, max_delegation_depth=1
            ),
            published_by="u",
            published_at=published_at,
        )
        repo.put_version(version)


def test_capability_prefers_tenant_then_first_published_BR4_9() -> None:
    repo = CapabilityRepo()
    _agent(
        repo,
        "plat-old",
        owner="platform",
        caps=["summarise"],
        published_at="2026-01-01T00:00:00+00:00",
    )
    _agent(
        repo,
        "ten-new",
        owner="tenant",
        caps=["summarise"],
        published_at="2026-06-01T00:00:00+00:00",
    )
    _agent(
        repo,
        "ten-old",
        owner="tenant",
        caps=["summarise"],
        published_at="2026-03-01T00:00:00+00:00",
    )
    svc = ar.AgentRegistryService(repo, clock=lambda: _iso(NOW), deployment_region="us-east-1")
    assert svc.resolve_capability("summarise").agent_id == "ten-old"


def test_capability_skips_inactive_unpublished_and_dotted_parents_BR4_9() -> None:
    repo = CapabilityRepo()
    _agent(
        repo,
        "disabled",
        owner="tenant",
        caps=["tag"],
        published_at="2026-01-01T00:00:00+00:00",
        status=m.FabricAgentStatus.DISABLED,
    )
    _agent(
        repo,
        "draft",
        owner="tenant",
        caps=["tag"],
        published_at=None,
        status=m.FabricAgentStatus.DRAFT,
    )
    _agent(
        repo, "sub", owner="platform", caps=["tag.faces"], published_at="2026-01-01T00:00:00+00:00"
    )
    svc = ar.AgentRegistryService(repo, clock=lambda: _iso(NOW), deployment_region="us-east-1")
    with pytest.raises(ar.CapabilityNotResolved) as exc:
        svc.resolve_capability("tag")
    assert exc.value.http_status == 422
    _agent(repo, "plat", owner="platform", caps=["tag"], published_at="2026-02-01T00:00:00+00:00")
    assert svc.resolve_capability("tag").agent_id == "plat"


# =============================================================================
# Operator deployment changes and the runtime-profile list
# =============================================================================


def _published(repo: FakeAgentRepo) -> ar.AgentRegistryService:
    repo.put_agent(
        m.FabricAgent(
            agent_id="agent-1",
            owner_scope=m.AgentOwnerScope.TENANT,
            owner_tenant_id="t-1",
            display_name="Helper",
        )
    )
    svc = ar.AgentRegistryService(repo, clock=lambda: _iso(NOW), deployment_region="us-east-1")
    svc.publish_version("agent-1", _version_input(), published_by="u", permissions=TENANT_ADMIN)
    return svc


def test_operator_adds_a_deployment_from_a_profile_BR15_1() -> None:
    repo = _repo_with_refs()
    svc = _published(repo)
    dep, change = svc.add_deployment(
        "agent-1",
        {
            "version": "1",
            "runtime_profile_id": "rt-jwt",
            "qualifier": "live",
            "weight": 5,
            "tenant_routing": ["acme"],
            "region": "us-east-1",
        },
        permissions=OPERATOR,
    )
    assert change == "created"
    assert (dep.origin, dep.inbound, dep.protocol, dep.framework) == (
        "operator",
        m.DeploymentInbound.JWT,
        m.DeploymentProtocol.AGUI,
        "strands",
    )
    assert (dep.endpoint_ref, dep.qualifier, dep.weight, dep.tenant_routing) == (
        "rt://jwt",
        "live",
        5,
        ["acme"],
    )
    assert dep.health is m.Health.UNKNOWN
    assert repo.deployments[dep.deployment_id] == dep


@pytest.mark.parametrize(
    "body",
    [
        {"version": "1", "runtime_profile_id": "rt-missing", "qualifier": "live"},
        {"version": "9", "runtime_profile_id": "rt-jwt", "qualifier": "live"},
        {"version": "1", "runtime_profile_id": "rt-jwt", "qualifier": "DEFAULT"},
        {"version": "1", "runtime_profile_id": "rt-jwt", "qualifier": "nope"},
        {"version": "1", "runtime_profile_id": "rt-jwt", "qualifier": "live", "weight": 101},
    ],
)
def test_deployment_refs_must_exist_BR15_1(body: dict) -> None:
    repo = _repo_with_refs()
    svc = _published(repo)
    with pytest.raises(ar.AgentValidationError):
        svc.add_deployment("agent-1", body, permissions=OPERATOR)


def test_only_operators_change_deployments_BR15_1() -> None:
    repo = _repo_with_refs()
    svc = _published(repo)
    with pytest.raises(ar.OwnerCheckFailed):
        svc.add_deployment(
            "agent-1", {"version": "1", "runtime_profile_id": "rt-jwt"}, permissions=TENANT_ADMIN
        )
    dep_id = next(iter(repo.deployments))
    with pytest.raises(ar.OwnerCheckFailed):
        svc.change_deployment("agent-1", dep_id, {"weight": 0}, permissions=TENANT_ADMIN)


def test_deployment_patch_reports_each_change_BR15_1() -> None:
    repo = _repo_with_refs()
    svc = _published(repo)
    dep_id = next(d for d, v in repo.deployments.items() if v.inbound is m.DeploymentInbound.JWT)
    dep, changes = svc.change_deployment(
        "agent-1", dep_id, {"weight": 20, "tenant_routing": ["acme"]}, permissions=OPERATOR
    )
    assert (dep.weight, dep.tenant_routing, changes) == (
        20,
        ["acme"],
        ["weight-changed", "routing-changed"],
    )
    dep, changes = svc.change_deployment("agent-1", dep_id, {"weight": 20}, permissions=OPERATOR)
    assert changes == []  # no change, no event
    dep, changes = svc.change_deployment(
        "agent-1", dep_id, {"status": "draining"}, permissions=OPERATOR
    )
    assert (dep.status, changes) == (m.DeploymentStatus.DRAINING, ["status-changed"])
    dep, changes = svc.change_deployment(
        "agent-1", dep_id, {"status": "retired"}, permissions=OPERATOR
    )
    assert (dep.status, changes) == (m.DeploymentStatus.RETIRED, ["retired"])
    with pytest.raises(ar.AgentValidationError):  # a retired deployment is final
        svc.change_deployment("agent-1", dep_id, {"status": "active"}, permissions=OPERATOR)
    with pytest.raises(ar.AgentValidationError):
        svc.change_deployment("agent-1", "dep-missing", {"weight": 1}, permissions=OPERATOR)


def test_runtime_profile_list_is_operator_only_and_hides_refs_BR15_9() -> None:
    repo = _repo_with_refs()
    svc = ar.AgentRegistryService(repo, clock=lambda: _iso(NOW), deployment_region="us-east-1")
    with pytest.raises(ar.OwnerCheckFailed):
        svc.list_runtime_profiles(permissions=TENANT_ADMIN)
    items = svc.list_runtime_profiles(permissions=OPERATOR)
    assert [i["runtimeProfileId"] for i in items] == ["rt-iam", "rt-jwt"]
    assert set(items[0]) == {
        "runtimeProfileId",
        "kind",
        "framework",
        "inbound",
        "protocol",
        "ready",
        "features",
    }


# =============================================================================
# Health thresholds
# =============================================================================


def _starts(*outcomes: str, step_minutes: float = 1.0) -> list[m.HealthObservation]:
    """Newest last, one minute apart, ending at NOW."""
    n = len(outcomes)
    return [
        m.HealthObservation(
            subject_type="deployment",
            subject_id="dep-1",
            source="run-start",
            outcome=o,
            observed_at=_iso(NOW - timedelta(minutes=step_minutes * (n - 1 - i))),
        )
        for i, o in enumerate(outcomes)
    ]


def test_deployment_health_thresholds_BR15_5() -> None:
    now = _iso(NOW)
    assert h.deployment_health(runtime_ready=None, starts=[], now=now) is m.Health.UNKNOWN
    assert (
        h.deployment_health(runtime_ready=False, starts=_starts("success"), now=now)
        is m.Health.UNHEALTHY
    )
    assert h.deployment_health(runtime_ready=True, starts=[], now=now) is m.Health.HEALTHY
    assert h.deployment_health(runtime_ready=True, starts=_starts(*["failure"] * 5), now=now) is (
        m.Health.UNHEALTHY
    )
    # 4 failures in a row cannot make it unhealthy; 4 of 5 is over 20 percent.
    assert h.deployment_health(runtime_ready=True, starts=_starts(*["failure"] * 4), now=now) is (
        m.Health.DEGRADED
    )
    # 1 of 5 is exactly 20 percent: not more than 20, so healthy.
    assert (
        h.deployment_health(
            runtime_ready=True, starts=_starts("failure", *["success"] * 4), now=now
        )
        is m.Health.HEALTHY
    )
    # 2 of 6 failed but both older than 15 minutes: healthy.
    old = _starts("failure", "failure", *["success"] * 4, step_minutes=4)
    assert h.deployment_health(runtime_ready=True, starts=old, now=now) is m.Health.HEALTHY


def test_server_health_from_probes_BR15_7() -> None:
    def probes(*o: str) -> list[m.HealthObservation]:
        return [
            m.HealthObservation(
                subject_type="server",
                subject_id="s",
                source="tools-list-probe",
                outcome=x,
                observed_at=_iso(NOW - timedelta(minutes=5 * (len(o) - i))),
            )
            for i, x in enumerate(o)
        ]

    assert h.server_health([]) is m.Health.UNKNOWN
    assert h.server_health(probes("failure", "failure", "failure")) is m.Health.UNHEALTHY
    assert h.server_health(probes("failure", "success", "failure", "failure")) is m.Health.DEGRADED
    assert h.server_health(probes("failure", "failure", "failure", "success")) is m.Health.HEALTHY


# =============================================================================
# Run-start observations
# =============================================================================


def test_first_batch_records_a_successful_start_BR15_8() -> None:
    svc, deps = build_service(now="2026-10-25T00:00:00Z")
    rid = svc.start_run(chat_start_request()).run_id
    assert getattr(deps.runs.get(rid), "run_start_observation", None) is None
    svc.ingest(rid, ingest_batch(batch_sequence=0, first_type="RunStarted", count=1))
    run = deps.runs.get(rid)
    assert run.run_start_observation == {
        "deployment_id": run.deployment_id,
        "outcome": "success",
        "observed_at": "2026-10-25T00:00:00Z",
    }
    # A later batch records nothing new (the adapter clears it after writing).
    run.run_start_observation = None
    svc.ingest(
        rid,
        ingest_batch(batch_sequence=1, first_type="TextMessageStart", count=1, start_sequence=1),
    )
    assert deps.runs.get(rid).run_start_observation is None


def test_runtime_not_started_records_a_failed_start_BR15_8() -> None:
    svc, deps = build_service(now="2026-10-25T00:00:00Z")
    rid = svc.start_run(chat_start_request()).run_id
    svc.clock.set("2026-10-25T00:02:30Z")
    svc.sweep_runtime_start(rid)
    run = deps.runs.get(rid)
    assert run.terminal_reason == "runtime-not-started"
    assert run.run_start_observation["outcome"] == "failure"


def test_cancel_before_start_and_resume_record_nothing_BR15_8() -> None:
    svc, deps = build_service(now="2026-10-25T00:00:00Z")
    rid = svc.start_run(chat_start_request()).run_id
    svc.cancel_run(rid, actor_id=deps.runs.get(rid).actor["id"])
    assert getattr(deps.runs.get(rid), "run_start_observation", None) is None
    # A resume that never comes back is not a run start.
    rid = svc.start_run(chat_start_request()).run_id
    svc.ingest(rid, ingest_batch(batch_sequence=0, first_type="RunStarted", count=1))
    deps.runs.get(rid).run_start_observation = None
    svc.pause_run(rid, interrupt_expires_at="2026-10-26T00:00:00Z")
    svc.resume_run(rid)
    svc.clock.set("2026-10-25T00:05:00Z")
    svc.sweep_runtime_start(rid)
    run = deps.runs.get(rid)
    assert (run.terminal_reason, run.run_start_observation) == ("runtime-not-resumed", None)


# =============================================================================
# The health worker's decision per deployment
# =============================================================================


def test_health_worker_writes_only_changes_BR15_2() -> None:
    deps = [
        _chat("dep-a", health=m.Health.UNKNOWN),
        _chat("dep-b", health=m.Health.HEALTHY),
        _chat("dep-c", health=m.Health.HEALTHY).model_copy(
            update={"runtime_profile_id": "rp-down"}
        ),
    ]
    observations = {"dep-a": [], "dep-b": _starts(*["failure"] * 5), "dep-c": []}
    readiness = {"rt": True, "rp-down": False}
    changes = dh.evaluate(deps, readiness=readiness, starts=observations, now=_iso(NOW))
    assert [(c.deployment.deployment_id, c.deployment.health) for c in changes] == [
        ("dep-a", m.Health.HEALTHY),
        ("dep-b", m.Health.UNHEALTHY),
        ("dep-c", m.Health.UNHEALTHY),
    ]
    assert all(c.deployment.health_checked_at == _iso(NOW) for c in changes)
    # A second pass with nothing new changes nothing.
    again = dh.evaluate(
        [c.deployment for c in changes], readiness=readiness, starts=observations, now=_iso(NOW)
    )
    assert again == []


def test_health_worker_ignores_retired_deployments_BR15_2() -> None:
    retired = _chat("dep-r", status=m.DeploymentStatus.RETIRED)
    assert dh.evaluate([retired], readiness={"rt": True}, starts={}, now=_iso(NOW)) == []


def test_no_healthy_deployment_still_503_BR15_4() -> None:
    repo = FakeDeploymentRepo()
    repo.add(_chat("dep-u", health=m.Health.UNHEALTHY))
    with pytest.raises(e.FabricError) as exc:
        rtr.Router(repo, served_regions=["us-east-1"], rng=lambda: 0.0).pick(
            "agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="t"
        )
    assert exc.value.code is e.FabricErrorCode.NO_HEALTHY_DEPLOYMENT
