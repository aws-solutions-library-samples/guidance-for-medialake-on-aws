"""Every other service's proof must name a platform role (design section 9).

A platform Lambda's role carries the IAM tag ``MediaLakeServiceCaller=true``,
set by the deploy. Pipeline nodes, connectors and agent runtimes run on roles the
deploy does not tag, so a proof from one of them cannot act as a platform service.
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
_ARN = f"arn:aws:execute-api:us-east-1:{ACCOUNT}:api123/v1/GET/assets/a1"
ROLE = "m2-dev-AssetServiceStack-AssetsApiFnServiceRole-ABC"
PIPE = "m2-dev-pipe-role-Default-Image-Pipeline-5ec730d7c550"
#: What the verified role is bound to: this suite tests the caller proof, not the binding.
_SERVICES = ("asset-service", "connector-worker", "pipelines-api", "users-service")


class Verifier:
    def __init__(self, role):
        self.role = role

    def verify_with_source(self, _proof):
        arn = f"arn:aws:sts::{ACCOUNT}:assumed-role/{self.role}/s"
        return ProvenCaller(account=ACCOUNT, role_name=self.role, arn=arn), "memory"


def _strategy(role=ROLE, *, tags=None, tag_error=None, required="", metrics=None):
    tags = {ROLE: {"MediaLakeServiceCaller": "true"}} if tags is None else tags

    def role_tags(name):
        if tag_error:
            raise tag_error
        return tags.get(name, {})

    env = {
        "AUTH_TABLE_NAME": "auth",
        "CALLER_PROOF_REQUIRED": required,
        "PIPELINE_NODE_ROLE_PREFIX": "m2-dev-pipe-role-",
        "SERVICE_CALLER_ROLE_PREFIX": "m2-dev-",
    }
    with patch.dict("os.environ", env, clear=False):
        with patch("strategies.iam_strategy.boto3.resource"):
            s = IAMStrategy(
                proof_verifier=lambda _arn: Verifier(role),
                metric=(metrics.append if metrics is not None else (lambda *_a: None)),
                role_tags=role_tags,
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


def _auth(s, service="asset-service", *, proof="proof-url"):
    headers = {
        "Authorization": "AWS4-HMAC-SHA256 Credential=AKIA/x, SignedHeaders=host, Signature=x",
        "X-Source-Service": service,
        "X-Tenant-ID": "t1",
        **IDENTITY_HEADERS,
    }
    if proof:
        headers["X-ML-Caller-Proof"] = proof
    return asyncio.run(s.authenticate(headers, request_context=CONTEXT, method_arn=_ARN))


def test_a_tagged_platform_role_is_accepted():
    p = _auth(_strategy())
    assert p.tenant_id == "t1" and p.metadata["caller_proven"] is True


def test_an_untagged_role_is_refused_once_the_service_requires_proofs():
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(tags={}, required="asset-service"))


def test_an_untagged_role_is_counted_not_refused_during_rollout():
    metrics = []
    p = _auth(_strategy(tags={}, metrics=metrics))
    assert p.metadata["caller_proven"] is False and metrics == ["asset-service"]


def test_a_pipeline_role_cannot_act_as_a_platform_service_even_if_tagged():
    tags = {PIPE: {"MediaLakeServiceCaller": "true"}}
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(PIPE, tags=tags, required="asset-service"))


def test_a_tag_value_other_than_true_does_not_count():
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(tags={ROLE: {"MediaLakeServiceCaller": "false"}}, required="asset-service"))


def test_an_iam_fault_is_a_dependency_fault():
    with pytest.raises(DependencyError):
        _auth(_strategy(tag_error=RuntimeError("throttled")))


def test_no_proof_is_refused_once_required():
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(required="asset-service"), proof=None)


def test_no_proof_is_counted_during_rollout():
    metrics = []
    p = _auth(_strategy(metrics=metrics), proof=None)
    assert p.metadata["caller_proven"] is False and metrics == ["asset-service"]


def test_the_default_role_tags_lookup_is_cached_per_role(monkeypatch):
    from strategies import iam_strategy

    calls = []

    class Iam:
        def list_role_tags(self, RoleName):  # noqa: N803 — boto3 keyword
            calls.append(RoleName)
            return {"Tags": [{"Key": "MediaLakeServiceCaller", "Value": "true"}]}

    monkeypatch.setattr(iam_strategy, "_ROLE_TAGS", {})
    monkeypatch.setattr(iam_strategy, "_iam_client", lambda: Iam())
    assert iam_strategy._default_role_tags(ROLE) == {"MediaLakeServiceCaller": "true"}
    assert iam_strategy._default_role_tags(ROLE) == {"MediaLakeServiceCaller": "true"}
    assert calls == [ROLE]


def test_a_role_outside_the_platform_prefix_is_refused_without_asking_iam():
    # On dev an Admin proof got 503: ListRoleTags is denied outside {prefix}-{env}-*.
    def no_iam(_name):
        raise AssertionError("IAM must not be asked about a role outside the prefix")

    s = _strategy("Admin", tags={}, required="asset-service")
    s._role_tags = no_iam
    with pytest.raises(InvalidSignatureError):
        _auth(s)


TRIGGER = "m2-dev-pipe-role-37a8eec1ce19-tenant-trigger"
TRIGGER_TAGS = {TRIGGER: {"MediaLakeServiceCaller": "pipelines-api", "TenantId": "t1"}}


def test_a_tenant_trigger_role_may_act_as_the_service_its_tag_names():
    p = _auth(_strategy(TRIGGER, tags=TRIGGER_TAGS, required="pipelines-api"), "pipelines-api")
    assert p.tenant_id == "t1" and p.metadata["caller_proven"] is True


def test_a_tenant_trigger_role_cannot_act_as_another_service():
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(TRIGGER, tags=TRIGGER_TAGS, required="asset-service"))


def test_a_tenant_trigger_role_is_bound_to_its_tenant():
    s = _strategy(
        TRIGGER,
        tags={TRIGGER: {"MediaLakeServiceCaller": "pipelines-api", "TenantId": "t2"}},
        required="pipelines-api",
    )
    with pytest.raises(InvalidSignatureError):
        _auth(s, "pipelines-api")


def test_a_node_role_tagged_for_a_service_is_still_refused():
    tags = {PIPE: {"MediaLakeServiceCaller": "pipelines-api", "TenantId": "t1"}}
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(PIPE, tags=tags, required="pipelines-api"), "pipelines-api")


def test_a_platform_role_tag_may_name_services():
    tags = {ROLE: {"MediaLakeServiceCaller": "asset-service search-service", "TenantId": "t1"}}
    assert _auth(_strategy(tags=tags, required="asset-service")).metadata["caller_proven"] is True
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(tags=tags, required="users-service"), "users-service")


CONNECTOR = "m2-dev-connector-a461cac5-role"
CONNECTOR_TAGS = {CONNECTOR: {"MediaLakeServiceCaller": "connector-worker", "TenantId": "t1"}}


def test_a_connector_role_may_act_as_connector_worker_for_its_tenant():
    p = _auth(
        _strategy(CONNECTOR, tags=CONNECTOR_TAGS, required="connector-worker"), "connector-worker"
    )
    assert p.tenant_id == "t1" and p.metadata["caller_proven"] is True


def test_a_connector_role_is_bound_to_its_tenant():
    tags = {CONNECTOR: {"MediaLakeServiceCaller": "connector-worker", "TenantId": "t2"}}
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(CONNECTOR, tags=tags, required="connector-worker"), "connector-worker")


def test_a_service_scoped_role_without_a_tenant_tag_is_refused():
    tags = {CONNECTOR: {"MediaLakeServiceCaller": "connector-worker"}}
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(CONNECTOR, tags=tags, required="connector-worker"), "connector-worker")


def test_a_connector_role_cannot_act_as_a_platform_service():
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(CONNECTOR, tags=CONNECTOR_TAGS, required="asset-service"))


def test_star_requires_every_service():
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(required="*"), "users-service", proof=None)


def test_a_bang_entry_exempts_one_service_from_star():
    metrics = []
    p = _auth(_strategy(required="*,!asset-service", metrics=metrics), proof=None)
    assert p.metadata["caller_proven"] is False and metrics == ["asset-service"]
    with pytest.raises(InvalidSignatureError):
        _auth(_strategy(required="*,!asset-service"), "users-service", proof=None)


def test_star_still_lets_a_tagged_platform_role_through():
    assert _auth(_strategy(required="*")).metadata["caller_proven"] is True
