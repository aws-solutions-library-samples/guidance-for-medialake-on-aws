"""The agents service routes accept only their own service identity.

The three service routes (run context/events, tasks) are served by
``/agents/{proxy+}`` and authorized by the custom authorizer's IAM strategy. The
agents Lambda then checks the authorizer's identity (installed by the shared
middleware as the request context): the context routes accept only ``agents-run-contract`` for
a run of the caller's tenant, the task route only ``pipeline-node`` whose tenant equals the
body's ``tenantId``. A user, an API key, a gateway call, any other service and a
tenant mismatch are refused with ACTOR_MISMATCH.

The guard is tested directly so the assertions do not depend on the start-time
catalog wiring the start routes still need.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents" / "api"), str(_BACKEND / "src" / "agents")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

os.environ.setdefault("AGENTS_TABLE_NAME", "test-agents-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")


def _caller(
    principal_type="service", principal_id="agents-run-contract", tenant="t-1", strategy="iam"
):
    """Install the request context the middleware builds from the authorizer."""
    from shared_utilities.request_context import RequestContext, set_request_context

    set_request_context(
        RequestContext(
            tenant_id=tenant,
            user_id="" if principal_type == "service" else "u-9",
            principal_type=principal_type,
            principal_id=principal_id,
            raw_claims={"authStrategy": strategy},
        )
    )


class _RunsRepoStub:
    """A minimal RunRepository: one run in a known tenant."""

    def __init__(self, *, tenant_id="t-1", actor_id="u-1"):
        self._tenant = tenant_id
        self._actor = actor_id

    def lookup(self, run_id):  # noqa: ARG002 — one run only
        return {"tenant_id": self._tenant}

    def get(self, run_id, tenant_id=None):  # noqa: ARG002
        _tenant, _actor = self._tenant, self._actor

        class _Run:
            tenant_id = _tenant
            actor = {"id": _actor}

        return _Run()


_EVENT: dict = {"requestContext": {"authorizer": {}}}


def test_c2_routes_accept_only_the_run_contract_for_the_run_tenant():
    import service_routes_guard as guard
    from domain.errors import FabricError, FabricErrorCode

    repo = _RunsRepoStub()

    # The run-contract service is accepted and the context is bound to the run.
    _caller()
    ctx = guard.bind_runtime_context(_EVENT, "run-1", runs_repo=repo)
    assert ctx.tenant_id == "t-1"
    assert ctx.is_service
    assert ctx.principal_id == guard.PRINCIPAL_AGENTS_RUNTIME
    assert ctx.user_id == "u-1"

    refused = (
        {"principal_id": "agents-api"},
        {"principal_id": "pipeline-node"},
        {"principal_type": "user", "principal_id": "u-9", "strategy": "jwt"},
        {"principal_type": "api_key", "principal_id": "k-1", "strategy": "api_key"},
        {"strategy": "gateway"},
        # A run of another tenant than the caller's.
        {"tenant": "t-OTHER"},
        {"tenant": ""},
    )
    for kwargs in refused:
        _caller(**kwargs)
        with pytest.raises(FabricError) as exc:
            guard.bind_runtime_context(_EVENT, "run-1", runs_repo=repo)
        assert exc.value.code is FabricErrorCode.ACTOR_MISMATCH, kwargs


def test_c8_task_accepts_only_the_pipeline_node_for_its_tenant():
    import service_routes_guard as guard
    from domain.errors import FabricError, FabricErrorCode

    _caller(principal_id="pipeline-node")
    ctx = guard.bind_task_node_context(_EVENT, declared_tenant_id="t-1")
    assert ctx.is_service
    assert ctx.principal_id == guard.PRINCIPAL_AGENT_TASK_NODE
    assert ctx.tenant_id == "t-1"

    # The body's tenantId must equal the caller's tenant (ACTOR_MISMATCH otherwise).
    with pytest.raises(FabricError) as exc:
        guard.bind_task_node_context(_EVENT, declared_tenant_id="t-OTHER")
    assert exc.value.code is FabricErrorCode.ACTOR_MISMATCH

    refused = (
        {"principal_id": "agents-run-contract"},
        {"principal_id": "agents-api"},
        {"principal_type": "user", "principal_id": "u-9", "strategy": "jwt"},
        {"principal_id": "pipeline-node", "strategy": "gateway"},
        {"principal_id": "pipeline-node", "tenant": ""},
    )
    for kwargs in refused:
        _caller(**kwargs)
        with pytest.raises(FabricError) as exc:
            guard.bind_task_node_context(_EVENT, declared_tenant_id="t-1")
        assert exc.value.code is FabricErrorCode.ACTOR_MISMATCH, kwargs


def test_c2_missing_run_is_retryable_not_an_allow():
    """A run id the lookup does not have yet is 503 Retry-After,
    never an allow (index lag, not a caller fault)."""
    import service_routes_guard as guard
    from domain.errors import FabricError

    class _Empty:
        def lookup(self, run_id):  # noqa: ARG002
            return None

    _caller()
    with pytest.raises(FabricError) as exc:
        guard.bind_runtime_context(_EVENT, "run-x", runs_repo=_Empty())
    assert exc.value.http_status == 503
    assert exc.value.retryable is True
