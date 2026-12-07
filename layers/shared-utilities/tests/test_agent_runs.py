"""The agent run a write belongs to, from the authorizer's verified context.

Decided 2026-11-07 (B, breaking changes allowed): the custom authorizer already
binds every gateway delegated call to an open run of the caller (run index,
tenant and actor checked). The gateway interceptor, which alone sets the headers
of a gateway call, names the run's agent, version and session; the authorizer
copies them into its context for the gateway path only. So a domain that stamps a
write ``origin: agent`` reads the facts off its own request context, with no call
to the agents service and no header a person could forge.
"""

from types import SimpleNamespace

from shared_utilities import agent_runs


def _ctx(**over):
    base = {
        "tenant_id": "t-1",
        "user_id": "u-1",
        "principal_type": "service",
        "acting_service": "m2-dev-agents-gateway",
        "agent_invocation_id": "run_1",
        "agent_id": "m2_dev_interface_agent",
        "agent_version": "3",
        "agent_session_id": "sess-1",
        "agent_run_kind": "chat",
    }
    base.update(over)
    return SimpleNamespace(**base)


def test_a_gateway_call_carries_its_verified_run():
    run = agent_runs.verified_agent_run_for(_ctx(), source_service="asset-service")
    assert run == {
        "verified": True,
        "invocationId": "run_1",
        "agent": {
            "kind": "agent",
            "id": "m2_dev_interface_agent",
            "nameAtWrite": "",
            "version": "3",
        },
        "kind": "chat",
        "principalId": "u-1",
        "sessionId": "sess-1",
    }


def test_a_call_that_is_not_the_gateway_names_no_run():
    """A person's own token, or another service's SigV4 call, never names a run."""
    assert agent_runs.verified_agent_run_for(_ctx(acting_service=""), source_service="x") is None
    assert (
        agent_runs.verified_agent_run_for(_ctx(principal_type="user"), source_service="x") is None
    )


def test_a_run_without_an_agent_is_not_attributed():
    """An external MCP client's direct call has a run but no agent."""
    assert agent_runs.verified_agent_run_for(_ctx(agent_id=""), source_service="x") is None


def test_no_run_no_attribution():
    assert (
        agent_runs.verified_agent_run_for(_ctx(agent_invocation_id=""), source_service="x") is None
    )


def test_the_agents_service_is_never_called():
    import inspect

    source = inspect.getsource(agent_runs)
    assert "urlopen" not in source and "/verification" not in source
