"""A proven ``pipeline-node`` call takes its tenant from the pipeline role's tag.

, section 8. Every
node of a pipeline runs as ``{prefix}-{env}-pipe-role-...``, tagged
``IntegrationTenantId`` by the deploy before any node runs.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from shared_utilities.caller_proof import ProvenCaller

from models import InvalidSignatureError
from strategies.gateway_client_strategy import DependencyError
from strategies.iam_strategy import IAMStrategy

from .signed_identity import CONTEXT, IDENTITY_HEADERS, identified

ACCOUNT = "123456789012"
_ASSETS = f"arn:aws:execute-api:us-east-1:{ACCOUNT}:api123/v1/GET/assets/a1"
NODE_ROLE = "m2-dev-pipe-role-Default-Image-Pipeline-5ec730d7c550"
PREFIX = "m2-dev-pipe-role-"
#: What the verified role is bound to: this suite tests the caller proof, not the binding.
_SERVICES = ("pipeline-node", "live-source-node")


class Verifier:
    def __init__(self, role):
        self.role = role

    def verify_with_source(self, _proof):
        arn = f"arn:aws:sts::{ACCOUNT}:assumed-role/{self.role}/s"
        return ProvenCaller(account=ACCOUNT, role_name=self.role, arn=arn), "sts"


def _strategy(
    role=NODE_ROLE, *, tags=None, tag_error=None, required="", metrics=None, lookups=None
):
    tags = {NODE_ROLE: "t1"} if tags is None else tags

    def role_tenant(name):
        if lookups is not None:
            lookups.append(name)
        if tag_error:
            raise tag_error
        return tags.get(name)

    env = {
        "AUTH_TABLE_NAME": "auth",
        "CALLER_PROOF_REQUIRED": required,
        "PIPELINE_NODE_ROLE_PREFIX": PREFIX,
    }
    with patch.dict("os.environ", env, clear=False):
        with patch("strategies.iam_strategy.boto3.resource"):
            s = IAMStrategy(
                proof_verifier=lambda _arn: Verifier(role),
                metric=(metrics.append if metrics is not None else (lambda *_a: None)),
                role_tenant=role_tenant,
            )
    identified(s, role, _SERVICES)
    s._validate_rate_limit = lambda *_a, **_k: None
    s._get_service_identity = lambda sid: MagicMock(
        service_id=sid,
        allowed_actions=["assets:read"],
        rate_limit={"requestsPerMinute": 1000},
        require_signed_identity=False,
        requires_on_behalf_of=False,
    )
    return s


def _auth(s, *, proof="proof-url", tenant=None, service="pipeline-node"):
    headers = {
        "Authorization": "AWS4-HMAC-SHA256 Credential=AKIA/x, SignedHeaders=host, Signature=x",
        "X-Source-Service": service,
        **IDENTITY_HEADERS,
    }
    if proof:
        headers["X-ML-Caller-Proof"] = proof
    if tenant:
        headers["X-Tenant-ID"] = tenant
    return asyncio.run(s.authenticate(headers, request_context=CONTEXT, method_arn=_ASSETS))


def test_the_tag_is_the_tenant_when_no_header_is_sent():
    p = _auth(_strategy())
    assert p.tenant_id == "t1" and p.metadata["caller_proven"] is True


def test_a_matching_header_is_accepted():
    assert _auth(_strategy(), tenant="t1").tenant_id == "t1"


def test_a_header_naming_another_tenant_is_refused():
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(), tenant="t2")


def test_a_live_source_node_proof_is_bound_like_a_pipeline_node():
    """The TAMS nodes prove the same pipeline role as ``live-source-node``.

    Before, the proof was checked against the platform-caller tag, which no
    pipeline role carries, so every live-source node call was refused once
    proofs were required.
    """
    p = _auth(_strategy(required="*"), service="live-source-node")
    assert p.tenant_id == "t1" and p.metadata["caller_proven"] is True
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(required="*"), tenant="t2", service="live-source-node")


def test_a_role_outside_the_pipeline_roles_is_refused():
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy("m2-dev-AgentsService-WorkflowRuntimeRole-ABC"), tenant="t1")


def test_a_pipeline_role_without_the_tag_is_refused():
    role = "m2-dev-pipe-role-37a8eec1ce19-tenant-trigger"
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(role, tags={}), tenant="t1")


def test_a_reserved_tenant_on_the_tag_is_refused():
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(tags={NODE_ROLE: "system"}))


def test_an_iam_fault_is_a_dependency_fault():
    with pytest.raises(DependencyError):
        _auth(_strategy(tag_error=RuntimeError("throttled")), tenant="t1")


def test_an_unproven_call_still_uses_the_header_and_is_counted():
    metrics = []
    p = _auth(_strategy(metrics=metrics), proof=None, tenant="t9")
    assert p.tenant_id == "t9" and metrics == ["pipeline-node"]
    assert p.metadata["caller_proven"] is False


def test_an_unproven_call_is_refused_once_required():
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(required="pipeline-node"), proof=None, tenant="t1")


def test_the_default_role_tenant_lookup_reads_the_tag_once_per_role(monkeypatch):
    from strategies import iam_strategy

    calls = []

    class Iam:
        def list_role_tags(self, RoleName):  # noqa: N803 — boto3 keyword
            calls.append(RoleName)
            return {
                "Tags": [
                    {"Key": "Other", "Value": "x"},
                    {"Key": "IntegrationTenantId", "Value": "t1"},
                ]
            }

    monkeypatch.setattr(iam_strategy, "_ROLE_TAGS", {})
    monkeypatch.setattr(iam_strategy, "_iam_client", lambda: Iam())
    assert iam_strategy._default_role_tenant(NODE_ROLE) == "t1"
    assert iam_strategy._default_role_tenant(NODE_ROLE) == "t1"
    assert calls == [NODE_ROLE]


def test_the_default_lookup_answers_none_for_an_untagged_role(monkeypatch):
    from strategies import iam_strategy

    class Iam:
        def list_role_tags(self, RoleName):  # noqa: N803 — boto3 keyword
            return {"Tags": []}

    monkeypatch.setattr(iam_strategy, "_ROLE_TAGS", {})
    monkeypatch.setattr(iam_strategy, "_iam_client", lambda: Iam())
    assert iam_strategy._default_role_tenant(NODE_ROLE) is None
