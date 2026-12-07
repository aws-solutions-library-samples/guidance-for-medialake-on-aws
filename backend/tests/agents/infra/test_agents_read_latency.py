"""Read latency of the chat tool reads (a slow tool switch had two causes).

The two causes: every repository built its own boto3 DynamoDB
resource, so each opened a new connection; and the effective tool set's reads,
which do not depend on each other, ran one after another (PUT tool-selection
median 1.35 s, GET options 1.73 s, against 100 to 300 ms for simple routes).

* Repositories share one DynamoDB resource per thread (a boto3 resource is not
  thread-safe, so threads do not share one).
* The facts a chat's effective tool set needs are read in parallel, keep the
  request context (repositories read the tenant from it), and a failed read
  fails the request.
"""

from __future__ import annotations

import threading
import time

import boto3
import infra.fabric_repositories as fr
import pytest
from domain.models import TenantAgentPolicy
from domain.policy import PolicyService
from infra.effective_tools_reader import chat_server_options, chat_tool_limit_check

from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    get_request_context,
    set_request_context,
)

TENANT = "t-1"


# ------------------------------------------------------------- shared resource


def test_repositories_share_one_dynamodb_resource_per_thread(aws, monkeypatch):
    from infra import dynamo

    real = boto3.resource
    made: list[str] = []

    def counting(*args, **kwargs):
        made.append(threading.current_thread().name)
        return real(*args, **kwargs)

    monkeypatch.setattr(boto3, "resource", counting)
    dynamo.reset()
    name = aws["agents_table"].name
    for repo in (
        fr.McpServerRepository(name, tenant_id=TENANT),
        fr.ToolCatalogueRepository(name, tenant_id=TENANT),
        fr.AssignmentRepository(name, tenant_id=TENANT),
        fr.PolicyRepository(name),
    ):
        assert repo.table.name == name
    assert len(made) == 1

    def other():
        fr.McpServerRepository(name, tenant_id=TENANT).table.get_item(Key={"PK": "x", "SK": "y"})
        fr.AssignmentRepository(name, tenant_id=TENANT).table.get_item(Key={"PK": "x", "SK": "y"})

    worker = threading.Thread(target=other, name="other")
    worker.start()
    worker.join()
    assert made == ["MainThread", "other"]


# ------------------------------------------------------------- parallel reads

DELAY = 0.15


class _Agent:
    agent_id = "agent-1"
    default_version = "1"


class _Version:
    direct_tool_ids: list[str] = []
    accepts_user_supplied_tools = False
    policy_bundle: dict = {}


class _Session:
    agent_id = "agent-1"
    session_id = "s-1"


def _slow(value, seen: list[str], name: str):
    def read(*_args, **_kwargs):
        seen.append(f"{name}:{get_request_context().tenant_id}")
        time.sleep(DELAY)
        if isinstance(value, Exception):
            raise value
        return value

    return read


def _patch_reads(monkeypatch, seen: list[str], *, servers=None):
    monkeypatch.setattr(fr.AgentRegistryRepository, "get_agent", _slow(_Agent(), seen, "agent"))
    monkeypatch.setattr(
        fr.AgentRegistryRepository, "get_version", _slow(_Version(), seen, "version")
    )
    monkeypatch.setattr(
        PolicyService,
        "get_effective_policy",
        _slow(TenantAgentPolicy(tenant_id=TENANT), seen, "policy"),
    )
    monkeypatch.setattr(fr.ToolCatalogueRepository, "list_tools", _slow([], seen, "tools"))
    monkeypatch.setattr(
        fr.McpServerRepository,
        "list_servers",
        _slow([] if servers is None else servers, seen, "servers"),
    )
    monkeypatch.setattr(fr.PolicyRepository, "list_restrictions", _slow([], seen, "restrictions"))
    monkeypatch.setattr(fr.AssignmentRepository, "for_agent", _slow([], seen, "assignments"))
    monkeypatch.setattr(fr.ToolSelectionRepository, "get_selection", _slow(None, seen, "selection"))


@pytest.fixture
def request_ctx():
    set_request_context(RequestContext(tenant_id=TENANT, user_id="u-1"))
    yield
    clear_request_context()


def test_chat_options_read_their_facts_in_parallel(monkeypatch, request_ctx):
    seen: list[str] = []
    _patch_reads(monkeypatch, seen)
    started = time.monotonic()
    out = chat_server_options(
        tenant_id=TENANT, table_name="t", session=_Session(), user_id="u-1", team_ids=[]
    )
    elapsed = time.monotonic() - started
    assert out == []
    # Eight reads of 0.15 s: one after another is 1.2 s; the agent then its
    # version is the longest chain, 0.3 s.
    assert elapsed < 0.6, elapsed
    assert sorted(seen) == sorted(
        f"{n}:{TENANT}"
        for n in (
            "agent",
            "version",
            "policy",
            "tools",
            "servers",
            "restrictions",
            "assignments",
            "selection",
        )
    )


def test_the_save_check_reads_its_facts_in_parallel(monkeypatch, request_ctx):
    seen: list[str] = []
    _patch_reads(monkeypatch, seen)
    started = time.monotonic()
    check = chat_tool_limit_check(
        tenant_id=TENANT, table_name="t", session=_Session(), user_id="u-1", team_ids=[]
    )
    assert check is not None
    check(None)
    elapsed = time.monotonic() - started
    assert elapsed < 0.6, elapsed
    # The candidate selection is the caller's; the stored one is not read.
    assert not any(s.startswith("selection:") for s in seen)


def test_a_failed_read_fails_the_request(monkeypatch, request_ctx):
    _patch_reads(monkeypatch, [], servers=RuntimeError("dynamodb unavailable"))
    with pytest.raises(RuntimeError, match="dynamodb unavailable"):
        chat_server_options(
            tenant_id=TENANT, table_name="t", session=_Session(), user_id="u-1", team_ids=[]
        )
